"""Executed by Blender's Python in the local file-decoding sandbox."""
import hashlib
import math
import struct
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gametoblend.animation import channel_sample
from gametoblend.blender_retime import TIMEBASE, note_native_timebase
from gametoblend.common import Hold, artifact, data_hash, dump, encode, error_text, file_hash, read, safe_name
from gametoblend.materials import SHADERS, material_approximations

UNITY_TO_BLEND = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
AXES = (0, 2, 1)
FPS = 30
TOL = 2e-5
NORMAL_TOL = 0.0012
MAX_FRAME = bpy.types.Scene.bl_rna.properties["frame_end"].hard_max


def axes(vector):
    return tuple(vector[i] for i in AXES)


def named(label, uid):
    return safe_name(label).encode("utf-8")[:43].decode("utf-8", errors="ignore") + " · " + uid[:12]


def tag(block, uid, name):
    block["unity_id"] = uid
    block["unity_name"] = name
    return block


def activate(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def transform(spec):
    x, y, z, w = spec["rotation"]
    q = Quaternion((w, -x, -z, -y))
    if abs(q.magnitude - 1) > 0.002:
        raise Hold(f"Source Transform {spec['name']!r} does not have a unit rotation")
    return Matrix.LocRotScale(axes(spec["position"]), q.normalized(), axes(spec["scale"]))


def translated_bind(values):
    converted = UNITY_TO_BLEND @ Matrix(values).inverted() @ UNITY_TO_BLEND
    rotation = converted.to_3x3()
    if (abs(rotation.determinant() - 1) > TOL
            or not close_flat(rotation.transposed() @ rotation, Matrix.Identity(3))):
        raise Hold("Scaled, sheared, or mirrored bind matrices require a verified rig adapter")
    return converted


def source_normals(mesh, values):
    if len(values) != len(mesh.vertices):
        raise Hold("Source vertex normal count differs from vertex count")
    normals = []
    for value in values:
        if len(value) != 3 or not all(math.isfinite(v) for v in value):
            raise Hold("Source vertex normal has invalid components")
        normal = Vector(axes(value)).normalized()
        if not all(math.isfinite(v) for v in normal) or normal.length_squared == 0:
            raise Hold("Source vertex normal has invalid direction")
        normals.append(normal)
    return normals


def normals_match(mesh, normals):
    return (mesh.has_custom_normals and len(mesh.corner_normals) == len(mesh.loops)
            and all(close_flat(corner.vector, normals[loop.vertex_index], tol=NORMAL_TOL)
                    for loop, corner in zip(mesh.loops, mesh.corner_normals, strict=True)))


def set_source_normals(mesh, values):
    normals = source_normals(mesh, values)
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    mesh.normals_split_custom_set_from_vertices([axes(value) for value in values])
    # Blender 5.1.2 supports a native float corner attribute. Keep the
    # conventional encoding unless it demonstrably loses source precision.
    if bpy.app.version >= (5, 1, 2) and not normals_match(mesh, normals):
        legacy = mesh.attributes.get("custom_normal")
        if legacy is None or legacy.domain != "CORNER" or legacy.data_type != "INT16_2D":
            raise Hold("Source vertex normals changed")
        mesh.attributes.remove(legacy)
        attr = mesh.attributes.new(name="custom_normal", type="FLOAT_VECTOR", domain="CORNER")
        attr.data.foreach_set("vector", [v for loop in mesh.loops for v in normals[loop.vertex_index]])
        mesh.update()
        if not normals_match(mesh, normals):
            raise Hold("Source vertex normals changed")


def uv_float(value):
    # Blender UV layers and FLOAT attributes both store IEEE-754 float32.
    return struct.unpack("=f", struct.pack("=f", value))[0]


def uv_dimensions(spec):
    dimensions = {}
    for name, coords in spec["uvs"].items():
        label = f"Source mesh {spec['name']!r} {name}"
        if not coords or len(coords) != len(spec["vertices"]):
            raise Hold(f"{label}: UV count differs from the vertex count")
        dimension = len(coords[0])
        if dimension not in {2, 3, 4} or any(len(row) != dimension for row in coords):
            raise Hold(f"{label}: unsupported or inconsistent UV component counts")
        for row in coords:
            for value in row:
                try:
                    converted = uv_float(value)
                except (OverflowError, struct.error) as exc:
                    raise Hold(f"{label}: UV value is outside Blender's float32 range") from exc
                if not math.isfinite(converted):
                    raise Hold(f"{label}: non-finite UV value")
        dimensions[name] = dimension
    return dimensions


def write_source_uvs(mesh, spec):
    dimensions = uv_dimensions(spec)
    for name, coords in spec["uvs"].items():
        layer = mesh.uv_layers.new(name=name)
        for datum, loop in zip(layer.data, mesh.loops, strict=True):
            datum.uv = coords[loop.vertex_index][:2]
        for column, axis in enumerate("ZW", start=2):
            if dimensions[name] > column:
                attribute = mesh.attributes.new(name=f"{name}_{axis}", type="FLOAT", domain="POINT")
                attribute.data.foreach_set("value", [row[column] for row in coords])
    if dimensions:
        mesh["unity_uv_dimensions"] = encode(dimensions)


def verify_source_uvs(data, spec):
    dimensions = uv_dimensions(spec)
    label = f"Source mesh {spec['name']!r}"
    check(set(data.uv_layers.keys()) == set(dimensions), f"{label}: UV layers changed")
    if dimensions:
        check(data.get("unity_uv_dimensions") == encode(dimensions), f"{label}: UV dimension metadata changed")
    for name, coords in spec["uvs"].items():
        check(all(tuple(uv.uv) == tuple(uv_float(value) for value in coords[loop.vertex_index][:2])
                  for uv, loop in zip(data.uv_layers[name].data, data.loops, strict=True)),
              f"{label}: source {name} XY values changed")
        for column, axis in enumerate("ZW", start=2):
            attribute = data.attributes.get(f"{name}_{axis}")
            if dimensions[name] > column:
                check(attribute is not None and attribute.domain == "POINT" and attribute.data_type == "FLOAT",
                      f"{label}: source {name}_{axis} attribute missing or wrong type")
                check([item.value for item in attribute.data] == [uv_float(row[column]) for row in coords],
                      f"{label}: source {name}_{axis} values changed")
            else:
                check(attribute is None, f"{label}: source {name} gained a {axis} component")
    return any(dimension > 2 for dimension in dimensions.values())


def create_mesh(spec):
    mesh = tag(bpy.data.meshes.new(named(spec["name"], spec["id"])), spec["id"], spec["name"])
    mesh.from_pydata([axes(co) for co in spec["vertices"]], [], [face[::-1] for face in spec["faces"]])
    if mesh.validate():
        raise Hold("Blender rejected source mesh topology")
    mesh.update()
    write_source_uvs(mesh, spec)
    if spec["normals"]:
        set_source_normals(mesh, spec["normals"])
    if spec["colors"]:
        attr = mesh.color_attributes.new(name="UnityColor", type="FLOAT_COLOR", domain="POINT")
        attr.data.foreach_set("color", [v for color in spec["colors"] for v in color])
    if spec["tangents"]:
        attr = mesh.attributes.new(name="UnityTangent", type="FLOAT_VECTOR", domain="POINT")
        attr.data.foreach_set("vector", [v for tangent in spec["tangents"] for v in axes(tangent)])
        attr = mesh.attributes.new(name="UnityTangentSign", type="FLOAT", domain="POINT")
        attr.data.foreach_set("value", [-tangent[3] for tangent in spec["tangents"]])
    return mesh


def load_images(spec, staging):
    images = {}
    by_data = {}
    for uid, settings in spec["images"].items():
        # Filtering & wrap settings live on the texture node. Color space lives on the image.
        alpha_mode = settings.get("alpha_mode", "STRAIGHT")
        key = (settings["sha256"], settings["color_space"], alpha_mode)
        if key not in by_data:
            image = bpy.data.images.load(str(artifact(staging, settings["path"])), check_existing=False)
            image.name = named(settings["name"], uid)
            image.alpha_mode = alpha_mode
            if settings["color_space"] == 0:
                image.colorspace_settings.name = "Non-Color"
            elif settings["color_space"] == 1:
                image.colorspace_settings.name = "sRGB"
            elif settings["color_space"] is not None:
                raise Hold(f"Unsupported Unity texture color space {settings['color_space']}")
            by_data[key] = image
        images[uid] = by_data[key]
    return images


def emission_parameters(spec):
    r, g, b, a = spec["color"]
    strength = spec["strength"]
    if min(r, g, b, strength) < 0 or not math.isfinite(strength):
        raise Hold("Invalid source emission color or strength")
    gain = max(r, g, b, 1)
    return (r / gain, g / gain, b / gain, a), strength * gain


def map_texture(graph, label, binding, textures, metadata, uv_map, y):
    create = graph.nodes.new
    uv = create("ShaderNodeUVMap")
    uv.uv_map = uv_map
    uv.location = (-830, y)
    mapping = create("ShaderNodeMapping")
    mapping.name = "Source UV Transform" if label == "Base" else f"Source {label} UV Transform"
    mapping.location = (-630, y)
    mapping.inputs["Scale"].default_value = (*binding["scale"], 1)
    mapping.inputs["Location"].default_value = (*binding["offset"], 0)
    graph.links.new(uv.outputs[0], mapping.inputs["Vector"])
    tex = create("ShaderNodeTexImage")
    tex.name = f"Source {label} Texture"
    tex.location = (-390, y)
    tex.image = textures[binding["image"]]
    tex["unity_image_id"] = binding["image"]
    settings = metadata[binding["image"]]
    tex.interpolation = "Closest" if settings["filter"] == 0 else "Linear"
    tex.extension = "REPEAT" if settings["wrap"] == 0 else "EXTEND"
    graph.links.new(mapping.outputs[0], tex.inputs["Vector"])
    return tex


def link_tinted_texture(graph, label, socket, binding, tint_value, textures, metadata, uv_map, y):
    tex = map_texture(graph, label, binding, textures, metadata, uv_map, y)
    tint = graph.nodes.new("ShaderNodeMixRGB")
    tint.name = "Source Tint" if label == "Base" else f"Source {label} Tint"
    tint.location = (0, y)
    tint.blend_type = "MULTIPLY"
    tint.inputs[0].default_value = 1
    tint.inputs[2].default_value = tint_value
    graph.links.new(tex.outputs["Color"], tint.inputs[1])
    graph.links.new(tint.outputs[0], socket)
    return tex


def data_node(graph, kind, name, location):
    node = graph.nodes.new(kind)
    node.name = name
    node.location = location
    return node


def map_opacity(material, shader, spec):
    graph = material.node_tree
    material.surface_render_method = "DITHERED"
    below = data_node(graph, "ShaderNodeMath", "Below Source Alpha Cutoff", (-160, -1450))
    below.operation = "LESS_THAN"
    below.inputs[0].default_value = spec["tint_alpha"]
    below.inputs[1].default_value = spec["cutoff"]
    if spec["texture_alpha"]:
        combine = data_node(graph, "ShaderNodeMath", "Source Texture Alpha Times Tint", (-380, -1450))
        combine.operation = "MULTIPLY"
        combine.inputs[1].default_value = spec["tint_alpha"]
        graph.links.new(graph.nodes["Source Base Texture"].outputs["Alpha"], combine.inputs[0])
        graph.links.new(combine.outputs[0], below.inputs[0])
    mask = data_node(graph, "ShaderNodeMath", "Unity Alpha Cutout", (70, -1450))
    mask.operation = "SUBTRACT"
    mask.inputs[0].default_value = 1
    graph.links.new(below.outputs[0], mask.inputs[1])
    graph.links.new(mask.outputs[0], shader.inputs["Alpha"])


def map_surface_inputs(graph, shader, spec, images, metadata, uv_map):
    normal = spec.get("normal")
    if normal:
        binding = normal["texture"]
        source = map_texture(graph, "Normal", binding, images, metadata, uv_map, -780).outputs["Color"]
        if binding["flip_green"]:
            separate = data_node(graph, "ShaderNodeSeparateColor", "Source Normal Channels", (-160, -780))
            invert = data_node(graph, "ShaderNodeMath", "Flip Source Green", (0, -950))
            combine = data_node(graph, "ShaderNodeCombineColor", "Recombine Source Normal", (160, -780))
            invert.operation = "SUBTRACT"
            invert.inputs[0].default_value = 1
            graph.links.new(source, separate.inputs["Color"])
            graph.links.new(separate.outputs["Green"], invert.inputs[1])
            graph.links.new(invert.outputs[0], combine.inputs["Green"])
            for name in ("Red", "Blue"):
                graph.links.new(separate.outputs[name], combine.inputs[name])
            source = combine.outputs["Color"]
        node = data_node(graph, "ShaderNodeNormalMap", "Unity Normal Map", (360, -780))
        node.uv_map = uv_map
        node.inputs["Strength"].default_value = normal["strength"]
        graph.links.new(source, node.inputs["Color"])
        graph.links.new(node.outputs["Normal"], shader.inputs["Normal"])

    metallic = spec.get("metallic_map")
    if metallic:
        texture = map_texture(graph, "Metallic", metallic, images, metadata, uv_map, -1180)
        separate = data_node(graph, "ShaderNodeSeparateColor", "Unity Metallic Channels", (-100, -1180))
        graph.links.new(texture.outputs["Color"], separate.inputs["Color"])
        graph.links.new(separate.outputs["Red"], shader.inputs["Metallic"])
    smoothness = spec.get("smoothness_map")
    if smoothness:
        label = "Base" if smoothness["source"] == "base" else "Metallic"
        alpha = graph.nodes[f"Source {label} Texture"].outputs["Alpha"]
        roughness = data_node(graph, "ShaderNodeMath", "Unity Smoothness to Roughness", (105, -1180))
        roughness.operation = "MULTIPLY_ADD"
        roughness.inputs[1].default_value = -smoothness["scale"]
        roughness.inputs[2].default_value = 1
        graph.links.new(alpha, roughness.inputs[0])
        graph.links.new(roughness.outputs[0], shader.inputs["Roughness"])


def assign_material(spec, images, source_images):
    uid = spec["id"]
    material = tag(bpy.data.materials.new(named(spec["name"], uid)), uid, spec["name"])
    material["unity_shader"] = spec["shader"]
    material["unity_shader_id"] = spec["shader_id"]
    material["unity_parameters"] = encode(spec["original"])
    if spec.get("approximation"):
        material["material_approximation"] = encode(spec["approximation"])
    material.diffuse_color = spec["tint"]
    material.use_nodes = True
    graph = material.node_tree
    graph.nodes.clear()
    output = graph.nodes.new("ShaderNodeOutputMaterial")
    output.location = (650, 0)
    shader = graph.nodes.new("ShaderNodeEmission" if spec["unlit"] else "ShaderNodeBsdfPrincipled")
    shader.name = "GameToBlend Shader"
    shader.location = (360, 0)
    graph.links.new(shader.outputs[0], output.inputs["Surface"])
    color = shader.inputs["Color" if spec["unlit"] else "Base Color"]
    color.default_value = spec["tint"]
    if not spec["unlit"]:
        if not all(0 <= spec[key] <= 1 for key in ("metallic", "roughness")):
            raise Hold(f"Out of range material settings for {spec['name']}")
        shader.inputs["Metallic"].default_value = spec["metallic"]
        shader.inputs["Roughness"].default_value = spec["roughness"]
    uv_map = spec.get("uv_map", "UV0")
    base = spec["base"]
    if base:
        tex = link_tinted_texture(graph, "Base", color, base, spec["tint"], images, source_images, uv_map, 0)
    emission = spec.get("emission")
    if emission:
        emission_color, strength = emission_parameters(emission)
        socket = shader.inputs["Emission Color"]
        socket.default_value = emission_color
        shader.inputs["Emission Strength"].default_value = strength
        if emission["texture"]:
            link_tinted_texture(graph, "Emission", socket, emission["texture"], emission_color,
                                images, source_images, uv_map, -410)
    map_surface_inputs(graph, shader, spec, images, source_images, uv_map)
    if spec.get("opacity"):
        map_opacity(material, shader, spec["opacity"])
    for i, (slot, binding) in enumerate(sorted(spec.get("retained_textures", {}).items())):
        extra = map_texture(graph, f"Unmapped {slot}", binding, images, source_images, uv_map, -1800-i*300)
        extra.label = f"{slot} | retained source, not shader-mapped"
    if base:
        graph.nodes.active = tex
    return material


def create_skin(collection, renderer, mesh_obj, nodes):
    uid, spec = renderer["id"], renderer["skin"]
    data = bpy.data.armatures.new("Unity Bind Pose")
    rig = tag(bpy.data.objects.new(f"Armature · {uid[:12]}", data), uid, mesh_obj["unity_name"])
    rig["unity_role"] = "skin"
    collection.objects.link(rig)
    rig.parent = mesh_obj.parent
    rig.show_in_front = True
    activate(rig)
    names = [named(nodes[bone]["unity_name"], bone) for bone in spec["bones"]]
    matrices = [translated_bind(bind) for bind in spec["bind"]]
    bpy.ops.object.mode_set(mode="EDIT")
    bones = []
    uid_to_index = {bone: index for index, bone in enumerate(spec["bones"])}
    try:
        for name, matrix in zip(names, matrices, strict=True):
            bone = data.edit_bones.new(name)
            bone.length = 0.12
            bone.matrix = matrix
            bones.append(bone)
        for index, uid in enumerate(spec["bones"]):
            parent = nodes[uid].parent
            while parent:
                idx = uid_to_index.get(parent["unity_id"])
                if idx is not None:
                    bones[index].parent = bones[idx]
                    break
                parent = parent.parent
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")
    for name, bone_id in zip(names, spec["bones"], strict=True):
        bone = rig.pose.bones[name]
        bone.bone["unity_transform"] = bone_id
        constraint = bone.constraints.new("COPY_TRANSFORMS")
        constraint.name = "Unity Transform"
        constraint.target = nodes[bone_id]
        constraint.target_space = constraint.owner_space = "WORLD"
    groups = [mesh_obj.vertex_groups.new(name=name) for name in names]
    for vertex, weights in enumerate(spec["weights"]):
        for index, weight in weights:
            groups[index].add((vertex,), weight, "REPLACE")
    modifier = mesh_obj.modifiers.new("Unity Skin", "ARMATURE")
    modifier.object = rig
    modifier.use_deform_preserve_volume = False


def shape_property(channel_hash):
    return f'unity_weight_{channel_hash:08x}'


def shape_label_sets(channels):
    reserved = {channel["name"] for channel in channels}

    def available(base):
        result = base
        while result in reserved:
            result += "_"
        reserved.add(result)
        return result

    basis = available("Basis")
    labels = []
    for channel in channels:
        frames = [available(f"Unity frame {channel['hash']:08x} {i + 1}") for i in range(len(channel["frames"]) - 1)]
        labels.append([*frames, channel["name"]])
    return basis, labels


def shape_driver_expression(frames, index):
    current = frames[index]["weight"]
    previous = frames[index - 1]["weight"] if index else 0.
    if len(frames) == 1:
        return f"w / {current!r}"
    increasing = f"(w - {previous!r}) / {(current - previous)!r}"
    if index == len(frames) - 1:
        return f"max(0, {increasing})"
    following = frames[index + 1]["weight"]
    decreasing = f"({following!r} - w) / {(following - current)!r}"
    return f"max(0, min({increasing}, {decreasing}))"


def shape_attribute(channel, frame_index, vector):
    return f"UnityMorph{vector}_{channel['hash']:08x}_{frame_index}"


def create_shapes(obj, renderer, mesh):
    channels = mesh.get("blend_shapes", [])
    if not channels:
        return
    basis, labels = shape_label_sets(channels)
    obj.shape_key_add(name=basis)
    data = obj.data.shape_keys
    for channel, weight, names in zip(channels, renderer["blend_weights"], labels, strict=True):
        control = shape_property(channel["hash"])
        data[control] = float(weight)
        for index, (frame, name) in enumerate(zip(channel["frames"], names, strict=True)):
            key = obj.shape_key_add(name=name, from_mix=False)
            if key.name != name:
                raise Hold(f"Blender cannot preserve blend shape name {name!r}")
            key.slider_min = -10
            key.slider_max = 10
            for vertex, delta, _, _ in frame["deltas"]:
                key.data[vertex].co += Vector(axes(delta))
            curve = key.driver_add("value")
            driver = curve.driver
            variable = driver.variables.new()
            variable.name = "w"
            source = variable.targets[0]
            source.id_type = "KEY"
            source.id = data
            source.data_path = f'["{control}"]'
            driver.expression = shape_driver_expression(channel["frames"], index)
            if not driver.is_simple_expression:
                raise Hold(f"Blend shape {name!r} cannot evaluate with autoexec disabled")
            for vector, field, component in (("Normal", "normal", 2), ("Tangent", "tangent", 3)):
                if frame[field]:
                    attribute = obj.data.attributes.new(shape_attribute(channel, index, vector), "FLOAT_VECTOR", "POINT")
                    for delta in frame["deltas"]:
                        attribute.data[delta[0]].vector = axes(delta[component])


def shape_coordinates(obj, depsgraph):
    shapes = obj.data.shape_keys.evaluated_get(depsgraph)
    basis = shapes.reference_key
    coordinates = [point.co.copy() for point in basis.data]
    for key in shapes.key_blocks:
        if key == basis or not key.value:
            continue
        for index, point in enumerate(key.data):
            coordinates[index] += (point.co - basis.data[index].co) * key.value
    return coordinates


def animation_points(curve, keys, *, frame_start=1., loop=False):
    if loop and len(keys) > 1:
        curve.modifiers.new("CYCLES")
    curve.keyframe_points.add(len(keys))
    offset = 0.
    for i, (point, (time, value, slope_in, slope_out, interpolation, jump)) in enumerate(
        zip(curve.keyframe_points, keys, strict=True)
    ):
        previous = keys[i - 1][0] if i else time - 1 / FPS
        following = keys[i + 1][0] if i + 1 < len(keys) else time + 1 / FPS
        left, right = (time - previous) / 3, (following - time) / 3
        frame = time * FPS + frame_start
        if jump:
            # Keep an editable continuous FCurve. Apply the serialized change of value at the key.
            offset += jump
            modifier = curve.modifiers.new("GENERATOR")
            modifier.use_additive = True
            modifier.coefficients = (jump, 0.)
            modifier.use_restricted_range = True
            modifier.frame_start = frame
            modifier.frame_end = modifier.bl_rna.properties["frame_end"].hard_max
        value -= offset
        point.co = (frame, value)
        point.interpolation = interpolation
        if interpolation == "BEZIER" or (i and keys[i - 1][4] == "BEZIER"):
            point.handle_left_type = point.handle_right_type = "FREE"
            point.handle_left = (frame - left * FPS, value - left * slope_in)
            point.handle_right = (frame + right * FPS, value + right * slope_out)
    curve.update()


def create_action_channels(action, owner):
    if not hasattr(action, "slots"):
        return None, action.fcurves
    target = action.slots.new(id_type=owner.id_type, name=owner.name)
    layer = action.layers[0] if action.layers else action.layers.new(name="Unity Source")
    strip = layer.strips[0] if layer.strips else layer.strips.new(type="KEYFRAME")
    return target, strip.channelbag(target, ensure=True).fcurves


def action_channels(action):
    if not hasattr(action, "slots"):
        yield None, action.fcurves
        return
    for layer in action.layers:
        for strip in layer.strips:
            for channel in strip.channelbags:
                yield channel.slot_handle, channel.fcurves


def action_targets(clip, nodes, renders):
    targets = {}
    for binding in clip["curves"]:
        if "renderer" in binding:
            owner = renders[binding["renderer"]].data.shape_keys
        else:
            owner = nodes[binding["node"]]
        targets.setdefault(owner, []).append(binding)
    return targets


def action_scalar_curves(binding):
    path = binding["path"]
    if path == "activation":
        yield '["unity_active_self"]', 0, binding["channels"][0]
        return
    if "shape" in binding:
        yield f'["{shape_property(binding["shape"])}"]', 0, binding["channels"][0]
        return
    if "keys" in binding:
        for axis, component in enumerate(AXES):
            yield path, axis, [[t, v[component], slope_in[component], slope_out[component], "BEZIER", 0.]
                               for t, v, slope_in, slope_out in binding["keys"]]
        return

    channels = binding["channels"]
    if path == "rotation_quaternion":
        mapping = (3, 0, 2, 1)
        multipliers = (1, -1, -1, -1)
    elif path == "rotation_euler":
        mapping = AXES
        multipliers = (-math.pi / 180,) * 3
    else:
        mapping = AXES
        multipliers = (1, 1, 1)
    for axis, (component, multiplier) in enumerate(zip(mapping, multipliers, strict=True)):
        yield path, axis, [[t, v * multiplier, slope_in * multiplier, slope_out * multiplier, mode, jump * multiplier]
                           for t, v, slope_in, slope_out, mode, jump in channels[component]]


def action_duration(clip):
    if "duration" in clip:
        return clip["duration"]
    return max(curve["keys"][-1][0] for curve in clip["curves"])


def new_action(clip, name, target=None):
    action = tag(bpy.data.actions.new(named(name, clip["id"])), clip["id"], clip["name"])
    action["unity_animation_owner"] = clip["owner"]
    if target is not None:
        action["unity_target"] = target.get("unity_id", target.name)
    action["unity_wrap_mode"] = clip["wrap"]
    action["unity_duration_seconds"] = action_duration(clip)
    action.use_fake_user = True
    return action


def stable_rotation_modes(clips):
    """Select owners whose rotation tracks all use one Euler order."""
    modes = {}
    for _, targets in clips:
        for owner, bindings in targets.items():
            for binding in bindings:
                if binding["path"] == "rotation_euler":
                    modes.setdefault(owner, set()).add(binding["rotation_order"])
                elif binding["path"] == "rotation_quaternion":
                    modes.setdefault(owner, set()).add("QUATERNION")
    return {owner: next(iter(choices)) for owner, choices in modes.items()
            if len(choices) == 1 and "QUATERNION" not in choices}


def rest_actions(clips, stable_modes):
    owners = {}
    for clip, targets in clips:
        for owner, bindings in targets.items():
            controls = owners.setdefault(owner, {})
            for binding in bindings:
                for path, axis, _ in action_scalar_curves(binding):
                    if (path, axis) in controls:
                        continue
                    if path.startswith('["'):
                        value = owner.path_resolve(path)
                    elif path == "rotation_euler" and owner not in stable_modes:
                        value = owner.rotation_quaternion.to_euler("YXZ")[axis]
                    else:
                        value = getattr(owner, path)[axis]
                    controls[path, axis] = value
                if binding["path"].startswith("rotation") and owner not in stable_modes:
                    controls["rotation_mode", 0] = bpy.types.Object.bl_rna.properties[
                        "rotation_mode"].enum_items[owner.rotation_mode].value

    if not owners:
        return
    merged = (bpy.data.actions.new("Unity Rest Pose")
              if bpy.types.Action.bl_rna.properties.get("slots") is not None else None)
    for owner, controls in owners.items():
        action = merged if merged is not None else bpy.data.actions.new("Unity Rest Pose")
        action["unity_role"] = "rest_action"
        slot, channels = create_action_channels(action, owner)
        for (path, axis), value in controls.items():
            curve = channels.new(path, index=axis)
            animation_points(curve, [[0., value, 0., 0., "CONSTANT", 0.], [1 / FPS, value, 0., 0., "CONSTANT", 0.]])
            curve.update_autoflags(owner)
        track = owner.animation_data_create().nla_tracks.new()
        track.name = "Unity Rest Pose"
        strip = track.strips.new(action.name, 1, action)
        if slot is not None:
            strip.action_slot = slot
        strip.extrapolation = "HOLD"
        track.lock = True


def actions_for_nodes(spec, nodes, renders):
    clips = [(clip, action_targets(clip, nodes, renders)) for clip in spec["actions"]]
    stable_modes = stable_rotation_modes(clips)
    for owner, mode in stable_modes.items():
        # Switching the rotation-mode enum on the same NLA frame can
        # overwrite Blender's already evaluated Euler values with rest.
        # Convert the equivalent rest orientation once for uniform owners.
        rest = owner.rotation_quaternion.to_euler(mode)
        owner.rotation_mode = mode
        owner.rotation_euler = rest
    rest_actions(clips, stable_modes)
    for clip, targets in clips:
        duration = action_duration(clip)
        looping = clip["wrap"] == 2 and duration > 0
        action_start = 0. if looping else 1.
        shared = new_action(clip, clip["name"]) if clip.get("encoding") == "packed" and bpy.types.Action.bl_rna.properties.get("slots") is not None else None
        for owner, bindings in targets.items():
            name = clip["name"] if len(targets) == 1 else f"{clip['name']} / {owner.name}"
            action = shared if shared is not None else new_action(clip, name, owner)
            action_slot, channels = create_action_channels(action, owner)
            rotation = [binding for binding in bindings if binding["path"] in {"rotation_euler", "rotation_quaternion"}]
            if len(rotation) > 1:
                raise Hold(f"Clip {clip['name']!r} binds two rotation representations to {owner.name}")
            if rotation and owner not in stable_modes:
                binding = rotation[0]
                mode = binding["rotation_order"] if binding["path"] == "rotation_euler" else "QUATERNION"
                value = bpy.types.Object.bl_rna.properties["rotation_mode"].enum_items[mode].value
                curve = channels.new("rotation_mode")
                animation_points(curve, [[0., value, 0., 0., "CONSTANT", 0.]], frame_start=action_start)
                curve.update_autoflags(owner)
            for binding in bindings:
                for path, axis, keys in action_scalar_curves(binding):
                    curve = channels.new(path, index=axis)
                    animation_points(curve, keys, frame_start=action_start, loop=looping)
            animation = owner.animation_data_create()
            track = animation.nla_tracks.new()
            track.name = named(clip["name"], clip["id"])
            strip = track.strips.new(action.name, 1, action)
            # Blender builds no time dependency for an owner with only muted tracks.
            strip.mute = True
            if action_slot is not None:
                strip.action_slot = action_slot
            strip.use_sync_length = False
            strip.action_frame_start = action_start
            strip.action_frame_end = action_start + max(0.001, duration * FPS)
            strip.frame_start = 1.
            preview_end = 1. + strip.action_frame_end - strip.action_frame_start
            strip.frame_end = preview_end
            strip.extrapolation = "HOLD_FORWARD" if clip["wrap"] == 8 else "NOTHING"
            if looping:
                # Blender's cyclic strip time wraps into a range starting at zero.
                # Keep the scene start at frame 1 and advance the Action from frame 0.
                strip.frame_end = MAX_FRAME
                strip.use_animated_time = True
                strip.use_animated_time_cyclic = True
                for frame, time in ((1., 0.), (preview_end, strip.action_frame_end)):
                    strip.strip_time = time
                    strip.keyframe_insert(data_path="strip_time", frame=frame)
                time_curve = strip.fcurves.find("strip_time")
                for key in time_curve.keyframe_points:
                    key.interpolation = "LINEAR"
                time_curve.extrapolation = "LINEAR"
                preview_end += strip.action_frame_end
            bpy.context.scene.frame_end = max(bpy.context.scene.frame_end, math.ceil(preview_end))


def preview_objects(meshes):
    candidates = [obj for obj in meshes if obj.get("unity_lod_preview_visible", True)]
    return [obj for obj in candidates if not obj.hide_render] or candidates


def preview_bounds(meshes):
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    coords = [
        evaluated.matrix_world @ Vector(co)
        for obj in meshes for evaluated in [obj.evaluated_get(depsgraph)] for co in evaluated.bound_box
    ]
    minimum = Vector(tuple(min(co[i] for co in coords) for i in range(3)))
    maximum = Vector(tuple(max(co[i] for co in coords) for i in range(3)))
    return (minimum + maximum) / 2, max((maximum - minimum).length, 0.05)


def thumbnail(collection, meshes, filename):
    scene = bpy.context.scene
    render_fields = ("engine", "filepath", "resolution_percentage", "resolution_x", "resolution_y")
    previous_render = {field: getattr(scene.render, field) for field in render_fields}
    previous_camera = scene.camera
    shading = scene.display.shading
    previous_shading = {field: getattr(shading, field) for field in ("color_type", "light", "show_shadows", "show_cavity")}
    meshes = preview_objects(meshes)
    center, radius = preview_bounds(meshes)
    state = [obj.hide_render for obj in meshes]
    for obj in meshes:
        obj.hide_render = False
    direction = Vector((4, -6, 3)).normalized()
    camera_data = bpy.data.cameras.new("Temporary Asset Preview")
    camera = bpy.data.objects.new(camera_data.name, camera_data)
    scene.collection.objects.link(camera)
    camera.location = center + direction * (radius * 2)
    camera.rotation_euler = (-direction).to_track_quat("-Z", "Y").to_euler()
    camera_data.type = "ORTHO"
    camera_data.ortho_scale = radius * 1.10
    camera_data.clip_start = max(0.00001, radius / 1000)
    camera_data.clip_end = max(10, radius * 5)
    scene.camera = camera
    scene.render.engine = "BLENDER_WORKBENCH"
    shading.color_type = "TEXTURE"
    shading.light = "STUDIO"
    shading.show_shadows = False
    shading.show_cavity = True
    scene.render.filepath = str(filename)
    scene.render.resolution_percentage = 100
    scene.render.resolution_x = scene.render.resolution_y = 192
    try:
        bpy.ops.render.render(write_still=True)
        with bpy.context.temp_override(id=collection):
            bpy.ops.ed.lib_id_load_custom_preview(filepath=str(filename))
        if min(collection.preview.image_size) < 1:
            raise Hold("Blender could not attach the asset thumbnail")
    finally:
        scene.camera = previous_camera
        for field, value in previous_render.items():
            setattr(scene.render, field, value)
        for field, value in previous_shading.items():
            setattr(shading, field, value)
        bpy.data.objects.remove(camera, do_unlink=True)
        bpy.data.cameras.remove(camera_data)
        for obj, hidden in zip(meshes, state, strict=True):
            obj.hide_render = hidden
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.region_3d.view_location = center
                space.region_3d.view_distance = max(radius * 1.4, 0.2)
                space.region_3d.view_rotation = (-direction).to_track_quat("-Z", "Y")
                space.shading.color_type = "TEXTURE"


def fbx_animation_owners(lib):
    owners = set(lib.objects)
    for obj in lib.objects:
        if obj.data is not None:
            owners.add(obj.data)
            keys = getattr(obj.data, "shape_keys", None)
            if keys is not None:
                owners.add(keys)
    return sorted(owners, key=lambda owner: (owner.id_type, owner.name))


def fbx_action_bindings(lib):
    bindings = []
    for owner in fbx_animation_owners(lib):
        anim = owner.animation_data
        if not anim:
            continue
        def assigned(action, slot):
            return (action.name, slot.handle if slot else None) if action else None
        active = assigned(anim.action, getattr(anim, "action_slot", None))
        tracks = [
            (track.name, track.mute, [
                (strip.name, strip.mute, assigned(strip.action, getattr(strip, "action_slot", None)),
                 strip.frame_start, strip.frame_end, strip.action_frame_start, strip.action_frame_end)
                for strip in track.strips
            ])
            for track in anim.nla_tracks
        ]
        if active is not None or tracks:
            bindings.append((owner.id_type, owner.name, active, tracks))
    return bindings


def import_fbx_with_owners(model, anim_offset):
    """Use the stock importer's exact owner table, never Action-name heuristics."""
    owners = {}
    try:
        from io_scene_fbx import import_fbx
    except ImportError:
        import_fbx = None
    original = getattr(import_fbx, "blen_read_animations", None)
    scripts = bpy.utils.system_resource("SCRIPTS")
    bundled = Path(scripts, "addons_core", "io_scene_fbx", "import_fbx.py") if scripts else None
    code = getattr(original, "__code__", None)
    if code is not None and (bundled is None or Path(code.co_filename).resolve() != bundled.resolve()):
        code = None
    # The bundled Python importer leaves the mapping in its local scope:
    # {(FBX stack UUID, FBX layer UUID, Blender ID): Action}. New importers
    # can still use already linked Actions; unlinked ones fail closed.
    def observe(*args, **kwargs):
        previous = sys.getprofile()
        def profile(frame, event, arg):
            if previous is not None:
                previous(frame, event, arg)
            if event == "return" and frame.f_code is code:
                mapping = frame.f_locals.get("actions")
                if isinstance(mapping, dict) and all(
                    isinstance(key, tuple) and len(key) == 3
                    and isinstance(key[2], bpy.types.ID) and isinstance(action, bpy.types.Action)
                    for key, action in mapping.items()
                ):
                    for (_, _, owner), action in mapping.items():
                        owners.setdefault(action, set()).add(owner)
        sys.setprofile(profile)
        try:
            return original(*args, **kwargs)
        finally:
            sys.setprofile(previous)
    if code is not None:
        import_fbx.blen_read_animations = observe
    try:
        bpy.ops.import_scene.fbx(filepath=str(model), use_image_search=False, use_custom_props=False,
                                anim_offset=anim_offset)
    finally:
        if code is not None:
            import_fbx.blen_read_animations = original
    return owners


def retain_fbx_takes(lib, actions, importer_owners):
    """Make orphan takes reachable from the exact Object/data/Key owner."""
    reachable = fbx_animation_owners(lib)
    attached = {action for owner in reachable if owner.animation_data
                for action in (owner.animation_data.action, *(
                    strip.action for track in owner.animation_data.nla_tracks for strip in track.strips))
                if action is not None}
    for action in sorted(actions - attached, key=lambda action: action.name):
        owners = importer_owners.get(action, set())
        check(len(owners) == 1, f"Cannot prove the imported owner for FBX Action {action.name!r}")
        owner, = owners
        check(owner in reachable, f"FBX Action {action.name!r} targets {owner.name!r}, which is not packaged")
        slots = getattr(action, "slots", None)
        if slots is not None:
            check(len(slots) == 1 and slots[0].target_id_type == owner.id_type,
                  f"Cannot prove the imported slot for FBX Action {action.name!r}")
        check(any(len(curves) for _, curves in action_channels(action)),
              f"FBX Action {action.name!r} has no imported curves")
        first, last = action.frame_range
        check(math.isfinite(first) and math.isfinite(last),
              f"FBX Action {action.name!r} has non-finite frame bounds")
        check(last > first, f"FBX Action {action.name!r} has non-positive duration")
        tracks = owner.animation_data_create().nla_tracks
        track = tracks.new()
        try:
            track.name = "FBX Take: " + action.name
            track.mute = True
            strip = track.strips.new(action.name, 0, action)
            if slots is not None:
                strip.action_slot = slots[0]
            # The constructor accepts an integer start. Set both endpoints
            # without UI setters rounding, clamping or changing playback scale.
            strip.frame_start_raw = first
            strip.frame_end_raw = last
            check((strip.frame_start, strip.frame_end, strip.action_frame_start, strip.action_frame_end)
                  == (first, last, first, last) and strip.scale == 1. and strip.repeat == 1.,
                  f"Cannot preserve the exact FBX Action frame range for {action.name!r}")
        except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError, Hold):
            tracks.remove(track)
            raise Hold(f"Cannot preserve the exact FBX Action frame range for {action.name!r}")


