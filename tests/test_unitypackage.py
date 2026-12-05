from io import BytesIO
from pathlib import Path
import tarfile

from PIL import Image
import pytest
import yaml

from gametoblend.analyzer import analyze
from gametoblend.common import Hold, file_hash
from gametoblend.indexing import source_index
from gametoblend.isolation import blender_executable, worker
from gametoblend.materials import plan_material
from gametoblend.pipeline import run
from gametoblend.unitypackage import PackArchive, parse_material_list, unity_yaml
from tests.fixture import make_fixture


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
    blender = blender_executable()
    assert blender, "Blender is required for the FBX integration test"
    code = worker([blender, "-b", "--threads", "2", "--factory-startup", "--python-exit-code", "90",
                   "--python", script], stage, stage / "fbx.log", extras=(blender.parent,), timeout=50)
    assert code == 0, (stage / "fbx.log").read_text()
    return stage / "TrialScanner.fbx"


def material(name, textures, colors, floats, *, keywords=(), texture_scales=None):
    texture_scales = texture_scales or {}
    envelope = {
        "Material": {"m_Name": name, "m_ValidKeywords": list(keywords), "m_Shader": {"fileID": 4800000, "guid": SHADER, "type": 3},
                     "m_CustomRenderQueue": -1, "m_SavedProperties": {
                         "m_TexEnvs": [{key: {"m_Texture": {"fileID": 2800000, "guid": guid, "type": 3},
                                             "m_Scale": {"x": texture_scales.get(key, 1.5), "y": 1.0},
                                             "m_Offset": {"x": 0.1, "y": 0.0}}}
                                       for key, guid in textures.items()],
                         "m_Colors": [{key: dict(zip("rgba", value))} for key, value in colors.items()],
                         "m_Floats": [{key: value} for key, value in floats.items()],
                     }},
    }
    body = yaml.safe_dump(envelope, sort_keys=False)
    return ("%YAML 1.1\n%TAG !u! tag:unity3d.com,2011:\n--- !u!21 &2100000\n" + body).encode()


def pack(path, model=None, *, include_glow=True, include_list=True, assets=None, importers=None, missing_meta=()):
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
    slots.update(assets or {})
    importers = importers or {}
    with tarfile.open(path, "w:gz") as archive:
        for guid, (pathname, data) in slots.items():
            meta = f"fileFormatVersion: 2\nguid: {guid}\n{importers.get(guid, '')}".encode()
            for member, payload in [("asset", data), ("asset.meta", meta), ("pathname", pathname.encode())]:
                if member == "asset.meta" and guid in missing_meta:
                    continue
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
    assert result["summary"] == {"READY": 0, "FILE": 2, "HOLD": 0, "PREVIEW": 1, "INDEXED": 2}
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


def test_mixed_directory_runs_both_adapters(tmp_path):
    source = make_fixture(tmp_path / "mixed")
    model = make_fbx(tmp_path / "SourceFiles", ("Lit Panel", "Casing"))
    package = pack(source / "Companion.unitypackage", include_list=False)
    assert analyze(source)[2]["engine"] == "unity-mixed"
    assert analyze(source / "beacons.bundle")[2]["engine"] == "unity"

    index = source_index(source, source_files=model.parent, material_preview=True)
    assert {entry["source"]["file"] for entry in index["entries"]} >= {"beacons.bundle", package.name}
    _, result = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                    source_files=model.parent, material_preview=True)
    rows = {entry["name"]: entry for entry in result["entries"]}
    assert rows["Survey Beacon"]["status"] == "READY"
    assert rows["TrialScanner"]["status"] == "PREVIEW"
    assert rows["TrialScanner"]["source"]["file"] == package.name


@pytest.mark.parametrize("declared_slot, mesh_name, expected", [
    ("Brick (Dark)", "ScannerSurface", "PREVIEW"),
    ("Brick (Dark)", "UnmatchedSurface", "HOLD"),
    ("Brick (Unexpected)", "ScannerSurface", "HOLD"),
])
def test_material_list_requires_evidence_for_parentheses_and_meshes(tmp_path, declared_slot, mesh_name, expected):
    model = make_fbx(tmp_path / "SourceFiles", ("Brick", "Casing"))
    order = ORDER.replace("ScannerSurface", mesh_name).replace("Lit Panel (Panel Atlas)", declared_slot)
    other = "2" * 32
    assets = {
        PANEL: ("Assets/Fixture/Dark.mat", material("Brick (Dark)", {"_Base_Texture": BASE}, {}, {})),
        other: ("Assets/Fixture/Plain.mat", material("Brick", {"_Base_Texture": BASE}, {}, {})),
        SLOTS: ("Assets/Fixture/MaterialList.txt", order.encode()),
    }
    archive = pack(tmp_path / "Bricks.unitypackage", model, assets=assets)
    _, index = run(archive, tmp_path / "out", tmp_path / "history.db", NOTE, only="TrialScanner", material_preview=True)
    asset, = index["entries"]
    assert asset["status"] == expected, asset.get("reasons")
    if expected == "PREVIEW":
        assigned = asset["material_bindings"][mesh_name]["slots"][0]
        assert asset["dependencies"][assigned]["guid"] == PANEL
    elif mesh_name == "UnmatchedSurface":
        assert "matches 0 FBX polygon meshes" in " ".join(asset["reasons"])
    else:
        assert declared_slot in " ".join(asset["reasons"])


