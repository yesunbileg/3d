"""Independent first-frame and long-loop regressions for a synthetic packed door."""

import math
from zlib import crc32

import pytest

from gametoblend.isolation import blender_executable, worker
from gametoblend.learning import METHODS
from gametoblend.pipeline import run
from tests.fixture import (
    CAB,
    asset_info,
    bundle,
    filled,
    game_object,
    material,
    model,
    ptr,
    serialize,
    transform,
    vec,
    version_tree,
)


def packed_door_fixture(path, *, unsupported_loop=False, loop_missing_target=False,
                        loop_generic_root=False, loop_motion_float=False, nested_generic_owner=False,
                        loop_renderer_channels=False):
    path.mkdir()

    def clip(name, angles, loop=False):
        data = filled(version_tree("AnimationClip"))
        data.update(m_Name=name, m_SampleRate=30, m_MuscleClipSize=1)
        if loop and loop_generic_root:
            data["m_HasGenericRootTransform"] = True
        if loop and loop_motion_float:
            data["m_HasMotionFloatCurves"] = True
        muscle = data["m_MuscleClip"]
        muscle.update(m_StopTime=(len(angles) - 1) / 2, m_LoopTime=loop)
        if loop and unsupported_loop:
            muscle.update(m_LoopBlend=True, m_CycleOffset=.25)
        renderer_channels = loop and loop_renderer_channels
        muscle["m_Clip"]["data"]["m_DenseClip"].update(
            m_CurveCount=7 if renderer_channels else 3,
            m_FrameCount=len(angles),
            m_SampleRate=2.,
            m_SampleArray=[channel for angle in angles for channel in
                           (0., angle, 0., 2., 2., 0., 0.)[:7 if renderer_channels else 3]],
        )
        data["m_ClipBindingConstant"]["genericBindings"] = [{
            "path": 0 if loop and loop_generic_root and not loop_missing_target else crc32(
                b"Missing Hinge" if loop and loop_missing_target else b"Hinge"),
            "attribute": 4, "script": ptr(), "typeID": 4,
            "customType": 4, "isPPtrCurve": 0,
        }]
        if renderer_channels:
            data["m_ClipBindingConstant"]["genericBindings"].extend({
                "path": 0, "attribute": 0x686c589 | (axis << 28), "script": ptr(),
                "typeID": 23, "customType": 22, "isPPtrCurve": 0,
            } for axis in range(4))
        return data

    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    half_angle = math.radians(15.) / 2
    objects = {
        1: ("GameObject", game_object("Door Regression", 2, 3)),
        2: ("Transform", transform(1, children=[5])),
        3: ("Animator", {
            "m_GameObject": ptr(1), "m_Enabled": True, "m_Controller": ptr(10),
            "m_HasTransformHierarchy": True,
        }),
        4: ("GameObject", game_object("Hinge", 5, 6, 7, *([9] if nested_generic_owner else []))),
        5: ("Transform", transform(4, (2, 0, 0), parent=2) | {
            "m_LocalRotation": vec(0, math.sin(half_angle), 0, math.cos(half_angle)),
        }),
        6: ("MeshFilter", {"m_GameObject": ptr(4), "m_Mesh": ptr(8)}),
        7: ("MeshRenderer", {
            "m_GameObject": ptr(4), "m_Enabled": True, "m_Materials": [ptr(21), ptr(21)],
            "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535,
        }),
        8: ("Mesh", model("Hinged Geometry")),
        10: ("AnimatorController", {
            "m_Name": "Door Clips", "m_AnimationClips": [ptr(11), ptr(12), ptr(13)],
        }),
        11: ("AnimationClip", clip("Open", [15., 105.])),
        12: ("AnimationClip", clip("Close", [105., 15.])),
        13: ("AnimationClip", clip("Open Close Loop", [15., 105., 15.], loop=True)),
        20: ("Shader", shader),
        21: ("Material", material("Door Finish", (.2, .3, .4, 1)) | {"m_Shader": ptr(20)}),
        200: ("AssetBundle", {"m_Container": [("assets/fixture/hinged-door.prefab", asset_info(1))]}),
    }
    if nested_generic_owner:
        objects[9] = ("Animator", {
            "m_GameObject": ptr(4), "m_Enabled": True, "m_Controller": ptr(14),
            "m_HasTransformHierarchy": True,
        })
        objects[14] = ("AnimatorController", {
            "m_Name": "Independent child owner", "m_AnimationClips": [ptr(13)],
        })
    (path / "door.bundle").write_bytes(bundle({CAB: (serialize(objects), 4)}))
    return path


APPEND_CHECK = r"""
import math
import sys

import bpy
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
blend = sys.argv[sys.argv.index("--") + 1]
with bpy.data.libraries.load(blend, link=False) as (source, target):
    assert "Door Regression" in source.collections
    target.collections = ["Door Regression"]
collection, = target.collections
scene = bpy.context.scene
scene.collection.children.link(collection)
hinge, = [obj for obj in collection.objects if obj.get("unity_name") == "Hinge"
          and obj.get("unity_game_object")]
strips = {strip.action.get("unity_name"): strip for track in hinge.animation_data.nla_tracks
          for strip in track.strips if strip.action.get("unity_name")}

def activate(name):
    for clip, strip in strips.items():
        strip.mute = clip != name

def assert_pose(frame, angle):
    scene.frame_set(frame)
    owner = hinge.evaluated_get(bpy.context.evaluated_depsgraph_get())
    actual = owner.matrix_local.to_3x3() @ Vector((1, 0, 0))
    radians = -math.radians(angle)
    expected = Vector((math.cos(radians), math.sin(radians), 0))
    assert owner.rotation_mode == "YXZ", (frame, owner.rotation_mode)
    assert (owner.matrix_local.translation - Vector((2, 0, 0))).length < 1e-5
    assert (expected - actual).length < 1e-5, (frame, angle, actual[:])

# An immediate selection at frame 1 must not require stepping away and back.
assert_pose(1, 15)
activate("Close")
assert_pose(1, 105)
assert_pose(16, 15)
activate("Open")
assert_pose(1, 15)
assert_pose(16, 105)
activate("Close")
assert_pose(1, 105)
activate("Open Close Loop")
assert_pose(16, 105)
assert_pose(76, 105)  # Third cycle, beyond the old two-repeat limit.
activate(None)
assert_pose(1, 15)
"""


@pytest.mark.parametrize("recipe", list(METHODS))
def test_packed_euler_door_first_frame_and_long_loop_after_append(tmp_path, recipe):
    source = packed_door_fixture(tmp_path / "input")
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original synthetic door audit", recipe=recipe)
    door = next(entry for entry in index["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "READY", door.get("reasons")
    assert {"action_playback", "action_loop", "packed_clip_binding"} <= set(door["qa"])
    script = tmp_path / "append_door.py"
    script.write_text(APPEND_CHECK)
    log = tmp_path / "append_door.log"
    exe = blender_executable()
    assert worker(
        [exe, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
         "--python-exit-code", "90", "--python", script, "--", library / door["file"]],
        tmp_path,
        log,
        extras=(exe.parent,),
    ) == 0, log.read_text()