def fbx_signature(lib):
    """Check that publishing the material assignments preserves Blender's FBX import."""
    objects = []
    for obj in sorted(lib.objects, key=lambda item: item.name):
        animation = obj.animation_data
        item = {"name": obj.name, "parent": obj.parent.name if obj.parent else None, "type": obj.type,
                "location": list(obj.location), "rotation_mode": obj.rotation_mode,
                "rotation": list(obj.rotation_quaternion if obj.rotation_mode == "QUATERNION" else obj.rotation_euler),
                "scale": list(obj.scale), "parent_inverse": [list(row) for row in obj.matrix_parent_inverse],
                "action": animation.action.name if animation and animation.action else None}
        if obj.type == "MESH":
            mesh = obj.data
            item.update(vertices=[list(v.co) for v in mesh.vertices],
                        polygons=[(list(p.vertices), p.material_index) for p in mesh.polygons],
                        uvs={layer.name: [list(uv.vector) for uv in layer.uv] for layer in mesh.uv_layers},
                        uv_active=mesh.uv_layers.active.name if mesh.uv_layers.active else None,
                        uv_render=[layer.name for layer in mesh.uv_layers if layer.active_render],
                        groups=[group.name for group in obj.vertex_groups],
                        weights=[[(g.group, g.weight) for g in v.groups] for v in mesh.vertices],
                        armatures=[mod.object.name for mod in obj.modifiers if mod.type == "ARMATURE" and mod.object])
            if mesh.shape_keys:
                item["shapes"] = {key.name: [list(v.co) for v in key.data] for key in mesh.shape_keys.key_blocks}
                anim = mesh.shape_keys.animation_data
                item["shape_action"] = anim.action.name if anim and anim.action else None
        elif obj.type == "ARMATURE":
            item["bones"] = [(bone.name, bone.parent.name if bone.parent else None,
                              [list(row) for row in bone.matrix_local]) for bone in obj.data.bones]
        objects.append(item)
    actions = []
    for action in bpy.data.actions:
        channels = []
        for handle, curves in action_channels(action):
            keys = [
                (curve.data_path, curve.array_index, [(list(key.co), key.interpolation,
                  list(key.handle_left), list(key.handle_right)) for key in curve.keyframe_points])
                for curve in curves
            ]
            channels.append((handle, keys))
        actions.append((action.name, channels))
    return data_hash({"objects": objects, "actions": actions, "bindings": fbx_action_bindings(lib)})


