import json
from pathlib import Path
import subprocess
import sys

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
    assert index["summary"] == {"READY": 2, "FILE": 3, "HOLD": 1, "PREVIEW": 0}
    assert index["profile"]["unity_versions"] == ["2021.3.0f1"]
    assert (library / "blender_assets.cats.txt").is_file()
    assert json.loads((library / "asset_index.json").read_text()) == index
    records = {row["name"]: row for row in index["entries"]}
    for name in ("Survey Beacon", "Calibration Beacon"):
        asset = records[name]
        assert asset["recipe"] == recipe
        assert asset["status"] == "READY"
        assert "packed_images" in asset["qa"]
        assert asset["preview_kind"] == "workbench_geometry_texture"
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
    assert index["summary"] == {"READY": 0, "FILE": 0, "HOLD": 1, "PREVIEW": 0}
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


@pytest.mark.parametrize("query, owner, dependency, kind", [
    ("Beacon Body", "Survey Beacon", "Beacon Body", "Mesh"),
    ("Lift Signal", "Calibration Beacon", "Lift Signal", "AnimationClip"),
    ("Slider", "Calibration Beacon", None, None),
])
def test_filter_discovers_source_owners(tmp_path, query, owner, dependency, kind):
    from gametoblend.indexing import source_index

    source = make_fixture(tmp_path / "input")
    index = source_index(source, only=query)
    rows = {row["name"]: row for row in index["entries"]}
    assert rows[owner]["status"] == "SOURCE_PASS"
    if dependency:
        ref = rows[dependency]["source"]
        assert rows[dependency]["status"] == "INDEXED"
        assert ref["class"] == kind and ref["id"] in rows[owner]["dependencies"]
    holds = [row["name"] for row in index["entries"] if row["status"] == "HOLD"]
    assert holds == (["Incomplete Beacon"] if kind == "Mesh" else [])


def test_native_renderer_and_filter_ownership(tmp_path):
    source = make_fixture(tmp_path / "input", component_reuse=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE)
    rows = {row["name"]: row for row in index["entries"]}
    for name, path_id in (("Wrong Renderer Owner", 4), ("Wrong MeshFilter Owner", 3)):
        row = rows[name]
        assert row["status"] == "HOLD" and "file" not in row
        assert f"PathID {path_id} declares GameObject PathID 1" in row["reasons"][0]
    for name in ("Survey Beacon", "Legal Shared Mesh"):
        row = rows[name]
        assert row["status"] == "READY" and (library / row["file"]).is_file()
        assert any(ref["class"] == "Mesh" and ref["path_id"] == "5" for ref in row["dependencies"].values())


def test_native_preview_counts_as_cli_success(tmp_path, capsys):
    from gametoblend.cli import main

    source = make_fixture(tmp_path / "input", legacy_rotation=True)
    code = main(["run", str(source), "--output", str(tmp_path / "out"), "--db", str(tmp_path / "history.db"),
                 "--permission-note", NOTE, "--only", "Calibration Beacon"])
    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    library = Path(lines[-1])
    assert json.loads((library / "asset_index.json").read_text())["summary"]["PREVIEW"] == 1


@pytest.mark.parametrize("recipe", list(METHODS))
def test_legacy_clamp_forever_holds_evaluated_last_pose(tmp_path, recipe):
    source = make_fixture(tmp_path / "input", wrap_mode=8)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE, only="Lift Signal", recipe=recipe)
    asset, = index["entries"]
    assert asset["status"] == "READY", asset.get("reasons")
    assert "action_clamp_forever" in asset["qa"]
    sample = tmp_path / "check_clamp.py"
    sample.write_text("""
import bpy
from math import isclose

obj, = [obj for obj in bpy.context.scene.objects if obj.get("unity_name") == "Slider"]
strip, = [strip for track in obj.animation_data.nla_tracks for strip in track.strips
          if strip.action.get("unity_name") == "Lift Signal"]
strip.mute = False
scene = bpy.context.scene
for frame, expected in ((1, .85), (19, 1.15), (31, .95), (32, .95), (60, .95)):
    scene.frame_set(frame)
    z = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).location.z
    assert isclose(z, expected, abs_tol=.00015), ("PathID 19", frame, expected, z)
""")
    exe = blender_executable()
    log = tmp_path / "clamp.log"
    assert worker([exe, "--background", "--threads", "2", "--disable-autoexec", library / asset["file"],
                   "--python-exit-code", "90", "--python", sample], tmp_path, log, extras=(exe.parent,)) == 0, log.read_text()


