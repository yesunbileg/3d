from io import BytesIO
from pathlib import Path
import tarfile

from PIL import Image
import pytest
import yaml

from gametoblend.analyzer import analyze
from gametoblend.common import Hold, file_hash
from gametoblend.indexing import source_index
from gametoblend.isolation import worker
from gametoblend.materials import plan_material
from gametoblend.pipeline import run
from gametoblend.unitypackage import PackArchive, parse_material_list


SHADER = "c" * 32
BASE = "a" * 32
GLOW = "b" * 32
PANEL = "d" * 32
CASING = "e" * 32
MODEL = "f" * 32
SLOTS = "1" * 32
NOTE = "Original Unity editor package test fixture"
ORDER = """Prefab Name: TrialScanner
    Mesh Name: ScannerSurface
        Slot: Lit Panel (Panel Atlas)
        Slot: Casing (Uses custom shader)
"""


def png(color):
    image = Image.new("RGBA", (4, 4), color)
    data = BytesIO()
    image.save(data, format="PNG")
    return data.getvalue()


def make_fbx(stage, material_names=("Placeholder A", "Placeholder B")):
    stage.mkdir()
    script = stage / "make_fbx.py"
    script.write_text(f"""
import bpy
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.frame_end = 12
mesh = bpy.data.meshes.new('ScannerSurface')
mesh.from_pydata([(-1, 0, -1), (1, 0, -1), (1, 0, 1), (-1, 0, 1)], [], [(0, 1, 2), (0, 2, 3)])
mesh.update()
uv = mesh.uv_layers.new(name='ScannerUV')
for index, item in enumerate(uv.data):
    item.uv = ((0, 0), (1, 0), (1, 1), (0, 1))[mesh.loops[index].vertex_index]
obj = bpy.data.objects.new(mesh.name, mesh)
scene.collection.objects.link(obj)
obj.location = (0.37, -0.42, 0.22)
for name in {material_names!r}:
    mesh.materials.append(bpy.data.materials.new(name))
mesh.polygons[1].material_index = 1
arm = bpy.data.armatures.new('ScannerArmature')
rig = bpy.data.objects.new('ScannerRig', arm)
scene.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
rig.select_set(True)
bpy.ops.object.mode_set(mode='EDIT')
bone = arm.edit_bones.new('Mechanical Hinge')
bone.head, bone.tail = (0, 0, 0), (0, 0, 1)
bpy.ops.object.mode_set(mode='OBJECT')
group = obj.vertex_groups.new(name='Mechanical Hinge')
group.add([0, 1, 2, 3], 1, 'REPLACE')
binding = obj.modifiers.new('Skin', 'ARMATURE')
binding.object = rig
obj.parent = rig
pose = rig.pose.bones['Mechanical Hinge']
pose.location.z = 0
pose.keyframe_insert('location', frame=1)
pose.location.z = 0.2
pose.keyframe_insert('location', frame=12)
bpy.ops.export_scene.fbx(filepath=__file__.replace('make_fbx.py', 'TrialScanner.fbx'),
                         add_leaf_bones=False, bake_anim_use_nla_strips=False, bake_anim_use_all_actions=False)
""")
    code = worker(["/usr/bin/blender", "-b", "--threads", "2", "--factory-startup", "--python-exit-code", "90",
                   "--python", script], stage, stage / "fbx.log", timeout=50)
    assert code == 0, (stage / "fbx.log").read_text()
    return stage / "TrialScanner.fbx"


def material(name, textures, colors, floats):
    envelope = {
        "Material": {"m_Name": name, "m_Shader": {"fileID": 4800000, "guid": SHADER, "type": 3},
                     "m_CustomRenderQueue": -1, "m_SavedProperties": {
                         "m_TexEnvs": [{key: {"m_Texture": {"fileID": 2800000, "guid": guid, "type": 3},
                                             "m_Scale": {"x": 1.5, "y": 1.0}, "m_Offset": {"x": 0.1, "y": 0.0}}}
                                       for key, guid in textures.items()],
                         "m_Colors": [{key: dict(zip("rgba", value))} for key, value in colors.items()],
                         "m_Floats": [{key: value} for key, value in floats.items()],
                     }},
    }
    body = yaml.safe_dump(envelope, sort_keys=False)
    return ("%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n--- !u!21 &2100000\n" + body).encode()


def pack(path, model=None, *, include_glow=True, include_list=True):
    slots = {
        SHADER: ("Assets/Fixture/PaintedGlow.shader", b'Shader "Fixture/Painted Glow" { }\n'),
        BASE: ("Assets/Fixture/Panel Atlas.png", png((10, 82, 144, 255))),
        PANEL: ("Assets/Fixture/PanelSurface.mat", material(
            "Lit Panel", {"_Base_Texture": BASE, "_Emission_Texture": GLOW},
            {"_Color_Tint": (0.64, 0.9, 0.75, 1), "_Emission_Color": (0.4, 2.4, 0.6, 1)},
            {"_EmissionIntensity": 1.25},
        )),
        CASING: ("Assets/Fixture/CasingSurface.mat", material(
            "Casing", {}, {"_ColorTint": (0.21, 0.15, 0.05, 1)}, {"_Metallic": 0.1, "_Smoothness": 0.4},
        )),
    }
    if include_list:
        slots[SLOTS] = ("Assets/Fixture/MaterialList.txt", ORDER.encode())
    if include_glow:
        slots[GLOW] = ("Assets/Fixture/Glow.png", png((17, 42, 180, 255)))
    if model:
        slots[MODEL] = ("Assets/Fixture/Nested/TrialScanner.fbx", model.read_bytes())
    with tarfile.open(path, "w:gz") as archive:
        for guid, (pathname, data) in slots.items():
            meta = f"fileFormatVersion: 2\nguid: {guid}\n".encode()
            for member, payload in [("asset", data), ("asset.meta", meta), ("pathname", pathname.encode())]:
                info = tarfile.TarInfo(f"{guid}/{member}")
                info.size = len(payload)
                archive.addfile(info, BytesIO(payload))
    return path