def material_list_options(label, library):
    exact = library.get(label, [])
    name, _, hint = label.rpartition(" (")
    if not name or not hint.endswith(")"):
        return exact
    hint = hint[:-1]
    annotated = [item for item in library.get(name, [])
                 if hint == "Uses custom shader" or any(image["name"] == hint for image in item.get("images", {}).values())]
    return [*exact, *annotated]


def import_package_fbx(spec, stage, lib):
    model = artifact(stage, spec["fbx"])
    check(file_hash(model) == spec["asset"]["source"]["sha256"], "Staged FBX differs from source")
    # Blender's default shifts all imported FBX key times by one frame. Use
    # the FBX timestamp origin instead of forcing any take to start on frame 1.
    anim_offset = 0.0
    existing_actions = set(bpy.data.actions)
    importer_owners = import_fbx_with_owners(model, anim_offset)
    for obj in list(bpy.context.scene.objects):
        if lib not in obj.users_collection:
            lib.objects.link(obj)
        for collection in list(obj.users_collection):
            if collection != lib:
                collection.objects.unlink(obj)
    meshes = [obj for obj in lib.objects if obj.type == "MESH" and obj.data.polygons]
    check(meshes, "FBX contains no polygon mesh")
    retain_fbx_takes(lib, set(bpy.data.actions) - existing_actions, importer_owners)
    spec["fbx_action_bindings"] = fbx_action_bindings(lib)
    lib["fbx_action_bindings"] = encode(spec["fbx_action_bindings"])
    spec["fbx_signature"] = fbx_signature(lib)
    armatures = [obj for obj in lib.objects if obj.type == "ARMATURE"]
    scene = bpy.context.scene
    action_ranges = {action.name: list(action.frame_range) for action in bpy.data.actions}
    if action_ranges:
        earliest = min(span[0] for span in action_ranges.values())
        latest = max(span[1] for span in action_ranges.values())
        # Keep keys outside the scene's supported range intact; expand playback
        # to cover the imported keys wherever Blender allows it.
        minimum = scene.bl_rna.properties["frame_start"].hard_min
        scene.frame_start = min(scene.frame_start, max(minimum, math.floor(earliest)))
        scene.frame_end = max(scene.frame_end, min(MAX_FRAME, math.ceil(latest)))
    timing = {
        "anim_offset": anim_offset, "fps": scene.render.fps, "fps_base": scene.render.fps_base,
        "action_ranges": action_ranges, "playback_range": [scene.frame_start, scene.frame_end],
    }
    spec["fbx_timing"] = timing
    lib["fbx_timing"] = encode(timing)
    spec["fbx_import"] = {
        "meshes": len(meshes), "armatures": len(armatures),
        "bones": sum(len(obj.data.bones) for obj in armatures), "actions": len(bpy.data.actions),
    }
    library = read(artifact(stage, spec["materials"]))
    declared = spec["asset"].get("material_list", {}).get("slots", {})
    for name in declared:
        matches = [obj for obj in meshes if name in (obj.name, obj.data.name)]
        check(len(matches) == 1, f"MaterialList mesh {name!r} matches {len(matches)} FBX polygon meshes")
    spec.update(materials={}, images={}, dependencies={}, edges=[], material_bindings={})
    for obj in meshes:
        explicit = [declared[name] for name in dict.fromkeys((obj.name, obj.data.name)) if name in declared]
        check(len(explicit) < 2 or explicit[0] == explicit[1], f"Conflicting MaterialList mesh matches for {obj.name!r}")
        names = explicit[0] if explicit else [slot.material.name if slot.material else "" for slot in obj.material_slots]
        check(names and len(names) == len(obj.material_slots),
              f"Material slot count differs from FBX on {obj.name!r}")
        check(all(0 <= poly.material_index < len(names) for poly in obj.data.polygons),
              f"FBX has an invalid face material index on {obj.name!r}")
        ids = []
        for index, name in enumerate(names):
            options = material_list_options(name, library) if explicit else library.get(name, [])
            check(len(options) == 1, f"Missing or ambiguous package material {name!r} on {obj.name!r} slot {index}")
            material = options[0]
            check("error" not in material, f"Cannot map package material {name!r}: {material.get('error', '')}")
            source = material["spec"]
            uid = source["id"]
            check(obj.data.uv_layers or not material["images"],
                  f"FBX mesh {obj.name!r} lacks UVs for material {name!r}")
            if uid not in spec["materials"]:
                spec["materials"][uid] = source | {"uv_map": ""}
                spec["images"].update(material["images"])
                spec["dependencies"].update(material["dependencies"])
                spec["dependencies"][uid] = material["source"]
                spec["edges"].extend(material["edges"])
            ids.append(uid)
        spec["material_bindings"][obj.name] = {
            "method": "MaterialList exact mesh" if explicit else "FBX material exact name",
            "slots": ids,
        }

    # Use per-object slots so instances of one FBX mesh may use different materials.
    images = load_images(spec, stage)
    materials = {uid: assign_material(item, images, spec["images"]) for uid, item in spec["materials"].items()}
    for obj in meshes:
        for slot, uid in zip(obj.material_slots, spec["material_bindings"][obj.name]["slots"], strict=True):
            slot.link = "OBJECT"
            slot.material = materials[uid]
    for material in list(bpy.data.materials):
        if not material.get("unity_id"):
            bpy.data.materials.remove(material)
    for image in list(bpy.data.images):
        if image not in images.values() and not image.users:
            bpy.data.images.remove(image)
    lib["fbx_material_slots"] = encode(spec["material_bindings"])
    return meshes, images


