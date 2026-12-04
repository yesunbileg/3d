import json
from pathlib import Path

import pytest
from PIL import Image

from gametoblend.analyzer import analyze
from gametoblend.common import file_hash
from gametoblend.isolation import blender_executable, worker
from gametoblend.learning import Experience, METHODS
from gametoblend.pipeline import RECOVERY_MODEL, run
from tests.fixture import make_fixture


NOTE = "Original procedural regression assets created by tests/fixture.py"


@pytest.mark.parametrize("recipe", list(METHODS))
def test_unity_round_trip(tmp_path, recipe):
    source = make_fixture(tmp_path / "Unity Beacon")
    bundle = source / "beacons.bundle"
    original_hash = file_hash(bundle)
    db = tmp_path / "memory" / "Experience.sqlite"
    library, index = run(
        source, tmp_path / "out", db, NOTE, recipe=recipe,
        recovery=recipe == "pack-images-v1" and RECOVERY_MODEL.is_file(), timeout=180,
    )
    assert file_hash(bundle) == original_hash
    assert index["summary"] == {"READY": 2, "FILE": 3, "HOLD": 1}
    assert index["profile"]["unity_versions"] == ["2021.3.0f1"]
    assert (library / "blender_assets.cats.txt").is_file()
    assert json.loads((library / "asset_index.json").read_text()) == index
    records = {row["name"]: row for row in index["entries"]}
    for name in ("Survey Beacon", "Calibration Beacon"):
        asset = records[name]
        assert asset["recipe"] == recipe
        assert asset["status"] == "READY"
        assert "packed_images" in asset["qa"]
        assert (library / asset["preview"]).is_file()
        assert file_hash(library / asset["file"]) == asset["sha256"]
        assert len({tuple(ref["container_chain"]) for ref in asset["dependencies"].values()}) == 2
        assert any(edge["link"] == "_MainTex" for edge in asset["edges"])
    rig = records["Calibration Beacon"]
    assert {"bind_pose", "action_playback", "skin_weights", "action_binding", "curve_interpolation"} <= set(rig["qa"])
    assert any(edge["link"] == "legacy_clip" for edge in rig["edges"])
    assert "Unity PathID 999" in records["Incomplete Beacon"]["reasons"][0]
    assert (library / records["Incomplete Beacon"]["report"]).is_file()
    assert records["Signal Tone Alias"]["duplicate_of"] == records["Signal Tone"]["id"]
    assert records["Signal Tone"]["file"] == records["Signal Tone Alias"]["file"]
    assert (library / records["Signal Tone"]["file"]).read_bytes().startswith(b"RIFF")
    if "recovery" in index:
        assert index["recovery"]["status"] == "HOLD"
        assert any(Path(file).suffix == ".fbx" for export in index["recovery"]["exports"] for file in export["files"])
    assert Experience(db).inspect()["outcomes"] == [{"method": recipe, "outcome": "PASS", "count": 2}]


def test_unknown_and_selected_file(tmp_path):
    src = make_fixture(tmp_path / "input")
    unsupported = src / "unrelated.txt"
    unsupported.write_text("Not a Unity file")
    assert analyze(unsupported)[2]["engine"] == "unknown"
    path, index = run(unsupported, tmp_path / "out", tmp_path / "history.db", NOTE)
    assert index["summary"] == {"READY": 0, "FILE": 0, "HOLD": 1}
    assert not list(path.rglob("*.blend"))
    selected = analyze(src / "beacons.bundle")[2]
    assert selected["engine"] == "unity"
    assert selected["selected_file"] == "beacons.bundle"


def test_qualified_methods_reuse_training(tmp_path):
    db = Experience(tmp_path / "history.sqlite")
    baseline, candidate = "pack-images-v1", "pack-all-v1"
    spec, toolchain, revision = "unity-2021-opaque", "test-toolchain", "v1"
    assert db.compatible(spec, toolchain, revision) == [baseline]
    db.qualify(toolchain, revision, {candidate: {"fixture": "test"}})
    assert db.compatible(spec, toolchain, revision) == [baseline, candidate]
    db.record(
        "check", {"engine": "unity", "profile": {}}, tmp_path,
        [("check", "asset-id", spec, baseline, "FAIL", "test pack failure"),
         ("check", "asset-id", spec, candidate, "PASS", "test validated fallback")],
    )
    reopened = Experience(db.path)
    assert reopened.compatible(spec, toolchain, revision) == [candidate, baseline]
    assert reopened.compatible(spec, toolchain, "v2") == [baseline]
    assert reopened.compatible(spec, "other-toolchain", revision) == [baseline]
    assert reopened.compatible("other-fixture", toolchain, revision) == [baseline, candidate]


