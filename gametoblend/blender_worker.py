"""Executed by Blender's Python in the local file-decoding sandbox."""
import hashlib
import math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gametoblend.common import Hold, artifact, data_hash, dump, encode, error_text, file_hash, read, safe_name
from gametoblend.materials import material_approximations

UNITY_TO_BLEND = Matrix(((1, 0, 0, 0), (0, 0, 1, 0), (0, 1, 0, 0), (0, 0, 0, 1)))
AXES = (0, 2, 1)
FPS = 30
TOL = 2e-5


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


def create_mesh(spec):
    mesh = tag(bpy.data.meshes.new(named(spec["name"], spec["id"])), spec["id"], spec["name"])
    mesh.from_pydata([axes(co) for co in spec["vertices"]], [], [face[::-1] for face in spec["faces"]])
    if mesh.validate():
        raise Hold("Blender rejected source mesh topology")
    mesh.update()
    for name, coords in spec["uvs"].items():
        layer = mesh.uv_layers.new(name=name)
        for datum, loop in zip(layer.data, mesh.loops, strict=True):
            datum.uv = coords[loop.vertex_index][:2]
    if spec["normals"]:
        mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
        mesh.normals_split_custom_set_from_vertices([axes(value) for value in spec["normals"]])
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
            elif settings["color_space"] not in {1, None}:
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


def animation_points(curve, keys, component):
    curve.keyframe_points.add(len(keys))
    for i, (point, (time, value, slope_in, slope_out)) in enumerate(zip(curve.keyframe_points, keys, strict=True)):
        previous = keys[i - 1][0] if i else time - 1 / FPS
        following = keys[i + 1][0] if i + 1 < len(keys) else time + 1 / FPS
        left, right = (time - previous) / 3, (following - time) / 3
        frame, v = time * FPS + 1, value[component]
        point.co = (frame, v)
        point.interpolation = "BEZIER"
        point.handle_left_type = point.handle_right_type = "FREE"
        point.handle_left = (frame - left * FPS, v - left * slope_in[component])
        point.handle_right = (frame + right * FPS, v + right * slope_out[component])
    curve.update()


def actions_for_nodes(spec, nodes):
    for clip in spec["actions"]:
        by_node = {}
        duration = max(curve["keys"][-1][0] for curve in clip["curves"])
        for curve in clip["curves"]:
            by_node.setdefault(curve["node"], []).append(curve)
        for node, curves in by_node.items():
            owner = nodes[node]
            name = clip["name"] if len(by_node) == 1 else f"{clip['name']} / {owner['unity_name']}"
            action = tag(bpy.data.actions.new(named(name, clip["id"])), clip["id"], clip["name"])
            action["unity_target"] = node
            action["unity_wrap_mode"] = clip["wrap"]
            action.use_fake_user = True
            for binding in curves:
                for i, component in enumerate(AXES):
                    curve = action.fcurves.new(binding["path"], index=i)
                    animation_points(curve, binding["keys"], component)
                    if clip["wrap"] == 2:
                        curve.modifiers.new("CYCLES")
            animation = owner.animation_data_create()
            track = animation.nla_tracks.new()
            track.name = named(clip["name"], clip["id"])
            track.mute = True
            if duration > 0:
                strip = track.strips.new(action.name, 1, action)
                strip.use_sync_length = False
                strip.action_frame_start = 1.0
                strip.action_frame_end = duration * FPS + 1
                strip.frame_start = 1.0
                strip.frame_end = duration * FPS + 1
                strip.extrapolation = "NOTHING"
                bpy.context.scene.frame_end = max(bpy.context.scene.frame_end, math.ceil(strip.frame_end))
            else:
                # A one-key clip still needs a way to be selected on its original target.
                track.strips.new(action.name, 1, action)


def thumbnail(collection, meshes, filename):
    scene = bpy.context.scene
    state = [obj.hide_render for obj in meshes]
    for obj in meshes:
        obj.hide_render = False
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    coords = [
        evaluated.matrix_world @ Vector(co)
        for obj in meshes for evaluated in [obj.evaluated_get(depsgraph)] for co in evaluated.bound_box
    ]
    minimum = Vector(tuple(min(co[i] for co in coords) for i in range(3)))
    maximum = Vector(tuple(max(co[i] for co in coords) for i in range(3)))
    center = (minimum + maximum) / 2
    radius = max((maximum - minimum).length, 0.05)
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
    shading = scene.display.shading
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
        bpy.data.objects.remove(camera, do_unlink=True)
        bpy.data.cameras.remove(camera_data)
        scene.render.engine = "BLENDER_EEVEE_NEXT"
        scene.render.resolution_x = 1920
        scene.render.resolution_y = 1080
        scene.render.filepath = "//"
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
    actions = [(action.name, [
        (curve.data_path, curve.array_index, [(list(key.co), key.interpolation,
          list(key.handle_left), list(key.handle_right)) for key in curve.keyframe_points])
        for curve in action.fcurves]) for action in bpy.data.actions]
    return data_hash({"objects": objects, "actions": actions})