def activation_switch():
    group = bpy.data.node_groups.new("Unity Visual Activation", "GeometryNodeTree")
    group.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    group.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    active = group.interface.new_socket(name="Active", in_out="INPUT", socket_type="NodeSocketBool")
    inputs = group.nodes.new("NodeGroupInput")
    outputs = group.nodes.new("NodeGroupOutput")
    switch = group.nodes.new("GeometryNodeSwitch")
    switch.input_type = "GEOMETRY"
    group.links.new(inputs.outputs["Geometry"], switch.inputs["True"])
    group.links.new(inputs.outputs["Active"], switch.inputs["Switch"])
    group.links.new(switch.outputs["Output"], outputs.inputs["Geometry"])
    return group, active.identifier


def visual_activation_drivers(spec, nodes, render_objects):
    animated = {b["node"] for clip in spec["actions"] for b in clip["curves"]
                if b["path"] == "activation"}
    if not animated:
        return
    for uid in animated:
        nodes[uid]["unity_active_self"] = float(nodes[uid]["unity_active_self"])
    group, socket = activation_switch()
    for obj, renderer in render_objects:
        if not renderer.get("lod_visible", True):
            continue
        chain = []
        parent = obj.parent
        while parent:
            chain.append(parent)
            parent = parent.parent
        dynamic = [n for n in chain if n["unity_id"] in animated]
        if not dynamic:
            continue
        mod = obj.modifiers.new("Unity Visual Activation", "NODES")
        mod.node_group = group
        # Blender 5.3 stores Geometry Nodes inputs as typed RNA socket values.
        # Earlier releases expose the same inputs as modifier ID properties.
        if hasattr(mod, "properties"):
            getattr(mod.properties.inputs, socket).value = bool(renderer["enabled"])
            socket_path = f"{mod.path_from_id()}.properties.inputs.{socket}.value"
        else:
            mod[socket] = bool(renderer["enabled"])
            socket_path = f'{mod.path_from_id()}["{socket}"]'
        obj["unity_activation_switch"] = True
        if not renderer["component_enabled"] or any(
                not n["unity_active_self"] for n in chain if n["unity_id"] not in animated):
            continue
        for prop in ("hide_render", socket_path):
            curve = obj.driver_add(prop)
            driver = curve.driver
            driver.type = "SCRIPTED"
            names = []
            for i, node in enumerate(dynamic):
                variable = driver.variables.new()
                variable.name = f"a{i}"
                variable.type = "SINGLE_PROP"
                variable.targets[0].id = node
                variable.targets[0].data_path = '["unity_active_self"]'
                names.append(variable.name)
            expression = "min(1," + ",".join(names) + ")"
            driver.expression = ("1-" if prop == "hide_render" else "") + expression


