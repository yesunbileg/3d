import math
import struct
import subprocess
from copy import deepcopy
from zlib import crc32

import pytest

from gametoblend.isolation import blender_executable
from gametoblend.learning import METHODS
from gametoblend.pipeline import run
from tests.fixture import CAB, aabb, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, vec, version_tree


def packed_fixture(path, *, shading_deltas=False, stream_jump=False, morph_only=False, missing_bone_evidence=False):
    path.mkdir()
    model_name = "Animated Calibration"
    clip = filled(version_tree("AnimationClip"))
    clip.update(m_Name="Blink and Lift", m_SampleRate=30, m_MuscleClipSize=1)
    muscle = clip["m_MuscleClip"]
    muscle.update(m_StopTime=1.0, m_LoopTime=True)
    storage = muscle["m_Clip"]["data"]

    def coefficients(values, slopes):
        return [(i, 0, 0, slope, value) for i, (value, slope) in enumerate(zip(values, slopes, strict=True))]

    frames = [
        (-3.4028234663852886e38, coefficients((0, .85, 0, 0), (0, 0, 0, 0))),
        (0, coefficients((0, .85, 0, 0), (.4, .3, -.25, 100))),
        (.5, coefficients((.2, 1., -.125, 50), (.4, .3, -.25, 100))),
        (1., coefficients((.4, 1.15, -.25, 100), (0, 0, 0, 0))),
        (float("inf"), ()),
    ]
    if stream_jump:
        # The first cubic reaches 2 at .5 s. The key deliberately starts at 2.015625.
        frames[1][1][0] = (0, -32, 24, 0, 0)
        frames[2][1][0] = (0, 0, 0, -1, 2.015625)
        frames[3][1][0] = (0, 0, 0, 0, 1.375)
    raw = b"".join(struct.pack("<fi", time, len(keys)) + b"".join(struct.pack("<i4f", *key) for key in keys)
                   for time, keys in frames)
    storage["m_StreamedClip"].update(curveCount=4, data=list(struct.unpack(f"<{len(raw) // 4}I", raw)))
    half_q = math.sqrt(.5)
    storage["m_DenseClip"].update(
        m_CurveCount=4, m_FrameCount=3, m_SampleRate=2.,
        m_SampleArray=[0., 0., 0., 1., 0., half_q, 0., half_q, 0., 1., 0., 0.],
    )
    storage["m_ConstantClip"]["data"] = [1.25, .875, 1.125]
    bone = crc32(b"Stand/Slider")
    smile, other = crc32(b"Smile"), crc32(b"Other")
    clip["m_ClipBindingConstant"]["genericBindings"] = [
        {"path": path_hash, "attribute": prop, "script": ptr(), "typeID": kind,
         "customType": custom_type, "isPPtrCurve": 0}
        for path_hash, prop, kind, custom_type in [(bone, 1, 4, 0), (0, smile, 137, 20), (bone, 2, 4, 0), (0, 3, 4, 0)]
    ]
    euler_clip = filled(version_tree("AnimationClip"))
    euler_clip.update(m_Name="Euler Joint Sweep", m_SampleRate=30, m_MuscleClipSize=1)
    euler_muscle = euler_clip["m_MuscleClip"]
    euler_muscle["m_StopTime"] = 1.0
    euler_muscle["m_Clip"]["data"]["m_DenseClip"].update(
        m_CurveCount=3, m_FrameCount=3, m_SampleRate=2.,
        m_SampleArray=[0., 0., 0., 20., 30., 40., 35., -25., 50.],
    )
    euler_clip["m_ClipBindingConstant"]["genericBindings"] = [
        {"path": bone, "attribute": 4, "script": ptr(), "typeID": 4, "customType": 4, "isPPtrCurve": 0}
    ]
    xyz_clip = deepcopy(euler_clip)
    xyz_clip["m_Name"] = "XYZ Joint Sweep"
    xyz_clip["m_ClipBindingConstant"]["genericBindings"][0]["customType"] = 0
    mesh = model("Calibration Body", skinned=not morph_only)
    mesh["m_Shapes"] = {
        "channels": [{"name": name, "nameHash": shape_hash, "frameIndex": start, "frameCount": count}
                     for name, shape_hash, start, count in [("Smile", smile, 0, 2), ("Other", other, 2, 1)]],
        "fullWeights": [50., 100., 100.],
        "shapes": [{"firstVertex": i, "vertexCount": 1, "hasNormals": False, "hasTangents": False} for i in range(3)],
        "vertices": [
            {"index": index, "vertex": vec(*delta), "normal": vec(0, 0, 0), "tangent": vec(0, 0, 0)}
            for index, delta in [(30, (.25, .05, -.1)), (30, (.3, .4, -.2)), (85, (.05, .1, -.15))]
        ],
    }
    if shading_deltas:
        mesh["m_Shapes"]["shapes"][0].update(hasNormals=True, hasTangents=True)
        mesh["m_Shapes"]["vertices"][0].update(normal=vec(0, .125, 0), tangent=vec(.125, 0, 0))
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    objects = {
        10: ("GameObject", game_object(model_name, 11, 12, 13)),
        11: ("Transform", transform(10, (-.3, .15, .25), children=[16])),
        12: ("SkinnedMeshRenderer", {
            "m_Enabled": True, "m_Materials": [ptr(41), ptr(42)],
            "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535,
            "m_GameObject": ptr(10), "m_Mesh": ptr(14), "m_RootBone": ptr(16),
            "m_Bones": [ptr(16), ptr(18)], "m_AABB": aabb(), "m_BlendShapeWeights": [25., 10.],
        }),
        13: ("Animator", {"m_GameObject": ptr(10), "m_Enabled": True, "m_Controller": ptr(21), "m_HasTransformHierarchy": True}),
        14: ("Mesh", mesh),
        15: ("GameObject", game_object("Stand", 16)),
        16: ("Transform", transform(15, parent=11, children=[18])),
        17: ("GameObject", game_object("Slider", 18)),
        18: ("Transform", transform(17, (0, .85, 0), parent=16)),
        19: ("AnimationClip", clip),
        20: ("AnimationClip", euler_clip),
        21: ("AnimatorController", {"m_Name": "Fixture Controller", "m_AnimationClips": [ptr(19), ptr(20), ptr(22)]}),
        22: ("AnimationClip", xyz_clip),
        40: ("Shader", shader),
        41: ("Material", material("Calibration Amber", (.9, .6, .1, 1))),
        42: ("Material", material("Slate Finish", (.042, .19, .23, 1))),
        200: ("AssetBundle", {"m_Container": [("assets/fixture/animated-calibration.prefab", asset_info(10))]}),
    }
    if morph_only:
        objects[12][1].update(m_Bones=[], m_RootBone=ptr())
        if missing_bone_evidence:
            mesh["m_BoneNameHashes"] = [crc32(b"Stand/Slider")]
    (path / "packed-animations.bundle").write_bytes(bundle({CAB: (serialize(objects), 4)}))
    return path