def test_input_permission_and_output_location(tmp_path):
    source = make_fixture(tmp_path / "input")
    with pytest.raises(ValueError, match="permission"):
        run(source, tmp_path / "out", tmp_path / "history.db", " ")
    with pytest.raises(ValueError, match="outside the input"):
        run(source, source / "library", tmp_path / "history.db", NOTE)


def test_source_index_preserves_clip_links_without_exports(tmp_path):
    from gametoblend.indexing import source_index

    source = make_fixture(tmp_path / "input")
    index = source_index(source)
    entries = {entry["name"]: entry for entry in index["entries"]}
    calibration = entries["Calibration Beacon"]
    clip = entries["Lift Signal"]
    assert calibration["status"] == "SOURCE_PASS"
    assert calibration["clip_ids"] == [clip["id"]]
    assert calibration["next_tool"] == "Blender"
    assert entries["Incomplete Beacon"]["diagnostics"][0]["code"] == "source_dependency"
    assert all("file" not in entry and "spec" not in entry and "staged_file" not in entry for entry in index["entries"])


def test_custom_material_preview_has_explicit_status(tmp_path):
    source = make_fixture(tmp_path / "input", shader_name="Fixture/Custom Opaque")
    args = (source, tmp_path / "out", tmp_path / "history.db", NOTE)
    _, strict = run(*args, only="Survey Beacon")
    assert strict["summary"]["HOLD"] == 1
    library, preview = run(*args, only="Survey Beacon", material_preview=True)
    assert preview["summary"]["READY"] == 0
    assert preview["summary"]["PREVIEW"] == 1
    entry = preview["entries"][0]
    assert entry["status"] == "PREVIEW"
    assert entry["material_approximations"][0]["base_texture_slot"] == "_MainTex"
    assert "packed_images" in entry["qa"]
    assert file_hash(library / entry["file"]) == entry["sha256"]
    _, missing = run(*args, only="Incomplete Beacon", material_preview=True)
    assert missing["summary"]["HOLD"] == 1



def test_compiled_unity_packed_metallic_preview(tmp_path):
    source = make_fixture(tmp_path / "input", packed_pbr=True)
    library, preview = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                           only="Survey Beacon", material_preview=True)
    entry, = preview["entries"]
    assert entry["status"] == "PREVIEW", entry.get("reasons")
    assert {"metallic_red_channel", "smoothness_alpha_channel"} <= set(entry["qa"])
    mapping, = entry["material_approximations"]
    assert mapping["roughness"]["texture_slot"] == "_MetallicGlossMap"
    assert mapping["roughness"]["scale"] == pytest.approx(0.35)
    assert file_hash(library / entry["file"]) == entry["sha256"]


def read_saved_blend(tmp_path, blend):
    script = tmp_path / "inspect_blend.py"
    script.write_text("""
import bpy
import json
from pathlib import Path

def sample(socket, texture_alpha):
    if not socket.is_linked:
        return socket.default_value
    output = socket.links[0].from_socket
    node = output.node
    if node.type == 'TEX_IMAGE' and output.name == 'Alpha':
        return texture_alpha
    a, b = (sample(value, texture_alpha) for value in node.inputs[:2])
    if node.operation == 'MULTIPLY':
        return a * b
    if node.operation == 'LESS_THAN':
        return float(a < b)
    if node.operation == 'SUBTRACT':
        return a - b
    raise ValueError(node.operation)

panel = next(material for material in bpy.data.materials if material.get("unity_name") == "Panel Finish")
alpha = panel.node_tree.nodes["GameToBlend Shader"].inputs["Alpha"]
image = panel.node_tree.nodes["Source Base Texture"].image
root = next(obj for obj in bpy.data.objects if obj.get("unity_name") == "Survey Beacon")
spaces = [area.spaces.active for screen in bpy.data.screens for area in screen.areas if area.type == "VIEW_3D"]
Path("inspect.json").write_text(json.dumps({
    "alpha": [sample(alpha, value) for value in (128 / 255, 192 / 255, 1)],
    "hdr_pixels": [list(image.pixels[:4]), list(image.pixels[-4:])],
    "image_path": image.filepath,
    "center": list(spaces[0].region_3d.view_location),
    "pivot": list(root.matrix_world.translation),
    "viewport_visibility": {obj.get("unity_name"): [child.visible_get() for child in obj.children
                       if child.get("unity_role") == "renderer"]
                       for obj in bpy.data.objects if obj.get("unity_game_object")},
    "visibility": {obj.get("unity_name"): {
        "active_self": obj.get("unity_active_self"),
        "active_hierarchy": obj.get("unity_active_hierarchy"),
        "renderers": [[child.get("unity_renderer_enabled"), child.hide_render] for child in obj.children
                      if child.get("unity_role") == "renderer"],
    } for obj in bpy.data.objects if obj.get("unity_game_object")},
}))
""")
    log = tmp_path / "inspect.log"
    exe = blender_executable()
    assert worker([exe, "--background", "--threads", "2", "--disable-autoexec", blend,
                   "--python-exit-code", "90", "--python", script], tmp_path, log, extras=(exe.parent,)) == 0, log.read_text()
    return json.loads((tmp_path / "inspect.json").read_text())