def build_native_meshes(spec, lib, materials):
    nodes = {}
    render_objects = []
    for node in spec["nodes"]:
        uid, name = node["id"], node["name"]
        empty = tag(bpy.data.objects.new(named(name, uid), None), uid, name)
        empty["unity_game_object"] = node["game_object"]
        empty["unity_active_self"] = node["active_self"]
        empty["unity_active_hierarchy"] = node["active"]
        empty.empty_display_size = 0.075
        empty.empty_display_type = "PLAIN_AXES"
        lib.objects.link(empty)
        if node["parent"]:
            empty.parent = nodes[node["parent"]]
        empty.rotation_mode = "QUATERNION"
        # Assign components directly, preserving negative scale axis signs.
        empty.location = axes(node["position"])
        x, y, z, w = node["rotation"]
        empty.rotation_quaternion = Quaternion((w, -x, -z, -y)).normalized()
        transform(node)
        empty.scale = axes(node["scale"])
        nodes[uid] = empty
        for renderer in node["renderers"]:
            mesh = create_mesh(spec["meshes"][renderer["mesh"]])
            obj = tag(bpy.data.objects.new(mesh.name, mesh), renderer["id"], mesh["unity_name"])
            obj["unity_role"] = "renderer"
            obj["unity_renderer_enabled"] = renderer["component_enabled"]
            if "lod_visible" in renderer:
                obj["unity_lod_preview_visible"] = renderer["lod_visible"]
            if renderer.get("morph_only"):
                obj["unity_morph_only"] = True
            create_shapes(obj, renderer, spec["meshes"][renderer["mesh"]])
            obj.parent = empty
            lib.objects.link(obj)
            obj.hide_render = not renderer["enabled"]
            for uid in renderer["materials"]:
                mesh.materials.append(materials[uid])
            mesh.polygons.foreach_set("material_index", spec["meshes"][renderer["mesh"]]["slots"])
            render_objects.append((obj, renderer))

    for obj, renderer in render_objects:
        if renderer["skin"]:
            create_skin(lib, renderer, obj, nodes)
    visual_activation_drivers(spec, nodes, render_objects)
    actions_for_nodes(spec, nodes, {renderer["id"]: obj for obj, renderer in render_objects})
    bpy.context.scene.frame_set(1)
    return [obj for obj, _ in render_objects]


def static_viewport_visibility(obj):
    # A static hide flag does not delete the mesh, weights, rig or shape keys.
    # Do not disable viewport evaluation for geometry controlled by an activation clip.
    return not obj.get("unity_activation_switch")


def build(spec, staging, destination, catalog, strategy):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.context.preferences.filepaths.save_version = 0
    entry = spec["asset"]
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.render.fps = FPS
    scene.frame_set(1)
    lib = tag(bpy.data.collections.new(entry["name"]), entry["id"], entry["name"])
    scene.collection.children.link(lib)
    lib.asset_mark()
    lib.asset_data.catalog_id = catalog
    lib.asset_data.description = f"Unity • {entry['source']['version']} • {entry['source']['file']}"
    lib.asset_data.tags.new("Unity")
    lib.asset_data.tags.new(entry["category"])
    lib.asset_data.tags.new("Geometry and texture thumbnail")
    if spec.get("fbx"):
        meshes, images = import_package_fbx(spec, staging, lib)
        lib.asset_data.tags.new("FBX preview")
    else:
        images = load_images(spec, staging)
        materials = {uid: assign_material(config, images, spec["images"]) for uid, config in spec["materials"].items()}
        meshes = build_native_meshes(spec, lib, materials)
        if spec["actions"]:
            note_native_timebase(lib, scene.render.fps, scene.render.fps_base)
            lib.asset_data.tags.new("Native NLA; adapt when scene FPS differs")
    if any(item.get("approximation") for item in spec["materials"].values()):
        lib.asset_data.tags.new("Approximate material")
    if spec.get("preview_reasons"):
        lib.asset_data.tags.new("Source feature preview")
        lib["unity_preview_reasons"] = encode(spec["preview_reasons"])
    lib["unity_source"] = encode(entry["source"])
    lib["unity_source_graph"] = encode({"dependencies": spec["dependencies"], "edges": spec["edges"]})
    if spec.get("effects"):
        lib["unity_effects"] = encode(spec["effects"])
    if spec.get("lod_groups"):
        lib.asset_data.tags.new("Static LOD preview")
        lib["unity_lod_groups"] = encode(spec["lod_groups"])
    activate(preview_objects(meshes)[0] if spec.get("lod_groups") else meshes[0])

    if strategy == "pack-all-v1":
        bpy.ops.file.pack_all()
    elif strategy == "pack-images-v1":
        for image in set(images.values()):
            image.pack()
    else:
        raise Hold(f"Unknown approved build recipe {strategy}")
    for image in set(images.values()):
        # Avoid keeping staging paths in packed libraries.
        image.filepath = "//" + safe_name(image.name) + Path(image.filepath).suffix

    preview = destination.with_suffix(".png")
    thumbnail(lib, meshes, preview)
    if not spec.get("fbx"):
        by_id = {r["id"]: r for n in spec["nodes"] for r in n["renderers"]}
        for obj in meshes:
            r = by_id[obj["unity_id"]]
            # Preserve static visibility even when skin or shapes must remain editable.
            if static_viewport_visibility(obj):
                obj.hide_viewport = not r["enabled"]
                obj["unity_static_viewport_visibility"] = True
        bpy.context.view_layer.update()
    bpy.ops.wm.save_as_mainfile(filepath=str(destination), compress=True)
    return preview


def close_flat(actual, expected, tol=TOL):
    if len(actual) != len(expected):
        return False
    for observed, wanted in zip(actual, expected, strict=True):
        if isinstance(wanted, (tuple, list, Vector)):
            if not close_flat(observed, wanted, tol):
                return False
        elif not math.isclose(observed, wanted, rel_tol=0.000003, abs_tol=tol):
            return False
    return True


def check(condition, statement):
    if not condition:
        raise Hold(statement)


def linked_from(target, output):
    return len(target.links) == 1 and target.links[0].from_socket == output


def verify_texture(nodes, label, binding, images, uv_map):
    tex = nodes[f"Source {label} Texture"]
    mapping = nodes["Source UV Transform" if label == "Base" else f"Source {label} UV Transform"]
    image = tex.image
    original = images[binding["image"]]
    check(tex["unity_image_id"] == binding["image"] and image and image.packed_file,
          f"Missing source {label.lower()} texture in packed material")
    check(hashlib.sha256(image.packed_file.data).hexdigest() == original["sha256"]
          and list(image.size) == original["size"], f"Packed {label.lower()} texture differs from source")
    colorspace = {0: "Non-Color", 1: "sRGB"}.get(original["color_space"])
    check((colorspace is None or image.colorspace_settings.name == colorspace)
          and image.alpha_mode == original.get("alpha_mode", "STRAIGHT")
          and tex.extension == ("REPEAT" if original["wrap"] == 0 else "EXTEND")
          and tex.interpolation == ("Closest" if original["filter"] == 0 else "Linear"),
          "Source texture color space, wrap or filtering changed")
    check(mapping.bl_idname == "ShaderNodeMapping" and mapping.vector_type == "POINT"
          and not any(mapping.inputs[name].is_linked for name in ("Scale", "Location", "Rotation"))
          and close_flat(mapping.inputs["Scale"].default_value, (*binding["scale"], 1))
          and close_flat(mapping.inputs["Location"].default_value, (*binding["offset"], 0))
          and close_flat(mapping.inputs["Rotation"].default_value, (0, 0, 0)),
          f"Source {label.lower()} UV transform changed")
    vector = mapping.inputs["Vector"]
    uv = vector.links[0].from_node if len(vector.links) == 1 else None
    check(uv is not None and uv.bl_idname == "ShaderNodeUVMap" and uv.uv_map == uv_map
          and linked_from(vector, uv.outputs["UV"])
          and linked_from(tex.inputs["Vector"], mapping.outputs["Vector"]),
          f"Source {label.lower()} UV input changed")
    return tex