@pytest.mark.parametrize("failure", ["oversized", "missing", "file-id"])
def test_unverified_texture_import_metadata_is_explicit_hold(tmp_path, failure):
    textures = {"_Base_Texture": BASE}
    panel = material("Lit Panel", textures, {}, {})
    if failure == "file-id":
        panel = panel.replace(b"fileID: 2800000", b"fileID: 21300000")
    meta = {BASE: "#" + "x" * (8 * 1024 * 1024)} if failure == "oversized" else {}
    archive = pack(tmp_path / "Metadata.unitypackage", assets={PANEL: ("Assets/Panel.mat", panel)},
                   importers=meta, missing_meta=(BASE,) if failure == "missing" else ())
    index = source_index(archive, material_preview=True)
    row = next(row for row in index["entries"] if row["source"].get("guid") == PANEL)
    expected = {"oversized": "exceeds the", "missing": "no readable asset.meta", "file-id": "FileID 21300000"}
    assert row["status"] == "HOLD" and expected[failure] in row["reasons"][0]


def test_editor_package_keeps_original_texture_bytes(tmp_path):
    image = Image.new("I;16", (4, 4), 19000)
    data = BytesIO()
    image.save(data, format="PNG")
    payload = data.getvalue()
    loose = "2" * 32
    model = make_fbx(tmp_path / "SourceFiles")
    archive = pack(tmp_path / "Textures.unitypackage", model,
                   assets={BASE: ("Assets/Fixture/Panel Atlas.png", payload),
                           loose: ("Assets/Fixture/Standalone.png", payload)})
    library, index = run(archive, tmp_path / "out", tmp_path / "history.db", NOTE, material_preview=True)
    rows = {row["name"]: row for row in index["entries"]}
    assert rows["TrialScanner"]["status"] == "PREVIEW", rows["TrialScanner"].get("reasons")
    for name in ("Panel Atlas", "Standalone"):
        assert rows[name]["status"] == "FILE"
        assert (library / rows[name]["file"]).read_bytes() == payload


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



@pytest.mark.parametrize("shader, keyword, albedo_alpha", [
    ("Standard", "_METALLICGLOSSMAP", False),
    ("Universal Render Pipeline/Lit", "_METALLICSPECGLOSSMAP", True),
])
def test_editor_pbr_maps_from_verified_shader_inputs(tmp_path, shader, keyword, albedo_alpha):
    model = make_fbx(tmp_path / "SourceFiles")
    tex = "_BaseMap" if albedo_alpha else "_MainTex"
    tint = "_BaseColor" if albedo_alpha else "_Color"
    # An unquoted all-digit GUID must retain its leading zeros.
    normal_guid = "00000000000000001111222233334444"
    metal_guid = "9" * 32
    keywords = [keyword, "_NORMALMAP"]
    if albedo_alpha:
        keywords.append("_SMOOTHNESS_TEXTURE_ALBEDO_CHANNEL_A")
    panel = material(
        "Lit Panel",
        {tex: BASE, "_BumpMap": normal_guid, "_MetallicGlossMap": metal_guid},
        {tint: (0.5, 0.7, 0.8, 1)},
        {"_Glossiness": 0.2, "_GlossMapScale": 0.45, "_Smoothness": 0.65, "_BumpScale": 0.75},
        keywords=keywords, texture_scales={tex: 2.5, "_BumpMap": 0.5, "_MetallicGlossMap": 0.25},
    )
    assets = {
        SHADER: ("Assets/Fixture/Surface.shader", f'Shader "{shader}" {{ }}'.encode()),
        PANEL: ("Assets/Fixture/PanelSurface.mat", panel),
        BASE: ("Assets/Fixture/Panels.png", png((48, 96, 165, 76))),
        normal_guid: ("Assets/Fixture/Normal.png", png((129, 180, 240, 255))),
        metal_guid: ("Assets/Fixture/Gloss.png", png((145, 9, 2, 206))),
        CASING: ("Assets/Fixture/CasingSurface.mat", material("Casing", {}, {tint: (0.2, 0.1, 0.03, 1)}, {})),
    }
    importers = {
        normal_guid: ("TextureImporter:\n  textureType: 1\n  bumpmap:\n    flipGreenChannel: 1\n"
                      + ("    convertToNormalMap: 1\n" if albedo_alpha else "")),
        metal_guid: "TextureImporter:\n  mipmaps:\n    sRGBTexture: 0\n",
    }
    assets[SLOTS] = ("Assets/Fixture/MaterialList.txt", ORDER.replace("Panel Atlas", "Panels").encode())
    path = pack(tmp_path / "PBR.unitypackage", model, assets=assets, importers=importers)
    library, manifest = run(path, tmp_path / "out", tmp_path / "pbr.db", NOTE,
                            material_preview=True, only="TrialScanner", timeout=120)
    model, = manifest["entries"]
    assert model["status"] == "PREVIEW", model.get("reasons")
    assert {"metallic_red_channel", "smoothness_alpha_channel"} <= set(model["qa"])
    assert file_hash(library / model["file"]) == model["sha256"]
    material_map, = model["material_approximations"]
    assert material_map["metallic"] == {"texture_slot": "_MetallicGlossMap", "channel": "red"}
    assert material_map["roughness"] == {
        "texture_slot": "_BaseMap" if albedo_alpha else "_MetallicGlossMap", "channel": "alpha",
        "scale_property": "_Smoothness" if albedo_alpha else "_GlossMapScale",
        "scale": 0.65 if albedo_alpha else 0.45,
    }
    if albedo_alpha:
        assert "_BumpMap" in material_map["unmapped_texture_slots"]
        assert "normal_mapping" not in model["qa"]
    else:
        assert material_map["normal"] == {"texture_slot": "_BumpMap", "strength": 0.75, "flip_green": True}
        assert "normal_mapping" in model["qa"]
        assert normal_guid in {ref["guid"] for ref in model["dependencies"].values()}