def import_package_fbx(spec, stage, lib):
    model = artifact(stage, spec["fbx"])
    check(file_hash(model) == spec["asset"]["source"]["sha256"], "Staged FBX differs from source")
    bpy.ops.import_scene.fbx(filepath=str(model), use_image_search=False, use_custom_props=False)
    for obj in list(bpy.context.scene.objects):
        if lib not in obj.users_collection:
            lib.objects.link(obj)
        for collection in list(obj.users_collection):
            if collection != lib:
                collection.objects.unlink(obj)
    meshes = [obj for obj in lib.objects if obj.type == "MESH" and obj.data.polygons]
    check(meshes, "FBX contains no polygon mesh")
    spec["fbx_signature"] = fbx_signature(lib)
    armatures = [obj for obj in lib.objects if obj.type == "ARMATURE"]
    spec["fbx_import"] = {
        "meshes": len(meshes), "armatures": len(armatures),
        "bones": sum(len(obj.data.bones) for obj in armatures), "actions": len(bpy.data.actions),
    }
    library = read(artifact(stage, spec["materials"]))
    declared = spec["asset"].get("material_list", {}).get("slots", {})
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
            options = library.get(name, [])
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


def build_native_meshes(spec, lib, materials):
    nodes = {}
    render_objects = []
    for node in spec["nodes"]:
        uid, name = node["id"], node["name"]
        empty = tag(bpy.data.objects.new(named(name, uid), None), uid, name)
        empty["unity_game_object"] = node["game_object"]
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
    actions_for_nodes(spec, nodes)
    return [obj for obj, _ in render_objects]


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
    if spec.get("fbx"):
        meshes, images = import_package_fbx(spec, staging, lib)
        lib.asset_data.tags.new("FBX preview")
    else:
        images = load_images(spec, staging)
        materials = {uid: assign_material(config, images, spec["images"]) for uid, config in spec["materials"].items()}
        meshes = build_native_meshes(spec, lib, materials)
    if any(item.get("approximation") for item in spec["materials"].values()):
        lib.asset_data.tags.new("Approximate material")
    lib["unity_source"] = encode(entry["source"])
    lib["unity_source_graph"] = encode({"dependencies": spec["dependencies"], "edges": spec["edges"]})
    activate(meshes[0])

    if strategy == "pack-all-v1":
        bpy.ops.file.pack_all()
    elif strategy == "pack-images-v1":
        for image in set(images.values()):
            image.pack()
    else:
        raise Hold(f"Unknown approved build recipe {strategy}")
    for image in set(images.values()):
        # Avoid keeping staging paths in packed libraries.
        image.filepath = "//" + safe_name(image.name) + ".png"

    preview = destination.with_suffix(".png")
    thumbnail(lib, meshes, preview)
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


def verify_texture(nodes, label, binding, images, uv_map):
    tex = nodes[f"Source {label} Texture"]
    mapping = nodes["Source UV Transform" if label == "Base" else f"Source {label} UV Transform"]
    image = tex.image
    original = images[binding["image"]]
    check(tex["unity_image_id"] == binding["image"] and image and image.packed_file,
          f"Missing source {label.lower()} texture in packed material")
    check(hashlib.sha256(image.packed_file.data).hexdigest() == original["sha256"]
          and list(image.size) == original["size"], f"Packed {label.lower()} texture differs from source")
    check((image.colorspace_settings.name == "Non-Color") == (original["color_space"] == 0)
          and image.alpha_mode == original.get("alpha_mode", "STRAIGHT")
          and tex.extension == ("REPEAT" if original["wrap"] == 0 else "EXTEND")
          and tex.interpolation == ("Closest" if original["filter"] == 0 else "Linear"),
          "Source texture color space, wrap or filtering changed")
    check(close_flat(mapping.inputs["Scale"].default_value, (*binding["scale"], 1))
          and close_flat(mapping.inputs["Location"].default_value, (*binding["offset"], 0)),
          f"Source {label.lower()} UV transform changed")
    check(mapping.inputs["Vector"].links[0].from_node.uv_map == uv_map
          and tex.inputs["Vector"].links[0].from_node == mapping, f"Source {label.lower()} UV input changed")
    return tex