def verify_tinted_texture(nodes, label, color, binding, tint_value, images, uv_map, *, rgb_only=False):
    tex = verify_texture(nodes, label, binding, images, uv_map)
    tint = nodes["Source Tint" if label == "Base" else f"Source {label} Tint"]
    check(tint.bl_idname == "ShaderNodeMixRGB"
          and linked_from(color, tint.outputs[0]) and linked_from(tint.inputs[1], tex.outputs["Color"])
          and tint.blend_type == "MULTIPLY" and not tint.use_clamp
          and not tint.inputs[0].is_linked and tint.inputs[0].default_value == 1
          and not tint.inputs[2].is_linked and close_flat(tint.inputs[2].default_value, tint_value),
          f"Source {label.lower()} RGB texture or tint is disconnected")
    if rgb_only:
        check(not tex.outputs["Alpha"].is_linked,
              f"RGB-only preview must not sample source {label.lower()} texture alpha")


def verify_opacity(material, shader, spec):
    nodes = material.node_tree.nodes
    mask = nodes["Unity Alpha Cutout"]
    below = nodes["Below Source Alpha Cutoff"]
    check(material.surface_render_method == "DITHERED" and mask.operation == "SUBTRACT"
          and mask.inputs[0].default_value == 1 and mask.inputs[1].links[0].from_socket == below.outputs[0]
          and shader.inputs["Alpha"].links[0].from_socket == mask.outputs[0],
          "Source alpha cutout output is disconnected")
    check(below.operation == "LESS_THAN" and close_flat([below.inputs[1].default_value], [spec["cutoff"]]),
          "Source opacity cutoff changed")
    if spec["texture_alpha"]:
        combine = nodes["Source Texture Alpha Times Tint"]
        check(combine.operation == "MULTIPLY" and close_flat([combine.inputs[1].default_value], [spec["tint_alpha"]])
              and combine.inputs[0].links[0].from_socket == nodes["Source Base Texture"].outputs["Alpha"]
              and below.inputs[0].links[0].from_socket == combine.outputs[0], "Source texture or tint alpha changed")
    else:
        check(not below.inputs[0].is_linked and close_flat([below.inputs[0].default_value], [spec["tint_alpha"]]),
              "Source tint-only alpha changed")


def verify_surface_inputs(nodes, shader, spec, images, uv_map):
    normal = spec.get("normal")
    if normal:
        binding = normal["texture"]
        texture = verify_texture(nodes, "Normal", binding, images, uv_map)
        source = texture.outputs["Color"]
        if binding["flip_green"]:
            separate = nodes["Source Normal Channels"]
            invert = nodes["Flip Source Green"]
            combine = nodes["Recombine Source Normal"]
            check(separate.inputs["Color"].links[0].from_socket == source
                  and invert.operation == "SUBTRACT" and invert.inputs[0].default_value == 1
                  and invert.inputs[1].links[0].from_socket == separate.outputs["Green"]
                  and combine.inputs["Green"].links[0].from_socket == invert.outputs[0]
                  and all(combine.inputs[name].links[0].from_socket == separate.outputs[name] for name in ("Red", "Blue")),
                  "Normal map green-channel conversion changed")
            source = combine.outputs["Color"]
        node = nodes["Unity Normal Map"]
        check(node.space == "TANGENT" and node.uv_map == uv_map
              and math.isclose(node.inputs["Strength"].default_value, normal["strength"], rel_tol=1e-6, abs_tol=TOL)
              and node.inputs["Color"].links[0].from_socket == source
              and shader.inputs["Normal"].links[0].from_socket == node.outputs["Normal"],
              "Tangent-space normal mapping changed")
    metallic = spec.get("metallic_map")
    if metallic:
        texture = verify_texture(nodes, "Metallic", metallic, images, uv_map)
        channels = nodes["Unity Metallic Channels"]
        check(channels.inputs["Color"].links[0].from_socket == texture.outputs["Color"]
              and shader.inputs["Metallic"].links[0].from_socket == channels.outputs["Red"],
              "Metallic must read the red channel")
    smoothness = spec.get("smoothness_map")
    if smoothness:
        label = "Base" if smoothness["source"] == "base" else "Metallic"
        alpha = nodes[f"Source {label} Texture"].outputs["Alpha"]
        transform = nodes["Unity Smoothness to Roughness"]
        check(transform.operation == "MULTIPLY_ADD"
              and close_flat((transform.inputs[1].default_value, transform.inputs[2].default_value),
                             (-smoothness["scale"], 1))
              and transform.inputs[0].links[0].from_socket == alpha
              and shader.inputs["Roughness"].links[0].from_socket == transform.outputs[0],
              "Roughness must use 1 minus the scaled source alpha")


def material_checks(materials):
    labels = {"emission": "emission_mapping", "normal": "normal_mapping",
              "metallic_map": "metallic_red_channel", "smoothness_map": "smoothness_alpha_channel",
              "opacity": "opacity_mapping", "retained_textures": "unmapped_source_textures"}
    return [check for key, check in labels.items() if any(mat.get(key) for mat in materials.values())]


def verify_material(material, spec, images):
    check(material["unity_shader"] == spec["shader"] and material["unity_shader_id"] == spec["shader_id"]
          and material["unity_parameters"] == encode(spec["original"]), "Source shader metadata changed")
    if spec.get("approximation"):
        check(material.get("material_approximation") == encode(spec["approximation"]), "Preview material metadata changed")
    nodes = material.node_tree.nodes
    shader = nodes["GameToBlend Shader"]
    surface = next(node for node in nodes if node.type == "OUTPUT_MATERIAL").inputs["Surface"]
    check(surface.is_linked and surface.links[0].from_node == shader, "Material shader is not connected")
    if not spec["unlit"]:
        check(close_flat([shader.inputs[name].default_value for name in ("Metallic", "Roughness")],
                         [spec["metallic"], spec["roughness"]]), "Material parameters changed")
    color = shader.inputs["Color" if spec["unlit"] else "Base Color"]
    uv_map = spec.get("uv_map", "UV0")
    approximation = spec.get("approximation") or {}
    if spec["base"]:
        rgb_only = approximation.get("base_texture_alpha") == "not_sampled"
        verify_tinted_texture(nodes, "Base", color, spec["base"], spec["tint"], images, uv_map,
                              rgb_only=rgb_only)
        if spec["shader"] in SHADERS or rgb_only:
            check(nodes["Source Base Texture"].image.alpha_mode == "CHANNEL_PACKED",
                  "Source base texture must sample RGB independently of alpha")
        if rgb_only:
            check(not shader.inputs["Alpha"].is_linked and shader.inputs["Alpha"].default_value == 1,
                  "RGB-only preview must remain opaque")
    else:
        check(not color.is_linked and close_flat(color.default_value, spec["tint"]), "Material color changed")
    emission = spec.get("emission")
    if emission:
        tint, strength = emission_parameters(emission)
        socket = shader.inputs["Emission Color"]
        check(math.isclose(shader.inputs["Emission Strength"].default_value, strength, rel_tol=1e-6, abs_tol=TOL),
              "Source emission strength changed")
        if emission["texture"]:
            rgb_only = approximation.get("emission", {}).get("preview_texture_alpha") == "not_sampled"
            verify_tinted_texture(nodes, "Emission", socket, emission["texture"], tint, images, uv_map,
                                  rgb_only=rgb_only)
        else:
            check(not socket.is_linked and close_flat(socket.default_value, tint), "Source emission color changed")
    verify_surface_inputs(nodes, shader, spec, images, uv_map)
    if spec.get("opacity"):
        verify_opacity(material, shader, spec["opacity"])
    for slot, binding in spec.get("retained_textures", {}).items():
        extra = verify_texture(nodes, f"Unmapped {slot}", binding, images, uv_map)
        check(not any(output.is_linked for output in extra.outputs),
              f"Unmapped source texture {slot!r} must not imply a verified shader connection")



def verify_skin(obj, source, nodes, depsgraph):
    spec = source["skin"]
    modifier = obj.modifiers.get("Unity Skin")
    check(modifier and modifier.type == "ARMATURE" and modifier.object and
          not modifier.use_deform_preserve_volume, "Missing original skin modifier")
    rig = modifier.object
    check(rig.parent == obj.parent and rig["unity_id"] == source["id"], "Skin is bound to a different renderer")
    bones = {bone["unity_transform"]: bone for bone in rig.data.bones}
    check(len(rig.data.bones) == len(spec["bones"]) and set(bones) == set(spec["bones"]),
          "Unity bone count or bindings changed")
    deform = []
    evaluated = obj.evaluated_get(depsgraph)
    mesh_inverse = evaluated.matrix_world.inverted()
    for uid, bind in zip(spec["bones"], spec["bind"], strict=True):
        bone = bones[uid]
        check(close_flat(bone.matrix_local, translated_bind(bind)), "Original bind pose matrix changed")
        parent = nodes[uid].parent
        while parent and parent["unity_id"] not in bones:
            parent = parent.parent
        check(bone.parent == (bones[parent["unity_id"]] if parent else None), "Original bone parent changed")
        pose = rig.pose.bones[bone.name]
        link = pose.constraints["Unity Transform"]
        check(link.target == nodes[uid] and link.target_space == link.owner_space == "WORLD",
              "Skin does not follow the source Transform")
        bone_world = nodes[uid].evaluated_get(depsgraph).matrix_world
        deform.append(mesh_inverse @ bone_world @ UNITY_TO_BLEND @ Matrix(bind) @ UNITY_TO_BLEND)
    group_bones = {obj.vertex_groups[bones[uid].name].index: index for index, uid in enumerate(spec["bones"])}
    coordinates = shape_coordinates(obj, depsgraph) if obj.data.shape_keys else [v.co for v in obj.data.vertices]
    for vertex, point, wanted, actual in zip(
        obj.data.vertices, coordinates, spec["weights"], evaluated.data.vertices, strict=True
    ):
        groups = sorted([[group_bones[item.group], item.weight] for item in vertex.groups])
        check(close_flat(groups, sorted(wanted)), "Source skin weights changed")
        expected = sum((deform[index] @ point * weight for index, weight in wanted), Vector())
        # Blender normalizes the total influence when the Unity storage is quantized.
        expected /= sum(weight for _, weight in wanted)
        check(close_flat(actual.co, expected, tol=0.00015),
              f"Skin vertex {vertex.index} at frame {bpy.context.scene.frame_current_final}: "
              f"expected {tuple(expected)}, got {tuple(actual.co)}")


def verify_preview_center(objects):
    meshes = [obj for obj in objects if obj.type == "MESH" and obj.data.polygons]
    selected = preview_objects(meshes)
    # An initially invisible asset can have a presentation thumbnail of its source mesh.
    # Temporarily enable static viewport geometry for the bounds calculation only.
    hidden = [obj for obj in selected if obj.get("unity_static_viewport_visibility") and obj.hide_viewport]
    try:
        for obj in hidden:
            obj.hide_viewport = False
        center, _ = preview_bounds(selected)
    finally:
        for obj in hidden:
            obj.hide_viewport = True
        bpy.context.view_layer.update()
    views = [area.spaces.active.region_3d.view_location for screen in bpy.data.screens
             for area in screen.areas if area.type == "VIEW_3D"]
    check(views and all(close_flat(view, center) for view in views),
          f"Saved preview center differs from visible geometry center {tuple(center)}")


def shape_values(frames, weight):
    weights = [item["weight"] for item in frames]
    if len(weights) == 1:
        return [weight / weights[0]]
    if not 0 <= weight <= weights[-1]:
        raise Hold(f"Blend shape weight {weight:g} is outside the authored in-between range 0–{weights[-1]:g}")
    result = [0.] * len(weights)
    lower = 0.
    for index, upper in enumerate(weights):
        if weight <= upper:
            fraction = (weight - lower) / (upper - lower)
            result[index] = fraction
            if index:
                result[index - 1] = 1 - fraction
            return result
        lower = upper
    return result


