import subprocess
from pathlib import Path

from gametoblend.isolation import blender_executable


def test_fbx_keeps_source_frames_and_nonzero_take_start(tmp_path):
    blender = blender_executable()
    assert blender, "Blender is required but not found; set GAMETOBLEND_BLENDER"
    script = tmp_path / "fbx_timing.py"
    script.write_text(r'''
from hashlib import sha256
import json
import sys
from pathlib import Path
import bpy

stage = Path(__file__).parent
sys.path.insert(0, sys.argv[-1])
from gametoblend.blender_worker import import_package_fbx

def fixture(first):
    last = first + 8
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.fps = 24
    scene.frame_start, scene.frame_end = first, last
    mesh = bpy.data.meshes.new("Timing geometry")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
    obj = bpy.data.objects.new("Timing object", mesh)
    scene.collection.objects.link(obj)
    mesh.materials.append(bpy.data.materials.new("Timing material"))
    for frame, offset in ((first, 0.0), (first + 3, 0.5), (last, 0.125)):
        obj.location.x = offset
        obj.keyframe_insert(data_path="location", frame=frame, index=0)
    expected = {}
    for frame in range(first, last + 1):
        scene.frame_set(frame)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        expected[frame] = obj.evaluated_get(depsgraph).matrix_world.translation.x
    fbx = stage / f"timing-{first}.fbx"
    bpy.ops.export_scene.fbx(filepath=str(fbx), add_leaf_bones=False, bake_anim_use_nla_strips=False,
                             bake_anim_use_all_actions=False, bake_anim_simplify_factor=0.0)
    return fbx, expected

def frame_range(action):
    return list(action.frame_range)

for first in (0, 1, 7, 247):
    fbx, expected = fixture(first)
    last = max(expected)

    # Independently compare the upstream default and explicit zero offset.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(fbx), use_image_search=False, use_custom_props=False)
    default_range = frame_range(bpy.data.objects["Timing object"].animation_data.action)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(fbx), use_image_search=False, use_custom_props=False, anim_offset=0.0)
    raw_range = frame_range(bpy.data.objects["Timing object"].animation_data.action)
    print(f"FBX fixture first={first}: default={default_range}, explicit zero={raw_range}", flush=True)
    assert default_range == [first + 1, last + 1], default_range
    assert raw_range == [first, last], raw_range

    bpy.ops.wm.read_factory_settings(use_empty=True)
    lib = bpy.data.collections.new("Packaged")
    bpy.context.scene.collection.children.link(lib)
    library = {
        "Timing material": [{
            "spec": {
                "id": "timing-material", "name": "Timing material", "shader": "Standard",
                "shader_id": "builtin", "original": {}, "tint": [0.4, 0.5, 0.6, 1.0],
                "unlit": False, "metallic": 0.0, "roughness": 0.5, "base": None,
            },
            "source": {}, "images": {}, "dependencies": {}, "edges": [],
        }],
    }
    (stage / "materials.json").write_text(json.dumps(library))
    spec = {
        "fbx": fbx.name,
        "asset": {"source": {"sha256": sha256(fbx.read_bytes()).hexdigest()}},
        "materials": "materials.json",
    }
    meshes, _ = import_package_fbx(spec, stage, lib)
    assert len(meshes) == 1
    saved = stage / f"timing-{first}.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(saved))
    bpy.ops.wm.open_mainfile(filepath=str(saved), use_scripts=False)
    obj = bpy.data.objects["Timing object"]
    actual = frame_range(obj.animation_data.action)
    assert actual == [first, last], f"packaged frame range {actual} != {first, last}"
    scene = bpy.context.scene
    assert scene.frame_start <= first <= last <= scene.frame_end, (scene.frame_start, scene.frame_end)
    assert scene.render.fps / scene.render.fps_base == 24
    saved_timing = json.loads(bpy.data.collections["Packaged"]["fbx_timing"])
    assert saved_timing["anim_offset"] == 0.0
    assert saved_timing["action_ranges"] == {obj.animation_data.action.name: actual}
    assert saved_timing["playback_range"] == [scene.frame_start, scene.frame_end]
    errors = []
    for frame, position in expected.items():
        scene.frame_set(frame)
        depsgraph = bpy.context.evaluated_depsgraph_get()
        actual_position = obj.evaluated_get(depsgraph).matrix_world.translation.x
        errors.append(abs(actual_position - position))
    assert max(errors) < 2e-6, errors
    print(f"FBX packaged range={actual} 24 fps max position delta={max(errors)}", flush=True)
''')
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [str(blender), "--background", "--threads", "2", "--factory-startup", "--disable-autoexec",
         "--python-exit-code", "90", "--python", str(script), "--", str(repo)],
        capture_output=True, text=True, timeout=75,
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 0, diagnostics
    assert diagnostics.count("24 fps max position delta=") == 4, diagnostics
