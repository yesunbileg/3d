import subprocess
from pathlib import Path

from gametoblend.isolation import blender_executable


def test_rigged_fbx_preserves_both_importer_takes_after_collection_append(tmp_path):
    blender = blender_executable()
    assert blender, "Blender is required; set GAMETOBLEND_BLENDER"
    script = tmp_path / "check_fbx_takes.py"
    script.write_text(r'''
from hashlib import sha256
import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, sys.argv[-1])
from gametoblend.blender_worker import import_package_fbx, retain_fbx_takes
from gametoblend.common import Hold

stage = Path(__file__).parent
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps = 24
arm = bpy.data.armatures.new("Skeleton")
rig = bpy.data.objects.new("Rig", arm)
scene.collection.objects.link(rig)
bpy.context.view_layer.objects.active = rig
rig.select_set(True)
bpy.ops.object.mode_set(mode="EDIT")
bone = arm.edit_bones.new("Joint")
bone.head = (0, 0, 0)
bone.tail = (0, 0, 1)
bpy.ops.object.mode_set(mode="OBJECT")
mesh = bpy.data.meshes.new("Geometry")
mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
obj = bpy.data.objects.new("Surface", mesh)
scene.collection.objects.link(obj)
mesh.materials.append(bpy.data.materials.new("Mat"))
obj.vertex_groups.new(name="Joint").add([0, 1, 2], 1, "REPLACE")
obj.parent = rig
obj.modifiers.new("Skin", "ARMATURE").object = rig

bone = rig.pose.bones["Joint"]
animation = rig.animation_data_create()
for label, value in (("Forward", .375), ("Backward", -.625)):
    action = bpy.data.actions.new(label)
    action.use_fake_user = True
    animation.action = action
    for frame, offset in ((7, 0.), (11, value), (15, value / 2)):
        bone.location.x = offset
        bone.keyframe_insert(data_path="location", index=0, frame=frame)
    animation.action = None
fbx = stage / "takes.fbx"
bpy.ops.export_scene.fbx(filepath=str(fbx), add_leaf_bones=False, bake_anim_use_nla_strips=False,
                         bake_anim_use_all_actions=True, bake_anim_simplify_factor=0.)

def poses(rig, action):
    anim = rig.animation_data
    saved_action = anim.action
    saved_slot = anim.action_slot
    anim.action = action
    anim.action_slot = action.slots[0]
    result = []
    first, last = list(action.frame_range)
    for frame in (int(first), int((first + last) / 2), int(last)):
        bpy.context.scene.frame_set(frame)
        matrix = rig.evaluated_get(bpy.context.evaluated_depsgraph_get()).pose.bones["Joint"].matrix
        result.extend(matrix.translation)
    anim.action = saved_action
    if saved_action is not None:
        anim.action_slot = saved_slot
    return result

# Establish independent evaluated baseline directly from Blender's stock import.
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=str(fbx), anim_offset=0.0)
rig = bpy.data.objects["Rig"]
initial = rig.animation_data.action.name
expected = {action.name: poses(rig, action) for action in bpy.data.actions}
ranges = {action.name: list(action.frame_range) for action in bpy.data.actions}
assert len(expected) == 2, expected
assert len({tuple(samples) for samples in expected.values()}) == 2, expected

bpy.ops.wm.read_factory_settings(use_empty=True)
lib = bpy.data.collections.new("Packaged")
bpy.context.scene.collection.children.link(lib)
materials = {"Mat": [{
    "spec": {"id": "mat", "name": "Mat", "shader": "Standard", "shader_id": "builtin",
             "original": {}, "tint": [0.4, 0.5, 0.6, 1.0], "unlit": False, "metallic": 0.0,
             "roughness": 0.5, "base": None},
    "source": {}, "images": {}, "dependencies": {}, "edges": [],
}]}
(stage / "materials.json").write_text(json.dumps(materials))
spec = {"fbx": fbx.name, "asset": {"source": {"sha256": sha256(fbx.read_bytes()).hexdigest()}},
        "materials": "materials.json"}
import_package_fbx(spec, stage, lib)
saved = stage / "takes.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(saved))

for reopen in (True, False):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if reopen:
        bpy.ops.wm.open_mainfile(filepath=str(saved), use_scripts=False)
    else:
        with bpy.data.libraries.load(str(saved), link=False) as (_, data):
            data.collections = ["Packaged"]
        bpy.context.scene.collection.children.link(data.collections[0])
    assert {action.name for action in bpy.data.actions} == set(expected), (reopen, list(bpy.data.actions.keys()))
    rig = bpy.data.collections["Packaged"].objects["Rig"]
    assert rig.animation_data.action.name == initial
    for action in bpy.data.actions:
        assert list(action.frame_range) == ranges[action.name], action.frame_range
        assert max(abs(a - b) for a, b in zip(poses(rig, action), expected[action.name], strict=True)) <= 2e-6
    anim = rig.animation_data
    track, = anim.nla_tracks
    assert track.mute
    strip, = track.strips
    assert strip.action.name != initial and strip.action_slot == strip.action.slots[0]
    active, active_slot = anim.action, anim.action_slot
    anim.action = None
    track.mute = False
    scene = bpy.context.scene
    first, last = ranges[strip.action.name]
    via_nla = []
    for frame in (int(first), int((first + last) / 2), int(last)):
        scene.frame_set(frame)
        evaluated = rig.evaluated_get(bpy.context.evaluated_depsgraph_get())
        via_nla.extend(evaluated.pose.bones["Joint"].matrix.translation)
    assert max(abs(a - b) for a, b in zip(via_nla, expected[strip.action.name], strict=True)) <= 2e-6, via_nla
    track.mute = True
    anim.action = active
    anim.action_slot = active_slot
    print("FBX takes evaluated:", "reopen" if reopen else "Append", sorted(expected), flush=True)

# An Action name or an otherwise compatible Slot does not prove an owner.
unproven = bpy.data.actions.new("Rig|not-imported")
unproven.slots.new("OBJECT", "Slot")
try:
    retain_fbx_takes(bpy.data.collections["Packaged"], {unproven}, {})
except Hold as exc:
    assert "Cannot prove the imported owner" in str(exc), str(exc)
else:
    raise AssertionError("owner was guessed")
''')
    result = subprocess.run(
        [str(blender), "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
         "--python-exit-code", "90", "--python", str(script), "--", str(Path(__file__).resolve().parents[1])],
        capture_output=True, text=True, timeout=70,
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 0, diagnostics
    assert "FBX takes evaluated: reopen" in diagnostics and "FBX takes evaluated: Append" in diagnostics


def test_fbx_stashed_take_preserves_fractional_and_negative_frame_coordinates(tmp_path):
    blender = blender_executable()
    assert blender, "Blender is required; set GAMETOBLEND_BLENDER"
    script = tmp_path / "fractional_takes.py"
    script.write_text(r'''
import math
import sys

import bpy

sys.path.insert(0, sys.argv[-1])
from gametoblend.blender_worker import retain_fbx_takes
from gametoblend.common import Hold

scene = bpy.context.scene
collection = bpy.data.collections.new("Packaged")
scene.collection.children.link(collection)
owner = bpy.data.objects.new("Owner", None)
collection.objects.link(owner)
anim = owner.animation_data_create()

for first, last in ((-3.75, -0.25), (-0.75, 3.25), (7.25, 7.75), (10.25, 13.75)):
    action = bpy.data.actions.new("Take")
    anim.action = action
    for frame, value in ((first, 2.), (last, 6.)):
        owner.location.x = value
        owner.keyframe_insert(data_path="location", index=0, frame=frame)
    def sample(frame):
        scene.frame_set(math.floor(frame), subframe=frame - math.floor(frame))
        return owner.evaluated_get(bpy.context.evaluated_depsgraph_get()).location.x
    samples = (first, (first + last) / 2., last)
    expected = [sample(frame) for frame in samples]
    assert expected == [2., 4., 6.], expected
    anim.action = None
    retain_fbx_takes(collection, {action}, {action: {owner}})
    track, = anim.nla_tracks
    strip, = track.strips
    assert track.mute
    assert (strip.frame_start, strip.frame_end) == (first, last), (first, last, strip.frame_start, strip.frame_end)
    assert (strip.action_frame_start, strip.action_frame_end) == (first, last)
    track.mute = False
    actual = [sample(frame) for frame in samples]
    assert all(abs(a-b) < 1e-5 for a, b in zip(actual, expected, strict=True)), (samples, actual, expected)
    anim.nla_tracks.remove(track)

action = bpy.data.actions.new("Zero duration")
anim.action = action
owner.keyframe_insert(data_path="location", index=0, frame=0.75)
anim.action = None
try:
    retain_fbx_takes(collection, {action}, {action: {owner}})
except Hold as exc:
    assert "non-positive duration" in str(exc), str(exc)
else:
    raise AssertionError("zero-duration NLA take should fail closed")
assert not len(anim.nla_tracks)
''')
    result = subprocess.run(
        [str(blender), "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
         "--python-exit-code", "90", "--python", str(script), "--", str(Path(__file__).resolve().parents[1])],
        capture_output=True, text=True, timeout=70,
    )
    assert result.returncode == 0, result.stdout + result.stderr