def verify_shape_data(obj, mesh):
    channels = mesh["blend_shapes"]
    basis, labels = shape_label_sets(channels)
    shapes = obj.data.shape_keys
    check(shapes and list(shapes.key_blocks.keys()) == [basis, *(name for names in labels for name in names)],
          "Blend shape channel or in-between names changed")
    check(close_flat([point.co for point in shapes.reference_key.data], [axes(co) for co in mesh["vertices"]]),
          "Blend shape basis differs from source mesh")
    for channel, names in zip(channels, labels, strict=True):
        for index, (frame, name) in enumerate(zip(channel["frames"], names, strict=True)):
            deltas = {delta[0]: delta[1:] for delta in frame["deltas"]}
            for vertex, point in enumerate(shapes.key_blocks[name].data):
                source = Vector(axes(mesh["vertices"][vertex]))
                if vertex in deltas:
                    source += Vector(axes(deltas[vertex][0]))
                check(close_flat(point.co, source),
                      f"Blend shape {name!r}, vertex {vertex}: expected {tuple(source)}, got {tuple(point.co)}")
            for vector, field, component in (("Normal", "normal", 1), ("Tangent", "tangent", 2)):
                if frame[field]:
                    attribute = obj.data.attributes.get(shape_attribute(channel, index, vector))
                    check(attribute and all(close_flat(datum.vector, axes(deltas[vertex][component]) if vertex in deltas
                                                       else (0., 0., 0.)) for vertex, datum in enumerate(attribute.data)),
                          f"Blend shape {name!r} {field} deltas changed")


def verify_shape_controls(obj, mesh, weights, depsgraph, label):
    data = obj.data.shape_keys.evaluated_get(depsgraph)
    channels = mesh["blend_shapes"]
    _, labels = shape_label_sets(channels)
    expected = [Vector(axes(co)) for co in mesh["vertices"]]
    for channel, weight, names in zip(channels, weights, labels, strict=True):
        control = shape_property(channel["hash"])
        check(close_flat((data[control],), (weight,), tol=0.00015),
              f"{label}, blend shape {channel['name']!r}: expected weight {weight:g}, got {data[control]:g}")
        factors = shape_values(channel["frames"], weight)
        for factor, frame, name in zip(factors, channel["frames"], names, strict=True):
            actual = data.key_blocks[name].value
            check(close_flat((actual,), (factor,), tol=0.00015),
                  f"{label}, blend shape {name!r}: expected factor {factor:g}, got {actual:g}")
            if factor:
                for vertex, delta, _, _ in frame["deltas"]:
                    expected[vertex] += Vector(axes(delta)) * factor
    actual = shape_coordinates(obj, depsgraph)
    check(close_flat(actual, expected, tol=0.00015), f"{label}: evaluated blend shape positions changed")
    return expected


def action_evidence(clip, dependencies):
    source = dependencies[clip["id"]]
    return f"{source['file']} PathID {source['path_id']} clip {clip['name']!r}"


def verify_actions(expected, nodes, renders, skins, morph_meshes, dependencies):
    rest_active = {uid: bool(node["unity_active_self"]) for uid, node in nodes.items()}
    matched = set()
    for clip in expected:
        duration = action_duration(clip)
        looping = clip["wrap"] == 2 and duration > 0
        action_start = 0. if looping else 1.
        label = action_evidence(clip, dependencies)
        strips = []
        for owner, bindings in action_targets(clip, nodes, renders).items():
            stashed = [(track, strip) for track in owner.animation_data.nla_tracks for strip in track.strips
                       if strip.action.get("unity_id") == clip["id"] and strip.action["unity_animation_owner"] == clip["owner"]]
            check(len(stashed) == 1, f"{label}: Action is not stashed on {owner.name}")
            track, strip = stashed[0]
            action = strip.action
            check(action.use_fake_user and action["unity_wrap_mode"] == clip["wrap"] and strip.mute and not track.mute,
                  f"{label}: Action settings changed on {owner.name}")
            check(strip.repeat == 1. and strip.use_animated_time == looping
                  and strip.use_animated_time_cyclic == looping and strip.action_frame_start == action_start,
                  f"{label}: NLA frame mapping changed")
            if looping:
                time_curve = strip.fcurves.find("strip_time")
                check(strip.frame_end == MAX_FRAME and time_curve and time_curve.extrapolation == "LINEAR"
                      and len(time_curve.keyframe_points) == 2
                      and all(key.interpolation == "LINEAR" for key in time_curve.keyframe_points),
                      f"{label}: cyclic NLA strip time was not preserved")
            extrapolation = "HOLD_FORWARD" if clip["wrap"] == 8 else "NOTHING"
            check(strip.extrapolation == extrapolation, f"{label}: NLA wrap extrapolation changed on {owner.name}")
            slot = getattr(strip, "action_slot", None)
            curves = dict(action_channels(action)).get(slot.handle if slot else None)
            check(curves is not None, f"{label}: Action slot is not bound to {owner.name}")
            strips.append(strip)
            matched.add(action)
            for binding in bindings:
                for path, axis, keys in action_scalar_curves(binding):
                    curve = curves.find(path, index=axis)
                    check(curve and len(curve.keyframe_points) == len(keys), f"{label}: {path}[{axis}] keyframes changed")
                    check(any(m.type == "CYCLES" for m in curve.modifiers) == (looping and len(keys) > 1),
                          f"{label}: {path}[{axis}] cycle changed")
                    for key, (time, value, _, _, interpolation, _) in zip(curve.keyframe_points, keys, strict=True):
                        frame = time * FPS + action_start
                        actual = curve.evaluate(frame)
                        check(close_flat((key.co[0], actual), (frame, value)) and key.interpolation == interpolation,
                              f"{label} frame {frame:g}: {path}[{axis}] expected {value:g}, got {actual:g}")
                    for left, right in zip(keys, keys[1:]):
                        for fraction in (0.25, 0.5, 0.75):
                            seconds = left[0] + fraction * (right[0] - left[0])
                            frame = seconds * FPS + action_start
                            actual = curve.evaluate(frame)
                            wanted = channel_sample(keys, seconds)
                            check(close_flat((actual,), (wanted,), tol=0.00015),
                                  f"{label} frame {frame:g}: {path}[{axis}] expected {wanted:g}, got {actual:g}")
        scene = bpy.context.scene

        def verify_sample(play_time, source_time):
            frame = play_time * FPS + 1
            scene.frame_set(int(frame), subframe=frame - int(frame))
            depsgraph = bpy.context.evaluated_depsgraph_get()
            sampled_shapes = {}
            for binding in clip["curves"]:
                curves = list(action_scalar_curves(binding))
                wanted = [channel_sample(keys, source_time) for _, _, keys in curves]
                if "renderer" in binding:
                    sampled_shapes[binding["renderer"], binding["shape"]] = wanted[0]
                    continue
                owner = nodes[binding["node"]].evaluated_get(depsgraph)
                prop = binding["path"]
                if prop == "activation":
                    check(close_flat((owner["unity_active_self"],), wanted),
                          f"{label} frame {frame:g}: GameObject {owner.name} activation differs")
                    continue
                actual = getattr(owner, prop)
                if prop.startswith("rotation"):
                    mode = binding["rotation_order"] if prop == "rotation_euler" else "QUATERNION"
                    check(owner.rotation_mode == mode,
                          f"{label} frame {frame:g}: expected rotation mode {mode}, got {owner.rotation_mode}")
                check(close_flat(actual, wanted, tol=0.00015),
                      f"{label} frame {frame:g} target {owner.name!r} {prop}: expected {wanted}, got {tuple(actual)}")
            if any(b["path"] == "activation" for b in clip["curves"]):
                animated = {b["node"]: channel_sample(b["channels"][0], source_time)
                            for b in clip["curves"] if b["path"] == "activation"}
                for obj in renders.values():
                    parent = obj.parent
                    active = bool(obj["unity_renderer_enabled"] and obj.get("unity_lod_preview_visible", True))
                    while parent:
                        uid = parent["unity_id"]
                        active = active and bool(animated.get(uid, rest_active[uid]))
                        parent = parent.parent
                    evaluated = obj.evaluated_get(depsgraph)
                    check(evaluated.hide_render == (not active),
                          f"{label} frame {frame:g}: renderer {obj.name} expected visible={active}")
                    if obj.get("unity_activation_switch"):
                        expected_vertices = len(obj.data.vertices) if active else 0
                        expected_faces = len(obj.data.polygons) if active else 0
                        check(len(evaluated.data.vertices) == expected_vertices
                              and len(evaluated.data.polygons) == expected_faces,
                              f"{label} frame {frame:g}: viewport geometry {obj.name} expected visible={active}")
                        if active:
                            check(close_flat([v.co for v in evaluated.data.vertices],
                                             [v.co for v in obj.data.vertices]),
                                  f"{label} frame {frame:g}: viewport geometry {obj.name} vertices changed")
            for obj, renderer, mesh in morph_meshes:
                weights = [sampled_shapes.get((renderer["id"], channel["hash"]), starting)
                           for channel, starting in zip(mesh["blend_shapes"], renderer["blend_weights"], strict=True)]
                wanted = verify_shape_controls(obj, mesh, weights, depsgraph, f"{label} frame {frame:g}")
                if not renderer["skin"]:
                    actual = [vertex.co for vertex in obj.evaluated_get(depsgraph).data.vertices]
                    check(close_flat(actual, wanted, tol=0.00015), f"{label} frame {frame:g}: morph vertices changed")
            for obj, renderer in skins:
                verify_skin(obj, renderer, nodes, depsgraph)

        try:
            for strip in strips:
                strip.mute = False
            if looping:
                for strip in strips:
                    # Run the inclusive source endpoint once before testing periodic playback.
                    strip.use_animated_time = False
                    strip.frame_end = 1. + strip.action_frame_end
            sample_times = {0., duration / 2, duration}
            for binding in clip["curves"]:
                if binding["path"] == "activation":
                    sample_times.update((duration / 4, duration * .75))
                    times = [key[0] for _, _, keys in action_scalar_curves(binding) for key in keys]
                    sample_times.update(times)
                    sample_times.update((a + b) / 2 for a, b in zip(times, times[1:]))
            for seconds in sorted(sample_times):
                verify_sample(seconds, seconds)
            if clip["wrap"] == 8:
                verify_sample(duration + 1, duration)
            if looping:
                for strip in strips:
                    strip.frame_end = MAX_FRAME
                    strip.use_animated_time = True
                verify_sample(duration * 1.25, duration * .25)
                verify_sample(duration * 2.5, duration * .5)
        finally:
            for strip in strips:
                strip.mute = True
            scene.frame_set(1)
    check(matched == {action for action in bpy.data.actions if action.get("unity_role") != "rest_action"},
          "Incorrect number of Unity Actions")



def verify_line(obj, source):
    line = source["line"]
    vertices = [obj.matrix_world @ vertex.co for vertex in obj.data.vertices]
    check(len(vertices) == 4, "LineRenderer ribbon vertex count differs")
    ends = [(vertices[0], vertices[3]), (vertices[1], vertices[2])]
    world_centerline = [obj.parent.matrix_world @ Vector(axes(point)) for point in line["positions"]]
    check(close_flat([(left + right) / 2 for left, right in ends], world_centerline),
          "LineRenderer world centerline differs from source points")
    check(close_flat([(right - left).length for left, right in ends], [line["width"]] * 2),
          "LineRenderer world width differs from source width")
    colors = obj.data.color_attributes.get("UnityColor")
    check(colors is not None and close_flat([value.color for value in colors.data], [line["color"]] * 4),
          "LineRenderer vertex color differs from source gradient")
    check(obj.hide_render == (not source["enabled"]) and obj.animation_data is None,
          "LineRenderer initial visibility or static lifetime differs from source")


