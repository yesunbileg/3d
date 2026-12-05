"""Blender-only render oracle for the synthetic WzTerrain RGB material fixture."""

import hashlib
import json
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gametoblend.blender_worker import assign_material, load_images
from gametoblend.common import file_hash


directory = Path(sys.argv[-1])
spec = json.loads((directory / "material.json").read_text())
base = spec["base"]["image"]
secondary = spec["retained_textures"]["_SecondTex"]["image"]
image_path = directory / "asymmetric.png"
image_settings = {
    uid: {
        "sha256": file_hash(image_path), "path": image_path.name, "name": "Synthetic",
        "color_space": 1, "alpha_mode": "CHANNEL_PACKED" if uid.endswith("-packed") else "STRAIGHT",
        "filter": 0, "wrap": 1,
    }
    for uid in (base, secondary)
}
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.cycles.samples = 2
scene.view_settings.view_transform = "Standard"
scene.render.dither_intensity = 0
scene.render.resolution_x = scene.render.resolution_y = 64
scene.render.resolution_percentage = 100
camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
scene.collection.objects.link(camera)
scene.camera = camera
camera.location = (0, 0, 3)
camera.data.type = "ORTHO"
camera.data.ortho_scale = 2
bpy.ops.mesh.primitive_plane_add(size=2)
bpy.context.object.data.uv_layers[0].name = "UV0"
images = load_images({"images": image_settings}, directory)
material = assign_material(spec, images, image_settings)
bpy.context.object.data.materials.append(material)
for source in set(images.values()):
    source.pack()
blend = directory / "terrain.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(blend))
image_path.unlink()
bpy.ops.wm.open_mainfile(filepath=str(blend), load_ui=False)

material = next(mat for mat in bpy.data.materials if mat.get("unity_id") == spec["id"])
graph = material.node_tree
base_node = graph.nodes["Source Base Texture"]
extra = graph.nodes["Source Unmapped _SecondTex Texture"]
for node, image_id in ((base_node, base), (extra, secondary)):
    packed = node.image.packed_file
    assert packed is not None
    assert hashlib.sha256(packed.data).hexdigest() == image_settings[image_id]["sha256"]
assert not any(socket.is_linked for socket in extra.outputs)
assert not base_node.outputs["Alpha"].is_linked
assert graph.nodes["GameToBlend Shader"].inputs["Base Color"].links[0].from_node.name == "Source Tint"
# Sample the reopened graph's actual RGB branch without a lighting or Unity
# photometry claim. This temporary probe is never saved into the .blend.
emission = graph.nodes.new("ShaderNodeEmission")
graph.links.new(graph.nodes["Source Tint"].outputs[0], emission.inputs[0])
output = next(node for node in graph.nodes if node.type == "OUTPUT_MATERIAL")
graph.links.new(emission.outputs[0], output.inputs["Surface"])
bpy.context.scene.render.filepath = str(directory / "reopened.png")
bpy.ops.render.render(write_still=True)
