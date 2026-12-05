"""Run native exporter curves against Blender's actual Collection Append."""
from pathlib import Path
import math
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gametoblend.blender_worker import MAX_FRAME, actions_for_nodes, action_channels

destination = Path(sys.argv[-1]) / "native-actions.blend"
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.fps = 30
collection = bpy.data.collections.new("Motion Fixture")
scene.collection.children.link(collection)
collection.asset_mark()
nodes = {}
clips = []
for label, wrap in (("finite", 1), ("loop", 2), ("hold", 8), ("repeat", 1)):
    owner = bpy.data.objects.new(label, None)
    nodes[label] = owner
    collection.objects.link(owner)
    clips.append({"id": label, "name": label, "owner": label, "wrap": wrap, "duration": 1.,
                  "curves": [{"node": label, "path": "location", "channels": [
                      [[0., 0., 0., 0., "LINEAR", 0.],
                       [1., 6. if axis == 0 else 0., 0., 0., "LINEAR", 0.]] for axis in range(3)]}]})
actions_for_nodes({"actions": clips}, nodes, {})
for owner in nodes.values():
    owner.animation_data.nla_tracks[-1].strips[0].mute = False
nodes["repeat"].animation_data.nla_tracks[-1].strips[0].repeat = 3.
# Property-only ordinary driver, which must remain unchanged and evaluable.
nodes["finite"]["measured"] = 0.
driver = nodes["finite"].driver_add('["measured"]').driver
variable = driver.variables.new()
variable.name = "x"
variable.targets[0].id = nodes["hold"]
variable.targets[0].data_path = "location[0]"
driver.expression = "x * 2"
assert driver.is_simple_expression


def check(expected, seconds, scene, items):
    fps = scene.render.fps / scene.render.fps_base
    frame = 1 + seconds * fps
    scene.frame_set(math.floor(frame), subframe=frame % 1)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    actual = items.evaluated_get(depsgraph).location.x
    assert math.isclose(expected, actual, abs_tol=2e-5), (fps, items.name, seconds, expected, actual)


def action_keyframes(collection):
    actions = {strip.action for obj in collection.all_objects if obj.animation_data
               for track in obj.animation_data.nla_tracks for strip in track.strips}
    return {action.name: [tuple(key.co) for _, curves in action_channels(action)
                         for curve in curves for key in curve.keyframe_points] for action in actions}


# Old code: compare Blender's ordinary open vs Append without remapping.
if "--stock-only" in sys.argv:
    bpy.ops.wm.save_as_mainfile(filepath=str(destination))
    for fps, expected in ((24, 2.4), (60, 6.0)):
        bpy.ops.wm.read_factory_settings(use_empty=True)
        scene = bpy.context.scene
        scene.render.fps = fps
        with bpy.data.libraries.load(str(destination), link=False) as (_, target):
            target.collections = ["Motion Fixture"]
        collection = target.collections[0]
        scene.collection.children.link(collection)
        check(expected, .5, scene, collection.objects["finite"])
        print("Stock Append: ", fps, "FPS, 0.5 seconds, expected source pose 3, got", expected, flush=True)
    raise SystemExit

from gametoblend.blender_retime import note_native_timebase, retime_collection, register, unregister

note_native_timebase(collection, 30)
bpy.ops.wm.save_as_mainfile(filepath=str(destination))
bpy.ops.wm.open_mainfile(filepath=str(destination))
check(3., .5, bpy.context.scene, bpy.data.objects["finite"])

for fps, base in ((24, 1.001), (24, 1.0), (30, 1.0), (60, 1.0)):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps, scene.render.fps_base = fps, base
    with bpy.data.libraries.load(str(destination), link=False) as (_, target):
        target.collections = ["Motion Fixture"]
    collection = target.collections[0]
    scene.collection.children.link(collection)
    keys = action_keyframes(collection)
    initial_end = scene.frame_end
    rates = scene.render.fps, scene.render.fps_base
    if fps == 60:
        # Exercise the same operator exposed through the artist's F3 command.
        bpy.context.view_layer.objects.active = collection.objects["finite"]
        register()
        try:
            assert bpy.ops.object.gametoblend_retime_collection() == {"FINISHED"}
        finally:
            unregister()
    else:
        assert retime_collection(collection, scene) == (0 if fps == 30 else 8)
    assert retime_collection(collection, scene) == 0
    assert (scene.render.fps, scene.render.fps_base) == rates
    assert scene.frame_end == initial_end
    assert keys == action_keyframes(collection)
    finite, loop, hold, repeat = [collection.objects[n] for n in ("finite", "loop", "hold", "repeat")]
    assert loop.animation_data.nla_tracks[-1].strips[0].frame_end == MAX_FRAME
    assert repeat.animation_data.nla_tracks[-1].strips[0].repeat == 3.
    for seconds in (.125, .5, .875):
        check(6 * seconds, seconds, scene, finite)
        check(6 * seconds, seconds + 2., scene, repeat)
        check(6 * seconds, seconds + 3., scene, loop)
    check(6., 2., scene, hold)
    scene.frame_set(math.floor(1 + fps / base / 2), subframe=(1 + fps / base / 2) % 1)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    assert math.isclose(finite.evaluated_get(depsgraph)["measured"], 6., abs_tol=2e-5)
    print("Verified seconds, repeats, indefinite periods and driver:", fps, base,
          flush=True)

# Refuse data shared with a second scene before changing even one strip.
original_strip = collection.objects["finite"].animation_data.nla_tracks[-1].strips[0]
original_scale = original_strip.scale
other = bpy.data.scenes.new("Must not be modified")
other.collection.children.link(collection)
scene.render.fps = 24
try:
    retime_collection(collection, scene)
except ValueError as exc:
    assert "reused" in str(exc), exc
else:
    raise AssertionError("Retimed a Collection shared by two different scenes")
assert original_strip.scale == original_scale