def test_corrupt_history_keeps_original_and_allows_conversion(tmp_path, capsys):
    from gametoblend.cli import main

    db = tmp_path / "history.db"
    db.write_bytes(b"Original unreadable SQLite file")
    assert main(["history", "--db", str(db)]) == 1
    assert "Cannot read experience database" in capsys.readouterr().err
    source = make_fixture(tmp_path / "input")
    _, index = run(source, tmp_path / "out", db, NOTE, only="Survey Beacon")
    assert index["summary"]["READY"] == 1
    assert "not a database" in index["experience_warnings"][0]
    assert db.read_bytes() == b"Original unreadable SQLite file"


def test_isolation_startup_error_is_not_an_asset_hold(tmp_path, monkeypatch, capsys):
    from gametoblend.cli import main
    from gametoblend import isolation

    def fail_worker(command, staging, log, **options):
        assert command[0] == sys.executable
        log.write_text("bwrap: NETLINK_ROUTE socket: Operation not permitted\n")
        return 1

    monkeypatch.setattr(isolation, "worker", fail_worker)
    source = make_fixture(tmp_path / "input")
    assert main(["run", str(source), "--output", str(tmp_path / "out"), "--db", str(tmp_path / "history.db"),
                 "--permission-note", NOTE]) == 1
    error = capsys.readouterr().err
    assert "isolation could not start" in error and "NETLINK_ROUTE" in error
    assert not list((tmp_path / "out").rglob("asset_index.json"))


def test_interrupted_blender_worker_resumes_unstarted_assets(tmp_path, monkeypatch):
    from gametoblend import pipeline
    from gametoblend.common import dump, read

    (tmp_path / "logs").mkdir()
    started = []

    def result(uid):
        return {"id": uid, "checks": ["geometry"], "file": f"{uid}.blend", "preview": f"{uid}.png"}

    def worker_result(command, stage, log, **kwargs):
        request, response = (stage / name for name in command[-2:])
        batch = [(job["id"], job["recipe"]) for job in read(request)]
        started.append(batch)
        log.touch()
        if len(started) == 1:
            dump(response.with_suffix(".active"), "failed")
            dump(response, [result("first")])
            return -6
        dump(response, [result(uid) for uid, _ in batch])
        return 0

    monkeypatch.setattr(pipeline, "worker", worker_result)
    monkeypatch.setattr(pipeline, "blender_executable", lambda: Path("/usr/bin/blender"))
    baseline = "pack-images-v1"
    entries = [{"id": uid, "category": "Objects", "status": "BUILD", "features": {}, "spec": uid}
               for uid in ("first", "failed", "later")]
    attempts = pipeline.compile_assets(entries, tmp_path, tmp_path, {"Objects": "catalog"}, None,
                                       "run", "tools", "revision", baseline, 5, lambda _: None, pytest.fail)
    assert started == [[("first", baseline), ("failed", baseline), ("later", baseline)], [("later", baseline)]]
    assert {entry["id"]: entry["status"] for entry in entries} == {"first": "READY", "failed": "HOLD", "later": "READY"}
    assert [(row[1], row[4]) for row in attempts] == [("first", "PASS"), ("failed", "FAIL"), ("later", "PASS")]


def test_category_matches_mongolian_source_labels():
    from gametoblend.common import category

    assert category("Ургамал_01") == "Nature"
    assert category("Хотын БАРИЛГА") == "Buildings"


def test_installed_cli_defaults_use_xdg_paths(tmp_path, monkeypatch):
    layout = tmp_path / "installed"
    (layout / "bin").mkdir(parents=True)
    (layout / "bin" / "gametoblend").touch()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    result = subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