def test_compiled_cutout_uses_texture_alpha_times_tint_after_reload(tmp_path):
    source = make_fixture(tmp_path / "input", cutout=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                         only="Survey Beacon", material_preview=True)
    asset, = index["entries"]
    assert asset["status"] == "PREVIEW", asset.get("reasons")
    probe = read_saved_blend(tmp_path, library / asset["file"])
    assert probe["alpha"] == [0, 0, 1], "beacons.bundle Material PathID 41 samples RGBA32 Texture2D 100"
    assert "opacity_mapping" in asset["qa"]


def test_preview_uses_enabled_mesh_bounds_and_preserves_source_pivot(tmp_path):
    source = make_fixture(tmp_path / "input", hidden_child=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE, only="Survey Beacon")
    asset, = index["entries"]
    assert asset["status"] == "READY", asset.get("reasons")
    probe = read_saved_blend(tmp_path, library / asset["file"])
    assert probe["pivot"] == pytest.approx([0.35, -0.2, 0]), "beacons.bundle Transform PathID 2"
    assert probe["center"] == pytest.approx([0.35, -0.2, 1]), "beacons.bundle disabled MeshRenderer PathID 63"
    assert probe["viewport_visibility"]["Survey Beacon"] == [True]
    assert probe["viewport_visibility"]["Hidden Beacon"] == [False]
    assert probe["viewport_visibility"]["Inherited Hidden Beacon"] == [False]
    visibility = probe["visibility"]
    assert visibility["Hidden Beacon"] == {"active_self": True, "active_hierarchy": True,
                                           "renderers": [[False, True]]}, "beacons.bundle GameObject 60 / Renderer 63"
    assert visibility["Inactive Parent"] == {"active_self": False, "active_hierarchy": False,
                                             "renderers": []}, "beacons.bundle GameObject 64"
    assert visibility["Inherited Hidden Beacon"] == {"active_self": True, "active_hierarchy": False,
                                                    "renderers": [[True, True]]}, "beacons.bundle GameObject 66 / Renderer 69"
    with Image.open(library / asset["preview"]) as image:
        rgb = image.convert("RGB")
        background = rgb.getpixel((0, 0))
        foreground = [(x, y) for y in range(rgb.height) for x in range(rgb.width)
                      if max(abs(a - b) for a, b in zip(rgb.getpixel((x, y)), background, strict=True)) > 18]
        assert foreground
        x, y = zip(*foreground, strict=True)
        assert [(min(x) + max(x)) / 2, (min(y) + max(y)) / 2] == pytest.approx([96, 96], abs=16)
        assert max(y) - min(y) > 96
    assert {"preview_center", "source_activation_state", "static_viewport_visibility"} <= set(asset["qa"])


def test_compiled_rgba_half_keeps_extended_range_in_packed_texture(tmp_path):
    source = make_fixture(tmp_path / "input", hdr=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE, only="Survey Beacon")
    asset, = index["entries"]
    assert asset["status"] == "READY", ("beacons.bundle Texture2D PathID 100 should keep the half-float pixels", asset)
    probe = read_saved_blend(tmp_path, library / asset["file"])
    assert probe["hdr_pixels"][0] == pytest.approx([1.25, 0.5, -0.25, 0.5])
    assert probe["hdr_pixels"][1] == pytest.approx([3, 0.125, 0.75, 1])
    assert probe["image_path"].endswith(".exr")