def verify_tinted_texture(nodes, label, color, binding, tint_value, images, uv_map):
    tex = verify_texture(nodes, label, binding, images, uv_map)
    tint = nodes["Source Tint" if label == "Base" else f"Source {label} Tint"]
    check(color.links[0].from_node == tint and tint.inputs[1].links[0].from_node == tex
          and tint.blend_type == "MULTIPLY" and tint.inputs[0].default_value == 1
          and close_flat(tint.inputs[2].default_value, tint_value), f"Source {label.lower()} texture or tint is disconnected")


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
              "metallic_map": "metallic_red_channel", "smoothness_map": "smoothness_alpha_channel"}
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
    if spec["base"]:
        verify_tinted_texture(nodes, "Base", color, spec["base"], spec["tint"], images, uv_map)
    else:
        check(not color.is_linked and close_flat(color.default_value, spec["tint"]), "Material color changed")
    emission = spec.get("emission")
    if emission:
        tint, strength = emission_parameters(emission)
        socket = shader.inputs["Emission Color"]
        check(math.isclose(shader.inputs["Emission Strength"].default_value, strength, rel_tol=1e-6, abs_tol=TOL),
              "Source emission strength changed")
        if emission["texture"]:
            verify_tinted_texture(nodes, "Emission", socket, emission["texture"], tint, images, uv_map)
        else:
            check(not socket.is_linked and close_flat(socket.default_value, tint), "Source emission color changed")
    verify_surface_inputs(nodes, shader, spec, images, uv_map)


def verify_skin(obj, source, nodes, depsgraph):
    spec = source["skin"]
    modifier = obj.modifiers.get("Unity Skin")
    check(modifier and modifier.type == "ARMATURE" and modifier.object and
          not modifier.use_deform_preserve_volume, "Missing original skin modifier")
    rig = modifier.object
    check(rig.parent == obj.parent and rig["unity_id"] == source["id"], "Skin is bound to a different renderer")
    bones = {bone["unity_transform"]: bone for bone in rig.data.bones}
    check(set(bones) == set(spec["bones"]), "Unity bone bindings changed")
    deform = []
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
        mesh_inverse = obj.evaluated_get(depsgraph).matrix_world.inverted()
        deform.append(mesh_inverse @ bone_world @ UNITY_TO_BLEND @ Matrix(bind) @ UNITY_TO_BLEND)
    group_bones = {obj.vertex_groups[bones[uid].name].index: index for index, uid in enumerate(spec["bones"])}
    evaluated = obj.evaluated_get(depsgraph)
    for vertex, wanted, actual in zip(obj.data.vertices, spec["weights"], evaluated.data.vertices, strict=True):
        groups = sorted([[group_bones[item.group], item.weight] for item in vertex.groups])
        check(close_flat(groups, sorted(wanted)), "Source skin weights changed")
        expected = sum((deform[index] @ vertex.co * weight for index, weight in wanted), Vector())
        # Blender normalizes the total influence when the Unity storage is quantized.
        expected /= sum(weight for _, weight in wanted)
        check(close_flat(actual.co, expected, tol=0.00015), "Skin does not deform according to the source binding")


def hermite(left, right, seconds, component):
    t0, v0, _, out_slope = left
    t1, v1, in_slope, _ = right
    delta = t1 - t0
    s = (seconds - t0) / delta
    h00 = 2 * s**3 - 3 * s**2 + 1
    h10 = s**3 - 2 * s**2 + s
    h01 = -2 * s**3 + 3 * s**2
    h11 = s**3 - s**2
    return h00 * v0[component] + h01 * v1[component] + delta * (h10 * out_slope[component] + h11 * in_slope[component])


def curve_sample(keys, seconds):
    for left, right in zip(keys, keys[1:]):
        if left[0] <= seconds <= right[0]:
            return [hermite(left, right, seconds, component) for component in AXES]
    return axes(keys[0 if seconds < keys[0][0] else -1][1])