@pytest.mark.parametrize("recipe", list(METHODS))
def test_packed_clip_and_in_between_shapes_play_after_reopen(tmp_path, recipe):
    source = packed_fixture(tmp_path / "input")
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original procedural packed animation and blend shapes created by the regression test",
                         recipe=recipe)
    asset = next(row for row in index["entries"] if row["name"] == "Animated Calibration")
    assert asset["status"] == "READY", (
        "packed-animations.bundle PathID 19 (Blink and Lift): frame 1/16/31 should play; "
        "PathID 14 vertex 30 should morph; " + repr(asset.get("reasons"))
    )
    assert (library / asset["file"]).is_file()
    assert {"packed_clip_binding", "action_playback", "action_loop", "blend_shape_deltas",
            "blend_shape_playback", "source_skin_deformation"} <= set(asset["qa"])
    blender = blender_executable()
    sample = tmp_path / "inspect_packed.py"
    sample.write_text(r"""
import bpy
from math import isclose, radians, sqrt
from mathutils import Matrix

scene = bpy.context.scene
nodes = {obj.get("unity_name"): obj for obj in scene.objects}
rig_mesh = next(obj for obj in scene.objects if obj.type == "MESH" and obj.get("unity_name") == "Calibration Body")
root = nodes["Animated Calibration"]
slider = nodes["Slider"]
shapes = rig_mesh.data.shape_keys
smile, other = "unity_weight_c34b2c0b", "unity_weight_18991a24"

def expect(actual, expected, label, path_id=19, clip="Blink and Lift"):
    assert all(isclose(a, e, abs_tol=.00015) for a, e in zip(actual, expected, strict=True)), (
        f"packed-animations.bundle PathID {path_id}, clip {clip}, frame {scene.frame_current}: "
        f"{label}, expected {expected}, got {tuple(actual)}"
    )

expect([shapes[smile], shapes[other]], [25, 10], "source renderer weight at rest")
playing = []
for owner in (root, slider, shapes):
    strip, = (strip for track in owner.animation_data.nla_tracks for strip in track.strips
              if strip.action.get("unity_name") == "Blink and Lift")
    assert strip.use_animated_time and strip.use_animated_time_cyclic
    strip.mute = False
    playing.append(strip)
actions = {strip.action for strip in playing}
if bpy.types.Action.bl_rna.properties.get("slots") is not None:
    take, = actions
    assert len(take.slots) == 3
    assert {strip.action_slot.handle for strip in playing} == {slot.handle for slot in take.slots}
else:
    assert len(actions) == 3

for frame, pos, rotation, weight in (
    (1, (0, 0, .85), (1, 0, 0, 0), 0),
    (16, (.2, -.125, 1), (sqrt(.5), 0, 0, -sqrt(.5)), 50),
    (60.5, (.3933333333, -.2458333333, 1.145), (sqrt(.5)/30, 0, 0, -(29+sqrt(.5))/30), 98.3333333333),
    (61, (0, 0, .85), (1, 0, 0, 0), 0),
    (38.5, (.1, -.0625, .925), ((1 + sqrt(.5)) / 2, 0, 0, -sqrt(.5) / 2), 25),
    (76, (.2, -.125, 1), (sqrt(.5), 0, 0, -sqrt(.5)), 50),
    (106, (.2, -.125, 1), (sqrt(.5), 0, 0, -sqrt(.5)), 50),
):
    scene.frame_set(int(frame), subframe=frame - int(frame))
    deps = bpy.context.evaluated_depsgraph_get()
    actual = slider.evaluated_get(deps)
    current_keys = shapes.evaluated_get(deps)
    expect(actual.location, pos, "Slider Transform location")
    expect(actual.rotation_quaternion, rotation, "Slider Transform quaternion")
    expect(root.evaluated_get(deps).scale, (1.25, 1.125, .875), "Animator root Transform scale")
    expect((current_keys[smile], current_keys[other]), (weight, 10), "Smile and Other controls")
    if frame == 16:
        expect((current_keys.key_blocks["Smile"].value,
                current_keys.key_blocks["Unity frame c34b2c0b 1"].value), (0, 1), "50% in-between key")
        expect(rig_mesh.evaluated_get(deps).data.vertices[30].co, (-.15, -.025, 1.34),
               "mesh PathID 14 vertex 30 after morph and skinning")

for strip in playing:
    strip.mute = True
convert_axes = Matrix(((1, 0, 0), (0, 0, 1), (0, 1, 0)))
for path_id, name, source_order, blender_order in [(20, "Euler Joint Sweep", "ZXY", "YXZ"),
                                                   (22, "XYZ Joint Sweep", "XYZ", "XZY")]:
    strip, = (strip for track in slider.animation_data.nla_tracks for strip in track.strips
              if strip.action.get("unity_name") == name)
    strip.mute = False
    for frame, angles in [(1, (0, 0, 0)), (16, (20, 30, 40)), (31, (35, -25, 50))]:
        scene.frame_set(frame)
        actual = slider.evaluated_get(bpy.context.evaluated_depsgraph_get())
        assert actual.rotation_mode == blender_order, (path_id, name, frame, blender_order, actual.rotation_mode)
        by_axis = dict(zip("XYZ", angles, strict=True))
        unity = Matrix.Identity(3)
        for axis in source_order:
            unity = Matrix.Rotation(radians(by_axis[axis]), 3, axis) @ unity
        expected = convert_axes @ unity @ convert_axes
        for actual_row, expected_row in zip(actual.matrix_basis.to_3x3(), expected, strict=True):
            expect(actual_row, expected_row, "Slider rotation matrix", path_id, name)
    strip.mute = True
""")
    checked = subprocess.run([blender, "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
                              str(library / asset["file"]), "--python-exit-code", "90", "--python", str(sample)],
                             capture_output=True, text=True, timeout=90)
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_blend_shape_shading_deltas_use_preview_status(tmp_path):
    source = packed_fixture(tmp_path / "input", shading_deltas=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original procedural morph with authored normal and tangent deltas")
    asset = next(row for row in index["entries"] if row["name"] == "Animated Calibration")
    assert asset["status"] == "PREVIEW", (
        "packed-animations.bundle Mesh PathID 14, Smile weight 50 / clip PathID 19 frame 16", asset
    )
    assert "packed-animations.bundle Mesh PathID 14" in asset["preview_reasons"][0]
    assert "normal and tangent deltas as mesh attributes" in asset["preview_reasons"][0]
    assert {"blend_shape_deltas", "blend_shape_playback"} <= set(asset["qa"])
    assert (library / asset["file"]).is_file()


@pytest.mark.parametrize("recipe", list(METHODS))
def test_streamed_polynomial_snap_survives_blender_reload(tmp_path, recipe):
    source = packed_fixture(tmp_path / "input", stream_jump=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original procedural stream with a separate sampled endpoint", recipe=recipe)
    asset = next(row for row in index["entries"] if row["name"] == "Animated Calibration")
    label = "packed-animations.bundle PathID 19, Blink and Lift, frame 16"
    assert asset["status"] == "READY", (label, "expected key 2.015625 following cubic limit 2", asset.get("reasons"))
    assert "streamed_polynomial_endpoints" in asset["qa"]
    script = tmp_path / "stream_jump.py"
    script.write_text("""
import bpy
from math import isclose

obj = next(obj for obj in bpy.context.scene.objects if obj.get("unity_name") == "Slider")
strip, = (strip for track in obj.animation_data.nla_tracks for strip in track.strips
          if strip.action.get("unity_name") == "Blink and Lift")
action = strip.action
curves = (action.layers[0].strips[0].channelbag(strip.action_slot).fcurves
          if hasattr(action, "slots") else action.fcurves)
curve = curves.find("location", index=0)
strip.mute = False
scene = bpy.context.scene
keys = ((1, 0), (8.5, 1), (15.999, 2), (16, 2.015625), (46, 2.015625))
for frame, wanted in (*keys, (61, 1.375)):
    actual = curve.evaluate(frame - 1)
    assert isclose(actual, wanted, abs_tol=1e-5), (frame, "FCurve", wanted, actual)
for frame, wanted in (*keys, (61, 0), (76, 2.015625)):
    scene.frame_set(int(frame), subframe=frame-int(frame))
    actual = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).location.x
    assert isclose(actual, wanted, abs_tol=1e-5), (frame, "NLA", wanted, actual)
""")
    checked = subprocess.run([blender_executable(), "--background", "--threads", "2", "--disable-autoexec",
                              str(library / asset["file"]), "--python-exit-code", "90", "--python", str(script)],
                             capture_output=True, text=True, timeout=90)
    assert checked.returncode == 0, label + "\n" + checked.stdout + checked.stderr


@pytest.mark.parametrize("recipe", list(METHODS))
def test_morph_only_renderer_playback(tmp_path, recipe):
    source = packed_fixture(tmp_path / "input", morph_only=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original bone-free morph-only regression fixture", recipe=recipe)
    asset = next(row for row in index["entries"] if row["name"] == "Animated Calibration")
    assert asset["status"] == "READY", ("PathID 12 / Mesh 14", asset.get("reasons"))
    assert {"blend_shape_playback", "morph_only_renderer"} <= set(asset["qa"])
    assert "source_skin_deformation" not in asset["qa"]
    sample = tmp_path / "inspect_morph_only.py"
    sample.write_text("""
import bpy
from math import isclose
scene = bpy.context.scene
mesh, = [o for o in scene.objects if o.type == "MESH" and o.get("unity_name") == "Calibration Body"]
assert not any(o.type == "ARMATURE" for o in scene.objects)
assert not mesh.modifiers
keys = mesh.data.shape_keys
base = mesh.data.vertices[30].co.copy()
strip, = (strip for track in keys.animation_data.nla_tracks for strip in track.strips
          if strip.action.get("unity_name") == "Blink and Lift")
strip.mute = False
strip.use_animated_time = False
strip.frame_end = 31.
for frame, weight, delta in [(1,0,(0,0,0)), (16,50,(.25,-.1,.05)), (31,100,(.3,-.2,.4))]:
    scene.frame_set(frame)
    deps = bpy.context.evaluated_depsgraph_get()
    actual = mesh.evaluated_get(deps).data.vertices[30].co
    assert isclose(keys.evaluated_get(deps)["unity_weight_c34b2c0b"], weight, abs_tol=.00015)
    assert all(isclose(a,b+d,abs_tol=.00015) for a,b,d in zip(actual,base,delta))
""")
    checked = subprocess.run([blender_executable(), "--background", "--threads", "2", "--factory-startup",
                              "--disable-autoexec", str(library / asset["file"]), "--python-exit-code", "90",
                              "--python", str(sample)], capture_output=True, text=True, timeout=90)
    assert checked.returncode == 0, checked.stdout + checked.stderr


def test_morph_only_unresolved_bone_hash_is_hold(tmp_path):
    source = packed_fixture(tmp_path / "input", morph_only=True, missing_bone_evidence=True)
    _, index = run(source, tmp_path / "out", tmp_path / "history.db", "Original incomplete bone evidence fixture")
    asset = next(row for row in index["entries"] if row["name"] == "Animated Calibration")
    assert asset["status"] == "HOLD"
    assert any("explicit bone pointers" in reason for reason in asset["reasons"])
