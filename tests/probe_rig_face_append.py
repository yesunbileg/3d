"""Check the authored packed animation, morph and skin together after Collection Append."""
import math
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gametoblend.blender_retime import register, unregister


def expect(actual, expected, label):
    assert all(math.isclose(a, b, rel_tol=0, abs_tol=.00015)
               for a, b in zip(actual, expected, strict=True)), (label, tuple(actual), expected)


blend = sys.argv[sys.argv.index("--") + 1]
for fps, base in ((24, 1.001), (24, 1), (30, 1), (60, 1)):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps, scene.render.fps_base = fps, base
    with bpy.data.libraries.load(blend, link=False, assets_only=True) as (source, target):
        assert "Animated Calibration" in source.collections
        target.collections = ["Animated Calibration"]
    collection, = target.collections
    scene.collection.children.link(collection)
    nodes = {obj.get("unity_name"): obj for obj in collection.all_objects if obj.get("unity_game_object")}
    root, slider = nodes["Animated Calibration"], nodes["Slider"]
    mesh, = (obj for obj in collection.all_objects if obj.type == "MESH")
    rig, = (modifier.object for modifier in mesh.modifiers if modifier.type == "ARMATURE")
    assert rig in collection.all_objects[:] and len(rig.data.bones) == 2
    bones = {bone.constraints["Unity Transform"].target: bone for bone in rig.pose.bones}
    stand_bone, slider_bone = bones[nodes["Stand"]], bones[slider]
    assert slider_bone.parent == stand_bone
    expect(stand_bone.bone.matrix_local.translation, (0, 0, 0), "Stand bind")
    expect(slider_bone.bone.matrix_local.translation, (0, 0, .85), "Slider bind")
    # In the source model, vertices between .25 and 1.1 high share both bones.
    vertex = next(v for v in mesh.data.vertices if .25 < v.co.z < 1.1)
    weights = [mesh.vertex_groups[bone.name].weight(vertex.index) for bone in (stand_bone, slider_bone)]
    expect(weights, (.55, .45), "shared skin weights")

    shapes = mesh.data.shape_keys
    smile, other = "unity_weight_c34b2c0b", "unity_weight_18991a24"
    expect((shapes[smile], shapes[other]), (25, 10), "rest face")
    bpy.context.view_layer.objects.active = root
    register()
    try:
        assert bpy.ops.object.gametoblend_retime_collection() == {"FINISHED"}, (fps, base)
    finally:
        unregister()
    for owner in (root, slider, shapes):
        strip, = (strip for track in owner.animation_data.nla_tracks for strip in track.strips
                  if strip.action.get("unity_name") == "Blink and Lift")
        strip.mute = False

    # Source seconds in the one-second looping clip, including the third cycle.
    for seconds, location, weight in ((0, (0, 0, .85), 0), (.25, (.1, -.0625, .925), 25),
                                      (.5, (.2, -.125, 1), 50), (2.5, (.2, -.125, 1), 50)):
        frame = 1 + seconds * scene.render.fps / scene.render.fps_base
        scene.frame_set(math.floor(frame), subframe=frame % 1)
        graph = bpy.context.evaluated_depsgraph_get()
        joint = slider.evaluated_get(graph)
        face = shapes.evaluated_get(graph)
        label = (fps, base, seconds)
        expect(joint.location, location, (label, "joint position"))
        expect((face[smile], face[other]), (weight, 10), (label, "face controls"))
        if weight == 50:
            expect(joint.rotation_quaternion, (math.sqrt(.5), 0, 0, -math.sqrt(.5)), (label, "joint rotation"))
            expect((face.key_blocks["Smile"].value, face.key_blocks["Unity frame c34b2c0b 1"].value),
                   (0, 1), (label, "50% in-between"))
            expect(mesh.evaluated_get(graph).data.vertices[30].co, (-.15, -.025, 1.34),
                   (label, "morphed and skinned vertex 30"))