def validate(spec, destination, catalog):
    bpy.ops.wm.open_mainfile(filepath=str(destination), use_scripts=False)
    entry = spec["asset"]
    lib = next(collection for collection in bpy.data.collections if collection.get("unity_id") == entry["id"])
    check(lib.asset_data and lib.asset_data.catalog_id == catalog and min(lib.preview.image_size) >= 64,
          "Asset Browser catalog or preview missing")
    check(lib["unity_source"] == encode(entry["source"]) and lib["unity_source_graph"] ==
          encode({"dependencies": spec["dependencies"], "edges": spec["edges"]}), "Source graph changed")
    if spec.get("preview_reasons"):
        check(lib.get("unity_preview_reasons") == encode(spec["preview_reasons"]), "Preview reasons changed")
    if spec.get("effects"):
        check(lib.get("unity_effects") == encode(spec["effects"]), "Source effect properties changed")
    if spec.get("lod_groups"):
        check(lib.get("unity_lod_groups") == encode(spec["lod_groups"]), "Source LOD metadata changed")
    verify_preview_center(lib.objects)
    if spec.get("actions") and not spec.get("fbx"):
        scene = bpy.context.scene
        rate = lib.get(TIMEBASE, {})
        check(rate.get("version") == 1 and rate.get("source_fps") == FPS
              and rate.get("source_fps_base") == 1. and rate.get("zero_seconds_frame") == 1.
              and rate.get("current_effective_fps") == FPS
              and scene.render.fps == FPS and scene.render.fps_base == 1.,
              "Native Collection timebase metadata changed")
    if spec.get("fbx"):
        check(fbx_signature(lib) == spec["fbx_signature"], "FBX geometry, transform, rig or actions changed during packaging")
        check(lib.get("fbx_action_bindings") == encode(spec["fbx_action_bindings"]),
              "FBX Action owner evidence changed during packaging")
        scene = bpy.context.scene
        timing = spec["fbx_timing"]
        check(lib.get("fbx_timing") == encode(timing)
              and [scene.frame_start, scene.frame_end] == timing["playback_range"]
              and scene.render.fps == timing["fps"] and scene.render.fps_base == timing["fps_base"],
              "FBX frame rate or playback timing changed")
        check(lib["fbx_material_slots"] == encode(spec["material_bindings"]), "Source FBX material slot evidence changed")
        for name, binding in spec["material_bindings"].items():
            slots = [slot.material.get("unity_id") if slot.material else None for slot in lib.objects[name].material_slots]
            check(slots == binding["slots"], f"Source FBX material order changed on {name!r}")
        for material in bpy.data.materials:
            uid = material.get("unity_id")
            if uid in spec["materials"]:
                verify_material(material, spec["materials"][uid], spec["images"])
        checks = ["asset_catalog", "preview", "preview_center", "source_graph",
                  "fbx_import_preservation", "material_slot_order", "packed_images"]
        if spec["fbx_action_bindings"]:
            checks.append("fbx_action_owner_bindings")
        checks.extend(material_checks(spec["materials"]))
        return checks
    nodes = {obj["unity_id"]: obj for obj in lib.objects if obj.get("unity_game_object")}
    renders = {obj["unity_id"]: obj for obj in lib.objects if obj.get("unity_role") == "renderer"}
    check(len(nodes) == len(spec["nodes"]) and len(renders) == sum(len(n["renderers"]) for n in spec["nodes"]),
          "Source node or renderer count changed")
    bpy.context.view_layer.update()
    # Verify the saved visibility before enabling hidden static geometry for matrix QA.
    # Blender does not evaluate the world/local matrices of disabled viewport objects.
    static_hidden = []
    for node in spec["nodes"]:
        for renderer in node["renderers"]:
            obj = renders[renderer["id"]]
            if static_viewport_visibility(obj):
                check(obj.get("unity_static_viewport_visibility") and obj.hide_viewport == (not renderer["enabled"])
                      and obj.visible_get() == renderer["enabled"],
                      "Static renderer viewport visibility differs from Unity")
                if obj.hide_viewport:
                    static_hidden.append(obj)
                    obj.hide_viewport = False
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    skins = []
    morph_meshes = []
    extended_uvs = False
    for node in spec["nodes"]:
        carrier = nodes[node["id"]]
        # Read the authored local basis directly. Blender's evaluated
        # matrix_local can lose precision when converting from a scaled parent.
        check(carrier.parent == nodes.get(node["parent"])
              and close_flat(carrier.matrix_parent_inverse, Matrix.Identity(4))
              and close_flat(carrier.matrix_basis, transform(node)),
              "Transform, pivot or parent differs from Unity")
        check(carrier.get("unity_active_self") == node["active_self"]
              and carrier.get("unity_active_hierarchy") == node["active"]
              and node["active"] == (node["active_self"] and
                  (bool(carrier.parent["unity_active_hierarchy"]) if carrier.parent else True)),
              "GameObject activation or inherited activation differs from Unity")
        for renderer in node["renderers"]:
            obj = renders[renderer["id"]]
            data = obj.data
            mesh = spec["meshes"][renderer["mesh"]]
            check(obj.parent == carrier and close_flat(obj.matrix_local, Matrix.Identity(4))
                  and obj.hide_render != renderer["enabled"], "Mesh pivot or preview visibility differs from source policy")
            lod_visible = renderer.get("lod_visible")
            check(obj.get("unity_lod_preview_visible") == lod_visible, "Renderer LOD preview visibility changed")
            check(obj.get("unity_renderer_enabled") == renderer["component_enabled"]
                  and renderer["enabled"] == (renderer["component_enabled"] and node["active"] and lod_visible is not False),
                  "Renderer component or inherited visibility differs from Unity")
            check(data["unity_id"] == mesh["id"] and close_flat([v.co for v in data.vertices], [axes(v) for v in mesh["vertices"]])
                  and [list(poly.vertices)[::-1] for poly in data.polygons] == mesh["faces"], "Source mesh topology changed")
            check([poly.material_index for poly in data.polygons] == mesh["slots"] and
                  [slot.material["unity_id"] for slot in obj.material_slots] == renderer["materials"],
                  "Source mesh material slots changed")
            extended_uvs |= verify_source_uvs(data, mesh)
            if mesh["normals"]:
                check(normals_match(data, source_normals(data, mesh["normals"])), "Source vertex normals changed")
            if mesh["colors"]:
                check(close_flat([color.color for color in data.color_attributes["UnityColor"].data], mesh["colors"]),
                      "Source vertex colors changed")
            if mesh["tangents"]:
                check(close_flat([item.vector for item in data.attributes["UnityTangent"].data],
                                 [axes(t) for t in mesh["tangents"]]) and
                      close_flat([item.value for item in data.attributes["UnityTangentSign"].data],
                                 [-t[3] for t in mesh["tangents"]]), "Source tangents changed")
            if renderer.get("line"):
                verify_line(obj, renderer)
            if mesh.get("blend_shapes"):
                verify_shape_data(obj, mesh)
                source = spec["dependencies"][mesh["id"]]
                verify_shape_controls(obj, mesh, renderer["blend_weights"], depsgraph,
                                      f"{source['file']} PathID {source['path_id']} at rest")
                morph_meshes.append((obj, renderer, mesh))
            if renderer.get("morph_only"):
                check(obj.get("unity_morph_only") and not renderer["skin"]
                      and not any(m.type == "ARMATURE" for m in obj.modifiers)
                      and not obj.vertex_groups,
                      "Bone-free source morph renderer must not gain an armature or weights")
            if renderer["skin"]:
                verify_skin(obj, renderer, nodes, depsgraph)
                skins.append((obj, renderer))
    materials = {material["unity_id"]: material for material in bpy.data.materials if "unity_id" in material}
    for uid, material in spec["materials"].items():
        verify_material(materials[uid], material, spec["images"])
    verify_actions(spec["actions"], nodes, renders, skins, morph_meshes, spec["dependencies"])
    checks = ["asset_catalog", "preview", "preview_center", "source_graph", "geometry", "uv_layers",
              "material_mappings", "packed_images", "unity_transforms", "source_activation_state"]
    checks.extend(material_checks(spec["materials"]))
    if extended_uvs:
        checks.append("source_uv_extra_components")
    if any(obj.get("unity_static_viewport_visibility") for obj in renders.values()):
        checks.append("static_viewport_visibility")
    if spec.get("lod_groups"):
        checks.extend(("lod_source_metadata", "lod_static_visibility"))
    if any(renderer.get("line") for node in spec["nodes"] for renderer in node["renderers"]):
        checks.extend(("line_width", "line_centerline", "line_color", "line_initial_visibility", "source_effect_properties"))
    if any(r.get("morph_only") for node in spec["nodes"] for r in node["renderers"]):
        checks.append("morph_only_renderer")
    if spec["features"]["skin"]:
        checks.extend(("bind_pose", "skin_weights", "source_skin_deformation"))
    if spec["actions"]:
        checks.extend(("action_binding", "action_keyframes", "curve_interpolation", "action_playback"))
    if any(b["path"] == "activation" for clip in spec["actions"] for b in clip["curves"]):
        checks.extend(("activation_playback", "activation_viewport_geometry"))
    if spec["features"].get("packed_animation"):
        checks.append("packed_clip_binding")
    if any(c.get("encoding") != "packed" and any(b["path"] == "rotation_quaternion" for b in c["curves"])
           for c in spec["actions"]):
        checks.append("legacy_quaternion_playback")
    if any(key[5] for clip in spec["actions"] for binding in clip["curves"]
           for channel in binding.get("channels", []) for key in channel):
        checks.append("streamed_polynomial_endpoints")
    if any(clip["wrap"] == 2 and action_duration(clip) > 0 for clip in spec["actions"]):
        checks.append("action_loop")
    if any(clip["wrap"] == 8 for clip in spec["actions"]):
        checks.append("action_clamp_forever")
    if morph_meshes:
        checks.append("blend_shape_deltas")
    if any("renderer" in binding for clip in spec["actions"] for binding in clip["curves"]):
        checks.append("blend_shape_playback")
    for obj in static_hidden:
        obj.hide_viewport = True
    bpy.context.view_layer.update()
    return checks


def main(argv):
    stage = Path(argv[0])
    jobs = read(stage / argv[1])
    outcome = stage / argv[2]
    checkpoint = outcome.with_suffix(".active")
    partial = outcome.with_suffix(".pending")
    results = []
    for job in jobs:
        uid = job["id"]
        dump(partial, uid)
        partial.replace(checkpoint)
        try:
            spec = read(artifact(stage, job["spec"]))
            path = stage / "candidates" / (uid + ".blend")
            preview = build(spec, stage, path, job["catalog"], job["recipe"])
            result = {"id": uid, "checks": validate(spec, path, job["catalog"]),
                      "file": path.relative_to(stage).as_posix(), "preview": preview.relative_to(stage).as_posix(),
                      "hashes": {"blend": file_hash(path), "preview": file_hash(preview)}}
            if spec.get("fbx"):
                result["provenance"] = {
                    "material_approximations": material_approximations(spec["materials"]),
                    "material_bindings": spec["material_bindings"], "fbx_import": spec["fbx_import"],
                    "fbx_timing": spec["fbx_timing"], "fbx_action_bindings": spec["fbx_action_bindings"],
                    "dependencies": spec["dependencies"], "edges": spec["edges"],
                }
            results.append(result)
        except Exception as exc:
            print(f"Asset {uid}: {error_text(exc)}", flush=True)
            results.append({"id": uid, "error": error_text(exc)})
        dump(partial, results)
        partial.replace(outcome)


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:])