@pytest.mark.parametrize("mode", ["embedded", "external", "fbx-names"])
def test_editor_package_to_blender(tmp_path, mode):
    external = mode == "external"
    use_list = mode != "fbx-names"
    labels = ("Placeholder A", "Placeholder B") if use_list else ("Lit Panel", "Casing")
    fbx = make_fbx(tmp_path / "SourceFiles", labels)
    source_files = fbx.parent if external else None
    if external:
        (source_files / "MaterialList.txt").write_text(ORDER, encoding="utf-8")
    archive = pack(tmp_path / "Trial.unitypackage", None if external else fbx, include_list=mode == "embedded")
    assert analyze(archive)[2]["engine"] == "unity-package"
    source_sha = file_hash(archive)
    idx = source_index(archive, source_files=source_files, material_preview=True)
    panel = next(entry for entry in idx["entries"] if entry["name"] == "Lit Panel")
    assert panel["status"] == "INDEXED"
    assert {ref["guid"] for ref in panel["dependencies"].values()} == {SHADER, BASE, GLOW}
    library, result = run(archive, tmp_path / "out", tmp_path / "history.db", NOTE, source_files=source_files,
                          material_preview=True, timeout=120)
    assert file_hash(archive) == source_sha
    assert result["summary"] == {"READY": 0, "FILE": 0, "HOLD": 0, "PREVIEW": 1}
    model = next(entry for entry in result["entries"] if entry["name"] == "TrialScanner")
    assert model["status"] == "PREVIEW"
    actual = model["material_bindings"]["ScannerSurface"]
    assert actual["method"] == ("MaterialList exact mesh" if use_list else "FBX material exact name")
    assert [model["dependencies"][uid]["guid"] for uid in actual["slots"]] == [PANEL, CASING]
    assert model["source"]["sha256"] == file_hash(fbx)
    assert model["fbx_import"] == {"meshes": 1, "armatures": 1, "bones": 1, "actions": 1}
    assert file_hash(library / model["file"]) == model["sha256"]
    assert {"fbx_import_preservation", "material_slot_order", "packed_images", "emission_mapping"} <= set(model["qa"])
    panel_mapping = next(entry for entry in model["material_approximations"] if entry["material"] == "Lit Panel")
    assert panel_mapping["base_texture_slot"] == "_Base_Texture"
    assert panel_mapping["color_property"] == "_Color_Tint"
    assert panel_mapping["emission"] == {"color_property": "_Emission_Color", "texture_slot": "_Emission_Texture",
                                          "strength_property": "_EmissionIntensity"}


def test_package_missing_texture_and_conflicting_slot_order(tmp_path):
    archive = pack(tmp_path / "Broken.unitypackage", include_glow=False)
    index = source_index(archive, material_preview=True)
    reasons = next(entry["reasons"] for entry in index["entries"] if entry["source"].get("guid") == PANEL)
    assert GLOW in reasons[0] and "no image payload" in reasons[0]
    with pytest.raises(Hold, match="Conflicting MaterialList"):
        parse_material_list(ORDER + ORDER.replace("Lit Panel", "Another Material"))


def test_package_rejects_duplicate_guid_member(tmp_path):
    path = tmp_path / "Duplicates.unitypackage"
    with tarfile.open(path, "w:gz") as archive:
        for asset in [b"Assets/A.mat", b"Assets/B.mat"]:
            item = tarfile.TarInfo(f"{PANEL}/pathname")
            item.size = len(asset)
            archive.addfile(item, BytesIO(asset))
    with pytest.raises(Hold, match="repeated"):
        PackArchive(path)


def test_custom_material_ambiguous_base_texture_holds():
    with pytest.raises(Hold, match="conflicting base texture"):
        plan_material("id", "Multiple base channels", "Fixture/Custom", "shader",
                      textures={name: {"reference": value} for name, value in [("_MainTex", BASE), ("_Base_Texture", GLOW)]},
                      floats={}, ints={}, colors={}, keywords=[], render_queue=-1, preview=True,
                      resolve_texture=lambda _: pytest.fail("Resolve only after checking the aliases"))


def test_material_list_cannot_guess_between_same_named_fbx_files(tmp_path):
    external = tmp_path / "SourceFiles"
    for directory in ["A", "B"]:
        folder = external / directory
        folder.mkdir(parents=True)
        (folder / "TrialScanner.fbx").touch()
    (external / "MaterialList.txt").write_text(ORDER, encoding="utf-8")
    package = pack(tmp_path / "Trial.unitypackage")
    result = source_index(package, source_files=external, material_preview=True)
    models = [entry for entry in result["entries"] if entry["source"]["class"] == "FBX"]
    assert len(models) == 2
    assert all(entry["status"] == "HOLD" and "multiple FBX" in entry["reasons"][0] for entry in models)