def verify_actions(expected, nodes, skins):
    actions = {(action["unity_id"], action["unity_target"]): action for action in bpy.data.actions}
    check(len(actions) == len({(clip["id"], binding["node"]) for clip in expected for binding in clip["curves"]}),
          "Incorrect number of action-to-Transform bindings")
    for clip in expected:
        clip_id = clip["id"]
        for binding in clip["curves"]:
            target = binding["node"]
            action = actions[clip_id, target]
            owner = nodes[target]
            check(action.use_fake_user and action["unity_wrap_mode"] == clip["wrap"]
                  and any(strip.action == action for track in owner.animation_data.nla_tracks for strip in track.strips),
                  "Action is not stashed on its original Transform")
            for axis, component in enumerate(AXES):
                curve = action.fcurves.find(binding["path"], index=axis)
                keys = binding["keys"]
                check(curve and len(curve.keyframe_points) == len(keys), "Action keyframes changed")
                check(any(m.type == "CYCLES" for m in curve.modifiers) == (clip["wrap"] == 2), "Action cycle changed")
                for key, (time, value, _, _) in zip(curve.keyframe_points, keys, strict=True):
                    check(close_flat(key.co, (time * FPS + 1, value[component])), "Action key timing or value changed")
                for left, right in zip(keys, keys[1:]):
                    t0, t1 = left[0], right[0]
                    for fraction in (0.25, 0.5, 0.75):
                        time = t0 + fraction * (t1 - t0)
                        actual = curve.evaluate(time * FPS + 1)
                        check(close_flat((actual,), (hermite(left, right, time, component),), tol=0.00015),
                              "Action interpolation differs from source")
        # Exercise the published NLA binding through Blender's dependency graph.
        duration = max(curve["keys"][-1][0] for curve in clip["curves"])
        if duration <= 0:
            continue
        scene = bpy.context.scene
        tracks = [
            track for node in {curve["node"] for curve in clip["curves"]}
            for track in nodes[node].animation_data.nla_tracks
            if any(strip.action["unity_id"] == clip_id for strip in track.strips)
        ]
        seconds = duration * 0.38
        sample = seconds * FPS + 1
        try:
            for track in tracks:
                track.mute = False
            scene.frame_set(int(sample), subframe=sample - int(sample))
            depsgraph = bpy.context.evaluated_depsgraph_get()
            for binding in clip["curves"]:
                owner = nodes[binding["node"]].evaluated_get(depsgraph)
                observed = getattr(owner, binding["path"])
                check(close_flat(observed, curve_sample(binding["keys"], seconds), tol=0.00015),
                      "Blender NLA playback does not drive the source Transform")
            for obj, renderer in skins:
                verify_skin(obj, renderer, nodes, depsgraph)
        finally:
            for track in tracks:
                track.mute = True
            scene.frame_set(1)