from gametoblend import isolation
isolation.PROJECT = Path(sys.argv[1])
from gametoblend.cli import DEFAULT_DB, DEFAULT_OUTPUT
print(DEFAULT_DB)
print(DEFAULT_OUTPUT)
""", str(layout)], capture_output=True, text=True, check=True, timeout=20)
    assert result.stdout.splitlines() == [str(tmp_path / "state/gametoblend/experience.db"),
                                          str(tmp_path / "data/gametoblend/output")]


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


def test_wzcorewar_preview_preserves_declared_tint_and_emission_after_append(tmp_path):
    source = make_fixture(tmp_path / "input", shader_name="Custom/Standalone/WzCoreWar")
    args = (source, tmp_path / "out", tmp_path / "history.db", NOTE)
    _, strict = run(*args, only="Survey Beacon")
    asset, = strict["entries"]
    assert asset["status"] == "HOLD"
    assert "Unsupported shader 'Custom/Standalone/WzCoreWar'" in asset["reasons"][0]

    library, preview = run(*args, only="Survey Beacon", material_preview=True)
    asset, = preview["entries"]
    assert asset["status"] == "PREVIEW", asset.get("reasons")
    samples = tmp_path / "inspect_wzcorewar.py"
    samples.write_text(r"""
import bpy
import json
import math
import sys

path = sys.argv[sys.argv.index("--") + 1]
label = "beacons.bundle Material PathID 41, MeshRenderer PathID 4, frame 1"

def verify(collection, mode):
    mesh, = (obj for obj in collection.all_objects if obj.type == "MESH")
    material = mesh.data.materials[0]
    nodes = material.node_tree.nodes
    shader = nodes["GameToBlend Shader"]
    tint = tuple(nodes["Source Tint"].inputs[2].default_value)
    assert tint == (.375, .5, .625, 1), (mode, label, "_StandaloneColor", (.375, .5, .625, 1), tint)
    assert not shader.inputs["Normal"].is_linked
    assert shader.inputs["Metallic"].default_value == 0 and shader.inputs["Roughness"].default_value == .5
    emission = shader.inputs["Emission Color"]
    assert emission.is_linked and emission.links[0].from_node.name == "Source Emission Tint", (
        mode, label, "_EmissivieTexture PathID 104 expected linked",
        [(link.from_node.name, link.from_socket.name) for link in emission.links])
    assert math.isclose(shader.inputs["Emission Strength"].default_value, 1.75)
    assert tuple(nodes["Source Emission Tint"].inputs[2].default_value) == (.5, .75, 1, 1)
    node = nodes["Source Emission Texture"]
    texture = node.image
    graph = json.loads(collection["unity_source_graph"])
    source_id, = (edge["to"] for edge in graph["edges"] if edge["link"] == "_EmissivieTexture")
    source = graph["dependencies"][source_id]
    assert source["path_id"] == "104" and texture.packed_file, (mode, label, source, texture.name)
    assert node["unity_image_id"] == source_id + "-packed"
    assert texture.alpha_mode == "CHANNEL_PACKED" and texture.colorspace_settings.name == "sRGB"
    assert nodes["Source Base Texture"].image.alpha_mode == "CHANNEL_PACKED"
    assert not shader.inputs["Alpha"].is_linked
    mapping = nodes["Source Emission UV Transform"]
    assert tuple(mapping.inputs["Scale"].default_value) == (2, 3, 1)
    assert tuple(mapping.inputs["Location"].default_value) == (.125, .25, 0)
    print(mode, label, "PASS", flush=True)

bpy.ops.wm.open_mainfile(filepath=path, use_scripts=False)
verify(bpy.data.collections["Survey Beacon"], "reopen")
bpy.ops.wm.read_factory_settings(use_empty=True)
with bpy.data.libraries.load(path, link=False, assets_only=True) as (source, target):
    assert "Survey Beacon" in source.collections
    target.collections = ["Survey Beacon"]
collection, = target.collections
bpy.context.scene.collection.children.link(collection)
verify(collection, "append")
""")
    exe = blender_executable()
    log = tmp_path / "inspect-wzcorewar.log"
    assert worker([exe, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
                   "--python-exit-code", "90", "--python", samples, "--", library / asset["file"]],
                  tmp_path, log, extras=(exe.parent,)) == 0, log.read_text()
    assert "emission_mapping" in asset["qa"]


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
    "image_packed": bool(image.packed_file),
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
