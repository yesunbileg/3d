"""Blender-only pixel probe of the archived source branches, not a lighting comparison."""
import json
from pathlib import Path
import sys

import bpy


blend, out, variant, *options = sys.argv[sys.argv.index("--") + 1:]
directory = Path(out)
if options == ["append"]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    with bpy.data.libraries.load(blend, link=False, assets_only=True) as (source, target):
        assert "Survey Beacon" in source.collections
        target.collections = ["Survey Beacon"]
    collection, = target.collections
    bpy.context.scene.collection.children.link(collection)
else:
    assert options in ([], ["reopen"])
    bpy.ops.wm.open_mainfile(filepath=blend, load_ui=False, use_scripts=False)
scene = bpy.context.scene
material = next(m for m in bpy.data.materials if m.get("unity_name") == "Panel Finish")
graph = material.node_tree
shader = graph.nodes["GameToBlend Shader"]
base = graph.nodes["Source Emission Texture" if variant == "emission" else "Source Base Texture"]
assert base.image.packed_file
(directory / "material.json").write_text(json.dumps({
    "alpha_mode": base.image.alpha_mode, "color_space": base.image.colorspace_settings.name,
    "alpha_linked": base.outputs["Alpha"].is_linked,
}))

# The probe replaces only the material's output in memory after reopening, so
# the render samples the exported input branch independently of lights/BRDF.
for obj in list(scene.objects):
    obj.hide_render = True
scene.render.engine = "CYCLES"
scene.cycles.samples = 2
scene.view_settings.view_transform = "Standard"
scene.render.dither_intensity = 0
scene.render.resolution_x = scene.render.resolution_y = 64
scene.render.resolution_percentage = 100
scene.render.film_transparent = False
camera = bpy.data.objects.new("probe-camera", bpy.data.cameras.new("probe-camera"))
scene.collection.objects.link(camera)
scene.camera = camera
camera.location = (0, 0, 3)
camera.data.type = "ORTHO"
camera.data.ortho_scale = 2
bpy.ops.mesh.primitive_plane_add(size=2, location=(0, 0, 0), rotation=(0, 0, 0))
bpy.context.object.data.uv_layers[0].name = "UV0"
bpy.context.object.data.materials.append(material)
output = next(n for n in graph.nodes if n.type == "OUTPUT_MATERIAL")
emission = graph.nodes.new("ShaderNodeEmission")
graph.links.new(emission.outputs[0], output.inputs["Surface"])


def render(socket, name):
    graph.links.new(socket, emission.inputs[0])
    scene.render.filepath = str(directory / name)
    bpy.ops.render.render(write_still=True)


if variant == "emission":
    (directory / "emission-source.png").write_bytes(base.image.packed_file.data)
    emission.inputs["Strength"].default_value = shader.inputs["Emission Strength"].default_value
    render(shader.inputs["Emission Color"].links[0].from_socket, "emission.png")
else:
    render(shader.inputs["Base Color"].links[0].from_socket, "albedo.png")
    if variant != "opaque":
        key = "Alpha" if variant == "cutout" else "Roughness"
        render(shader.inputs[key].links[0].from_socket, "data.png")
