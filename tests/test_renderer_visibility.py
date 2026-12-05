import json
import subprocess

import pytest

from gametoblend.analyzer import analyze
from gametoblend.isolation import blender_executable
from gametoblend.learning import METHODS
from gametoblend.pipeline import run
from gametoblend.unity import extract
from tests import fixture


def set_renderer_options(monkeypatch, path_id, **options):
    original = fixture.serialize

    def serialize(objects, *args, **kwargs):
        if path_id in objects:
            kind, fields = objects[path_id]
            objects = {**objects, path_id: (kind, {**fields, **options})}
        return original(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "serialize", serialize)


@pytest.mark.parametrize("path_id,name", [(4, "Survey Beacon"), (12, "Calibration Beacon")])
def test_compiled_shadows_only_is_not_an_ordinary_camera_visible_renderer(tmp_path, monkeypatch, path_id, name):
    set_renderer_options(monkeypatch, path_id, m_CastShadows=3)
    source = fixture.make_fixture(tmp_path / "input")
    _, root, probe = analyze(source)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(root, stage, probe["files"], selected_file=probe["selected_file"], only=name, index_only=True)
    [entry] = [entry for entry in result["entries"] if entry["name"] == name]
    assert entry["status"] == "HOLD", entry
    reason = " ".join(entry["reasons"])
    assert f"PathID {path_id}" in reason and "ShadowsOnly" in reason and "camera" in reason


@pytest.mark.parametrize("recipe", list(METHODS))
def test_disabled_skinned_renderer_visibility_reopen_and_collection_append(tmp_path, monkeypatch, recipe):
    set_renderer_options(monkeypatch, 12, m_Enabled=False)
    source = fixture.make_fixture(tmp_path / "input")
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Authored renderer fixture", only="Calibration Beacon", recipe=recipe)
    [entry] = [entry for entry in index["entries"] if entry["name"] == "Calibration Beacon"]
    assert entry["status"] == "READY", entry.get("reasons")
    probe = tmp_path / "read_visibility.py"
    probe.write_text("""
import bpy
import json
import sys

mode, input, output = sys.argv[sys.argv.index("--") + 1:]
if mode == "append":
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(input) as (available, incoming):
        incoming.collections = ["Calibration Beacon"]
    bpy.context.scene.collection.children.link(incoming.collections[0])
else:
    bpy.ops.wm.open_mainfile(filepath=input)
mesh, = [obj for obj in bpy.data.objects if obj.get("unity_role") == "renderer"]
rig, = [modifier.object for modifier in mesh.modifiers if modifier.type == "ARMATURE"]
strips = [strip for obj in bpy.data.objects if obj.animation_data
          for track in obj.animation_data.nla_tracks for strip in track.strips
          if strip.action and "Lift Signal" in strip.action.name]
assert strips
result = {
    "visible": mesh.visible_get(), "hide_viewport": mesh.hide_viewport, "hide_render": mesh.hide_render,
    "bones": len(rig.data.bones), "weighted_vertices": sum(bool(v.groups) for v in mesh.data.vertices),
}
# Show this specific renderer only in the probe. The original file remains untouched.
mesh.hide_viewport = False
for strip in strips:
    strip.mute = False
coords = []
for frame in (1, 19):
    bpy.context.scene.frame_set(frame)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    coords.append([tuple(v.co) for v in mesh.evaluated_get(depsgraph).data.vertices])
result["deformation"] = max(abs(a[2] - b[2]) for a, b in zip(*coords, strict=True))
with open(output, "w") as handle:
    json.dump(result, handle)
""")
    exe = blender_executable()
    assert exe, "Blender is required; set GAMETOBLEND_BLENDER."
    for mode in ("reopen", "append"):
        output = tmp_path / f"{mode}.json"
        proc = subprocess.run(
            [str(exe), "-b", "--threads", "2", "--factory-startup", "--disable-autoexec",
             "--python-exit-code", "92", "--python", str(probe), "--", mode, str(library / entry["file"]), str(output)],
            capture_output=True, text=True, timeout=45,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        result = json.loads(output.read_text())
        assert not result["visible"] and result["hide_viewport"] and result["hide_render"], (mode, result)
        assert result["bones"] == 2 and result["weighted_vertices"] == 120, (mode, result)
        assert result["deformation"] == pytest.approx(.3, abs=.00015), (mode, result)
    assert {"static_viewport_visibility", "action_playback", "skin_weights"} <= set(entry["qa"])