def validate(spec, destination, catalog):
    bpy.ops.wm.open_mainfile(filepath=str(destination), use_scripts=False)
    entry = spec["asset"]
    lib = next(collection for collection in bpy.data.collections if collection.get("unity_id") == entry["id"])
    check(lib.asset_data and lib.asset_data.catalog_id == catalog and min(lib.preview.image_size) >= 64,
          "Asset Browser catalog or preview missing")
    check(lib["unity_source"] == encode(entry["source"]) and lib["unity_source_graph"] ==
          encode({"dependencies": spec["dependencies"], "edges": spec["edges"]}), "Source graph changed")
    if spec.get("fbx"):
        check(fbx_signature(lib) == spec["fbx_signature"], "FBX geometry, transform, rig or actions changed during packaging")
        check(lib["fbx_material_slots"] == encode(spec["material_bindings"]), "Source FBX material slot evidence changed")
        for name, binding in spec["material_bindings"].items():
            slots = [slot.material.get("unity_id") if slot.material else None for slot in lib.objects[name].material_slots]
            check(slots == binding["slots"], f"Source FBX material order changed on {name!r}")
        for material in bpy.data.materials:
            uid = material.get("unity_id")
            if uid in spec["materials"]:
                verify_material(material, spec["materials"][uid], spec["images"])
        checks = ["asset_catalog", "preview", "source_graph", "fbx_import_preservation", "material_slot_order", "packed_images"]
        checks.extend(material_checks(spec["materials"]))
        return checks
    nodes = {obj["unity_id"]: obj for obj in lib.objects if obj.get("unity_game_object")}
    renders = {obj["unity_id"]: obj for obj in lib.objects if obj.get("unity_role") == "renderer"}
    check(len(nodes) == len(spec["nodes"]) and len(renders) == sum(len(n["renderers"]) for n in spec["nodes"]),
          "Source node or renderer count changed")
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    skins = []
    for node in spec["nodes"]:
        carrier = nodes[node["id"]]
        check(carrier.parent == nodes.get(node["parent"]) and close_flat(carrier.matrix_local, transform(node)),
              "Transform, pivot or parent differs from Unity")
        for renderer in node["renderers"]:
            obj = renders[renderer["id"]]
            data = obj.data
            mesh = spec["meshes"][renderer["mesh"]]
            check(obj.parent == carrier and close_flat(obj.matrix_local, Matrix.Identity(4))
                  and obj.hide_render != renderer["enabled"], "Mesh pivot or visibility differs from Unity")
            check(data["unity_id"] == mesh["id"] and close_flat([v.co for v in data.vertices], [axes(v) for v in mesh["vertices"]])
                  and [list(poly.vertices)[::-1] for poly in data.polygons] == mesh["faces"], "Source mesh topology changed")
            check([poly.material_index for poly in data.polygons] == mesh["slots"] and
                  [slot.material["unity_id"] for slot in obj.material_slots] == renderer["materials"],
                  "Source mesh material slots changed")
            check(set(data.uv_layers.keys()) == set(mesh["uvs"]), "Source UV layers changed")
            for name, coords in mesh["uvs"].items():
                check(all(close_flat(uv.uv, coords[loop.vertex_index][:2])
                          for uv, loop in zip(data.uv_layers[name].data, data.loops, strict=True)), "Source UV values changed")
            if mesh["normals"]:
                check(data.has_custom_normals and all(
                    close_flat(loop.vector, Vector(axes(mesh["normals"][data.loops[index].vertex_index])).normalized(), tol=0.0012)
                    for index, loop in enumerate(data.corner_normals)), "Source vertex normals changed")
            if mesh["colors"]:
                check(close_flat([color.color for color in data.color_attributes["UnityColor"].data], mesh["colors"]),
                      "Source vertex colors changed")
            if mesh["tangents"]:
                check(close_flat([item.vector for item in data.attributes["UnityTangent"].data],
                                 [axes(t) for t in mesh["tangents"]]) and
                      close_flat([item.value for item in data.attributes["UnityTangentSign"].data],
                                 [-t[3] for t in mesh["tangents"]]), "Source tangents changed")
            if renderer["skin"]:
                verify_skin(obj, renderer, nodes, depsgraph)
                skins.append((obj, renderer))
    materials = {material["unity_id"]: material for material in bpy.data.materials if "unity_id" in material}
    for uid, material in spec["materials"].items():
        verify_material(materials[uid], material, spec["images"])
    verify_actions(spec["actions"], nodes, skins)
    checks = ["asset_catalog", "preview", "source_graph", "geometry", "uv_layers",
              "material_mappings", "packed_images", "unity_transforms"]
    checks.extend(material_checks(spec["materials"]))
    if spec["features"]["skin"]:
        checks.extend(("bind_pose", "skin_weights", "source_skin_deformation"))
    if spec["features"]["legacy_animation"]:
        checks.extend(("action_binding", "action_keyframes", "curve_interpolation", "action_playback"))
    return checks


def main(argv):
    stage = Path(argv[0])
    jobs = read(stage / argv[1])
    results = []
    for job in jobs:
        uid = job["id"]
        try:
            spec = read(artifact(stage, job["spec"]))
            path = stage / "candidates" / (uid + ".blend")
            preview = build(spec, stage, path, job["catalog"], job["recipe"])
            result = {"id": uid, "checks": validate(spec, path, job["catalog"]),
                      "file": path.relative_to(stage).as_posix(), "preview": preview.relative_to(stage).as_posix()}
            if spec.get("fbx"):
                result["provenance"] = {
                    "material_approximations": material_approximations(spec["materials"]),
                    "material_bindings": spec["material_bindings"], "fbx_import": spec["fbx_import"],
                    "dependencies": spec["dependencies"], "edges": spec["edges"],
                }
            results.append(result)
        except Exception as exc:
            print(f"Asset {uid}: {error_text(exc)}", flush=True)
            results.append({"id": uid, "error": error_text(exc)})
        dump(stage / argv[2], results)


if __name__ == "__main__":
    main(sys.argv[sys.argv.index("--") + 1:])