@pytest.mark.parametrize("recipe", list(METHODS))
def test_unmapped_material_textures_are_packed_without_guessing_shader(tmp_path, recipe):
    source = make_fixture(tmp_path / "input", extra_maps=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                         only="Survey Beacon", material_preview=True, recipe=recipe)
    asset, = index["entries"]
    assert asset["status"] == "PREVIEW", asset.get("reasons")
    mapping, = asset["material_approximations"]
    assert set(mapping["retained_texture_slots"]) == {"_BumpMap", "_CustomMask"}
    assert "_MissingAux" in mapping["unretained_texture_slots"]
    assert "unmapped_source_textures" in asset["qa"]
    assert "normal_mapping" not in asset["qa"]
    script = tmp_path / "inspect_unmapped.py"
    script.write_text("""
import bpy, json
panel = next(m for m in bpy.data.materials if m.get("unity_name") == "Panel Finish")
nodes = panel.node_tree.nodes
shader = nodes["GameToBlend Shader"]
assert not shader.inputs["Normal"].is_linked
for slot, expected in [("_BumpMap", (128,160,255,75)), ("_CustomMask",(24,63,108,191))]:
    node = nodes["Source Unmapped " + slot + " Texture"]
    assert node.image.packed_file and node.image.alpha_mode == "CHANNEL_PACKED"
    assert not any(out.is_linked for out in node.outputs)
    assert all(abs(a-b/255)<.0001 for a,b in zip(node.image.pixels[:4],expected))
assert nodes["Source Unmapped _BumpMap UV Transform"].inputs["Scale"].default_value[:] == (2.,3.,1.)
""")
    exe = blender_executable()
    log = tmp_path / "inspect.log"
    assert worker([exe, "--background", "--threads", "2", "--disable-autoexec", library / asset["file"],
                   "--python-exit-code", "90", "--python", script], tmp_path, log, extras=(exe.parent,)) == 0, log.read_text()


@pytest.mark.parametrize("recipe", list(METHODS))
def test_legacy_quaternion_rotation_after_append(tmp_path, recipe):
    source = make_fixture(tmp_path / "input", legacy_rotation=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                         only="Calibration Beacon", recipe=recipe)
    asset, = index["entries"]
    assert asset["status"] == "PREVIEW", ("beacons.bundle AnimationClip PathID 19", asset.get("reasons"))
    assert any("Unity runtime interpolation" in reason for reason in asset["preview_reasons"])
    assert "legacy_quaternion_playback" in asset["qa"]
    script = tmp_path / "inspect_legacy_rotation.py"
    script.write_text(r"""
import bpy,sys,math
from mathutils import Matrix
bpy.ops.wm.read_factory_settings(use_empty=True)
with bpy.data.libraries.load(sys.argv[sys.argv.index("--")+1], link=False) as (src,dst):
    dst.collections = ["Calibration Beacon"]
collection, = dst.collections
bpy.context.scene.collection.children.link(collection)
slider, = [o for o in collection.objects if o.get("unity_name")=="Slider"]
strip, = [s for t in slider.animation_data.nla_tracks for s in t.strips if s.action.get("unity_name")=="Lift Signal"]
strip.mute = False
q=math.sqrt(.5)
for frame, expected in [(1,(1,0,0,0)), (8.5,((1+q)/2,0,0,-q/2)), (16,(q,0,0,-q)), (31,(0,0,0,-1))]:
    bpy.context.scene.frame_set(int(frame),subframe=frame-int(frame))
    actual=slider.evaluated_get(bpy.context.evaluated_depsgraph_get())
    assert actual.rotation_mode=="QUATERNION"
    assert all(math.isclose(a,b,abs_tol=.00015) for a,b in zip(actual.rotation_quaternion,expected)), (frame,tuple(actual.rotation_quaternion),expected)
    norm=math.hypot(expected[0],expected[3])
    angle=2*math.atan2(expected[3]/norm, expected[0]/norm)
    want=Matrix.Rotation(angle,3,"Z")
    assert all(math.isclose(a,b,abs_tol=.00015) for ar,br in zip(actual.matrix_basis.to_3x3(),want) for a,b in zip(ar,br)), frame
""")
    log=tmp_path / "legacy_rotation.log"
    exe=blender_executable()
    assert worker([exe, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
                   "--python-exit-code", "90", "--python", script, "--", library / asset["file"]],
                  tmp_path, log, extras=(exe.parent,)) == 0, log.read_text()


def test_legacy_quaternion_sign_jump_is_hold(tmp_path):
    source = make_fixture(tmp_path / "input", legacy_rotation="sign_jump")
    _, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                   only="Calibration Beacon")
    asset, = index["entries"]
    assert asset["status"] == "HOLD"
    assert any("quaternion curve needs verified" in reason for reason in asset["reasons"])