def test_material_yaml_preserves_identifiers_and_rejects_duplicate_properties():
    material = unity_yaml(b"Material:\n  m_Name: On\n  guid: 00000000000000000000123400000000\n")
    assert material["Material"] == {"m_Name": "On", "guid": "00000000000000000000123400000000"}
    with pytest.raises(Hold, match="Repeated Unity YAML field '_Glossiness'"):
        unity_yaml(b"Material:\n  _Glossiness: 0.35\n  _Glossiness: 0.85\n")


def test_standard_scalar_ignores_obsolete_urp_smoothness_value():
    spec = plan_material("id", "Panel", "Standard", "shader", textures={}, floats={"_Glossiness": 0.2, "_Smoothness": 0.8},
                         ints={}, colors={}, keywords=[], render_queue=-1, preview=False,
                         resolve_texture=lambda key: pytest.fail(f"Unexpected texture {key}"))
    assert spec["roughness"] == pytest.approx(0.8)



def test_urp_does_not_sample_obsolete_main_texture():
    spec = plan_material("id", "Panel", "Universal Render Pipeline/Lit", "shader",
                         textures={"_MainTex": {"reference": BASE}, "_BaseMap": {"reference": None}},
                         floats={"_Glossiness": 0.98, "_Mode": 2}, ints={}, colors={}, keywords=[],
                         render_queue=-1, preview=False,
                         resolve_texture=lambda key: pytest.fail(f"Unexpected texture {key}"))
    assert spec["approximation"] is None and spec["base"] is None
    assert spec["roughness"] == 0.5


def test_package_overflowing_material_scalar_does_not_poison_material_library(tmp_path):
    from gametoblend.common import read
    from gametoblend.unitypackage import prepare

    data = material("Lit Panel", {}, {"_ColorTint": (.6, .7, .8, 1)}, {"_Metallic": .25})
    damaged = data.replace(b"_Metallic: 0.25", b"_Metallic: 1e309")
    assert damaged != data
    archive = pack(tmp_path / "material-overflow.unitypackage", include_list=False,
                   assets={PANEL: ("Assets/Fixture/PanelSurface.mat", damaged)})
    stage = tmp_path / "staging"
    stage.mkdir()
    entries, _ = prepare(tmp_path, stage, archive.name, preview=True)
    panel = next(item for item in entries if item["name"] == "Lit Panel")
    casing = next(item for item in entries if item["name"] == "Casing")
    assert panel["status"] == "HOLD"
    assert "Non-finite material scalar '_Metallic'" in panel["reasons"][0]
    assert casing["status"] == "INDEXED"
    library_file, = stage.glob("*/materials.json")
    assert "Infinity" not in library_file.read_text(encoding="utf-8")
    assert read(library_file)["Casing"][0]["spec"]["metallic"] == .1
