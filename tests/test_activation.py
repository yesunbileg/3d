import struct
from zlib import crc32

import pytest
from gametoblend.isolation import blender_executable, worker
from gametoblend.learning import METHODS
from gametoblend.pipeline import run
from tests.fixture import CAB, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, version_tree

def activation_fixture(path, *, hold_light=False):
    path.mkdir()
    clip = filled(version_tree("AnimationClip"))
    clip.update(m_Name="Toggle Display", m_SampleRate=30, m_MuscleClipSize=1)
    muscle = clip["m_MuscleClip"]
    muscle.update(m_StopTime=1., m_LoopTime=True)
    storage = muscle["m_Clip"]["data"]
    frames = [
        (-3.4028234663852886e38, [(0, 0, 0, 0, 0), (1, 0, 0, 0, 1)]),
        (0., [(0, 0, 0, 0, 0), (1, 0, 0, 0, 1)]),
        (.25, [(0, 0, 0, 0, 1)]),
        (.5, [(1, 0, 0, 0, 0)]),
        (.75, [(1, 0, 0, 0, 1)]),
        (1., [(0, 0, 0, 0, 0)]),
        (float("inf"), []),
    ]
    raw = b"".join(struct.pack("<fi", t, len(keys)) + b"".join(
        struct.pack("<i4f", *key) for key in keys) for t, keys in frames)
    storage["m_StreamedClip"].update(curveCount=2, data=list(struct.unpack(f"<{len(raw)//4}I", raw)))
    clip["m_ClipBindingConstant"]["genericBindings"] = [
        {"path": crc32(name.encode()), "attribute": crc32(b"m_IsActive"),
         "script": ptr(), "typeID": 1, "customType": 0, "isPPtrCurve": 0}
        for name in ("Display", "Display/Panel")]
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    renderer = {"m_Enabled": True, "m_Materials": [ptr(41), ptr(41)],
                "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535}
    objects = {
        10: ("GameObject", game_object("Display Fixture", 11, 12, 13, 14)),
        11: ("Transform", transform(10, children=[16])),
        12: ("Animator", {"m_GameObject": ptr(10), "m_Enabled": True,
                          "m_Controller": ptr(21), "m_HasTransformHierarchy": True}),
        13: ("MeshFilter", {"m_GameObject": ptr(10), "m_Mesh": ptr(30)}),
        14: ("MeshRenderer", renderer | {"m_GameObject": ptr(10)}),
        15: ("GameObject", game_object("Display", 16) | {"m_IsActive": False}),
        16: ("Transform", transform(15, parent=11, children=[18, 24])),
        17: ("GameObject", game_object("Panel", 18, 19, 20)),
        18: ("Transform", transform(17, (2, 0, 0), parent=16)),
        19: ("MeshFilter", {"m_GameObject": ptr(17), "m_Mesh": ptr(30)}),
        20: ("MeshRenderer", renderer | {"m_GameObject": ptr(17)}),
        21: ("AnimatorController", {"m_Name": "Display Controller", "m_AnimationClips": [ptr(22)]}),
        22: ("AnimationClip", clip),
        23: ("GameObject", game_object("Disabled Panel", 24, 25, 26)),
        24: ("Transform", transform(23, (4, 0, 0), parent=16)),
        25: ("MeshFilter", {"m_GameObject": ptr(23), "m_Mesh": ptr(30)}),
        26: ("MeshRenderer", renderer | {"m_GameObject": ptr(23), "m_Enabled": False}),
        30: ("Mesh", model("Display Mesh")),
        40: ("Shader", shader),
        41: ("Material", material("Display Finish", (.9, .6, .1, 1))),
        200: ("AssetBundle", {"m_Container": [("assets/fixture/display.prefab", asset_info(10))]}),
    }
    if hold_light:
        objects[10][1]["m_Component"].append({"component": ptr(50)})
        objects[50] = ("Light", filled(version_tree("Light"), {"m_GameObject": ptr(10), "m_Enabled": True}))
    (path / "display.bundle").write_bytes(bundle({CAB: (serialize(objects), 4)}))
    return path

@pytest.mark.parametrize("recipe", list(METHODS))
def test_activation_playback(tmp_path, recipe):
    source = activation_fixture(tmp_path / "input")
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original noninteractive display regression fixture", recipe=recipe)
    asset = next(row for row in index["entries"] if row["name"] == "Display Fixture")
    assert asset["status"] == "PREVIEW", ("display.bundle PathID 22: visibility animation", asset.get("reasons"))
    assert {"activation_playback", "activation_viewport_geometry"} <= set(asset["qa"])
    assert any("evaluated viewport geometry" in reason for reason in asset["preview_reasons"])
    assert (library / asset["file"]).is_file()
    script = tmp_path / "append_activation.py"
    script.write_text(r"""
import bpy
import sys
bpy.ops.wm.read_factory_settings(use_empty=True)
blend = sys.argv[sys.argv.index("--") + 1]
with bpy.data.libraries.load(blend, link=False) as (source, target):
    assert "Display Fixture" in source.collections
    target.collections = ["Display Fixture"]
collection, = target.collections
bpy.context.scene.collection.children.link(collection)
bpy.context.view_layer.update()
nodes = {o.get("unity_name"): o for o in collection.objects if o.get("unity_game_object")}
panel, = [o for o in nodes["Panel"].children if o.get("unity_role") == "renderer"]
disabled, = [o for o in nodes["Disabled Panel"].children if o.get("unity_role") == "renderer"]
for name in ("Display", "Panel"):
    owner = nodes[name]
    strip, = [s for t in owner.animation_data.nla_tracks for s in t.strips
              if s.action.get("unity_name") == "Toggle Display"]
    assert strip.use_animated_time and strip.use_animated_time_cyclic
    strip.mute = False
for frame, shown in [(1, False), (10, True), (18, False), (25, True), (40, True),
                     (61, False), (70, True), (78, False), (1, False)]:
    bpy.context.scene.frame_set(frame)
    deps = bpy.context.evaluated_depsgraph_get()
    actual = panel.evaluated_get(deps)
    assert actual.hide_render != shown, (frame, actual.hide_render)
    activation_driver, = [driver for driver in panel.animation_data.drivers
                          if driver.data_path != "hide_render"]
    assert bool(actual.path_resolve(activation_driver.data_path)) == shown, frame
    assert len(actual.data.vertices) == (len(panel.data.vertices) if shown else 0), frame
    assert disabled.evaluated_get(deps).hide_render
    assert not len(disabled.evaluated_get(deps).data.vertices)
assert len(panel.data.vertices) > 0
""")
    log = tmp_path / "append.log"
    exe = blender_executable()
    assert worker([exe, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
                   "--python-exit-code", "90", "--python", script, "--", library / asset["file"]],
                  tmp_path, log, extras=(exe.parent,)) == 0, log.read_text()


@pytest.mark.parametrize("index_only", [True, False], ids=["source-index", "hold-report"])
def test_held_object_retains_bound_activation_evidence(tmp_path, index_only):
    from gametoblend.common import read
    from gametoblend.pipeline import install_outputs
    from gametoblend.unity import extract

    source = activation_fixture(tmp_path / "input", hold_light=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    entries = extract(source, stage, {"unity-native": ["display.bundle"]}, only="Toggle Display",
                      index_only=index_only)["entries"]
    asset, = [entry for entry in entries if entry["name"] == "Display Fixture"]
    assert asset["status"] == "HOLD" and "spec" not in asset
    assert any("Light PathID 50" in reason for reason in asset["reasons"])
    action, = asset["source_actions"]
    assert action["name"] == "Toggle Display"
    assert action["source"]["path_id"] == "22" and action["owner"]["path_id"] == "11"
    assert action["duration"] == 1 and action["sample_rate"] == 30
    assert action["encoding"] == "packed" and action["wrap"] == 2
    bindings = {track["target"]["path_id"]: track for track in action["bindings"]}
    assert bindings.keys() == {"16", "18"}
    assert bindings["16"]["property"] == bindings["18"]["property"] == "activation"
    assert bindings["16"]["target_game_object"]["path_id"] == "15"
    assert bindings["18"]["target_game_object"]["path_id"] == "17"
    assert bindings["16"]["activation_keys"] == [[0, False], [.25, True], [1, False]]
    assert bindings["18"]["activation_keys"] == [[0, True], [.5, False], [.75, True]]
    assert not list((stage / "specs").iterdir())
    if not index_only:
        final = tmp_path / "library"
        (final / "HOLD").mkdir(parents=True)
        install_outputs([asset], final, stage)
        assert read(final / asset["report"])["source_actions"] == asset["source_actions"]
