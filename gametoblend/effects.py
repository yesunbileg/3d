"""Capture Unity effect settings and reconstruct directly representable LineRenderers."""
import math

from .common import Hold, error_text


EFFECT_RENDERERS = {"ParticleSystemRenderer", "LineRenderer", "TrailRenderer"}


def source_value(value):
    # Unity can use infinite slopes for steps. Keep those in JSON diagnostics.
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {key: source_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [source_value(item) for item in value]
    return value


def vector(value, keys):
    return [value[key] for key in keys] if value is not None else None


def source_curve(curve):
    if curve is None:
        return None
    return {
        "keys": curve["m_Curve"],
        "pre_infinity": curve["m_PreInfinity"],
        "post_infinity": curve["m_PostInfinity"],
    }


def min_max_curve(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        return {"mode": 0, "scalar": value}
    mode = value["minMaxState"]
    result = {"mode": mode, "scalar": value["scalar"]}
    if mode in {2, 3}:
        result["min_scalar"] = value.get("minScalar")
    if mode != 0 and mode != 3:
        result["max_curve"] = source_curve(value.get("maxCurve"))
    if mode == 2:
        result["min_curve"] = source_curve(value.get("minCurve"))
    return result


def gradient(value):
    if value is None:
        return None
    return {
        "mode": value.get("m_Mode"),
        "color_keys": [
            {"time": value[f"ctime{i}"] / 65535, "rgb": vector(value[f"key{i}"], "rgb")}
            for i in range(value["m_NumColorKeys"])
        ],
        "alpha_keys": [
            {"time": value[f"atime{i}"] / 65535, "alpha": value[f"key{i}"]["a"]}
            for i in range(value["m_NumAlphaKeys"])
        ],
    }


def min_max_gradient(value):
    mode = value["minMaxState"]
    result = {"mode": mode}
    if mode in {0, 2}:
        result["max_color"] = vector(value.get("maxColor"), "rgba")
    if mode == 2:
        result["min_color"] = vector(value.get("minColor"), "rgba")
    if mode in {1, 3, 4}:
        result["max_gradient"] = gradient(value.get("maxGradient"))
    if mode == 3:
        result["min_gradient"] = gradient(value.get("minGradient"))
    return result


def particle_properties(reader, package):
    raw = reader.parse_as_dict()
    initial = raw["InitialModule"]
    emission = raw["EmissionModule"]
    modules = sorted(name for name, module in raw.items()
                     if name.endswith("Module") and isinstance(module, dict) and module.get("enabled"))
    # Evidence only: serialized settings cannot recover the seed chosen at
    # runtime when auto-random seeding is enabled, nor the emitter motion.
    simulation = {name: raw[key] for name, key in (
        ("auto_random_seed", "autoRandomSeed"), ("random_seed", "randomSeed"),
        ("move_with_transform", "moveWithTransform"), ("scaling_mode", "scalingMode"),
    ) if key in raw}
    if pointer := raw.get("moveWithCustomTransform"):
        simulation["custom_transform_pointer"] = [pointer["m_FileID"], str(pointer["m_PathID"])]
    result = {
        "particle_system": package.graph.reference(reader),
        "serialized_simulation": simulation,
        "play_on_awake": raw.get("playOnAwake"),
        "prewarm": raw.get("prewarm"),
        "looping": raw.get("looping"),
        "duration": raw.get("lengthInSec"),
        "simulation_speed": raw.get("simulationSpeed", raw.get("speed")),
        "start_delay": min_max_curve(raw.get("startDelay")),
        "start_lifetime": min_max_curve(initial.get("startLifetime")),
        "start_speed": min_max_curve(initial.get("startSpeed")),
        "gravity_modifier": min_max_curve(initial.get("gravityModifier")),
        "start_size": min_max_curve(initial.get("startSize")),
        "start_color": min_max_gradient(initial["startColor"]),
        "max_particles": initial.get("maxNumParticles"),
        "size_over_lifetime": raw.get("SizeModule") if "SizeModule" in modules else None,
        "color_over_lifetime": raw.get("ColorModule") if "ColorModule" in modules else None,
        "enabled_modules": modules,
        "emission_enabled": emission.get("enabled"),
        "time_emission_rate": min_max_curve(emission.get("rateOverTime", emission.get("rate"))),
        "distance_emission_rate": min_max_curve(emission.get("rateOverDistance")),
        "emission_bursts": emission.get("m_Bursts", emission.get("bursts")),
    }
    if initial.get("size3D"):
        result["start_size_y"] = min_max_curve(initial.get("startSizeY"))
        result["start_size_z"] = min_max_curve(initial.get("startSizeZ"))
    return result


def line_parameters(raw):
    parameters = raw.get("m_Parameters") or {}
    return {
        "width_multiplier": parameters.get("widthMultiplier"),
        "width_curve": source_curve(parameters.get("widthCurve")),
        "color_gradient": gradient(parameters.get("colorGradient", raw.get("m_Colors"))),
        "legacy_start_width": parameters.get("startWidth", raw.get("m_StartWidth")),
        "legacy_end_width": parameters.get("endWidth", raw.get("m_EndWidth")),
        "legacy_start_color": vector(parameters.get("m_StartColor"), "rgba"),
        "legacy_end_color": vector(parameters.get("m_EndColor"), "rgba"),
        "alignment": parameters.get("alignment"),
        "corner_vertices": parameters.get("numCornerVertices"),
        "cap_vertices": parameters.get("numCapVertices"),
        "texture_mode": parameters.get("textureMode"),
        "generate_lighting_data": parameters.get("generateLightingData"),
    }


def source_material_slots(package, renderer, record):
    graph = package.graph
    source = graph.get(renderer)
    for index, pointer in enumerate(source.m_Materials):
        slot = {"slot": index, "pointer": {"file_id": pointer.m_FileID, "path_id": str(pointer.m_PathID)}}
        record["materials"].append(slot)
        if not pointer:
            slot["empty"] = True
            continue
        try:
            material, _ = package.target(renderer, f"effect_material[{index}]", pointer, "Material")
            obj = graph.get(material)
            slot.update(source=graph.reference(material), name=obj.m_Name)
            shader_reader, _ = package.target(material, "shader", obj.m_Shader, "Shader")
            shader = graph.get(shader_reader)
            slot.update(shader=getattr(shader.m_ParsedForm, "m_Name", None) or shader.m_Name,
                        shader_source=graph.reference(shader_reader))
        except Exception as exc:
            slot["error"] = error_text(exc)
            record["reasons"].append(f"Material slot {index}: {slot['error']}")


def particle_mesh_slots(package, renderer, raw, record):
    slots = []
    for index in range(4):
        suffix = str(index) if index else ""
        field = f"m_Mesh{suffix}"
        if field not in raw:
            continue
        value = raw[field]
        slot = {"slot": index, "pointer": {"file_id": value["m_FileID"], "path_id": str(value["m_PathID"])}}
        weight = f"m_MeshWeighting{suffix}"
        if weight in raw:
            slot["weight"] = raw[weight]
        slots.append(slot)
        if not value["m_PathID"]:
            slot["empty"] = True
            continue
        try:
            pointer = getattr(package.graph.get(renderer), field)
            mesh, _ = package.target(renderer, f"particle_mesh[{index}]", pointer, "Mesh")
            slot["source"] = package.graph.reference(mesh)
        except Exception as exc:
            slot["error"] = error_text(exc)
            record["reasons"].append(f"Particle mesh slot {index}: {slot['error']}")
    return slots


def static_line_size_and_color(parameters):
    curve = parameters["width_curve"]
    keys = curve["keys"] if curve else []
    if (not keys or parameters["width_multiplier"] is None
            or any(key["value"] != keys[0]["value"] or key["inSlope"] or key["outSlope"]
                   or key.get("weightedMode") for key in keys)
            or (len(keys) > 1 and (keys[0]["time"] > 0 or keys[-1]["time"] < 1))
            or any(left["time"] >= right["time"] for left, right in zip(keys, keys[1:]))):
        raise Hold("LineRenderer width is not constant on the source interval")
    width = keys[0]["value"] * parameters["width_multiplier"]
    if not math.isfinite(width) or width <= 0:
        raise Hold("LineRenderer has no finite positive width")
    colors = parameters["color_gradient"]
    color_keys = colors["color_keys"] if colors else []
    alpha_keys = colors["alpha_keys"] if colors else []
    if (not color_keys or not alpha_keys or any(k["rgb"] != color_keys[0]["rgb"] for k in color_keys)
            or any(k["alpha"] != alpha_keys[0]["alpha"] for k in alpha_keys)):
        raise Hold("LineRenderer gradient does not have a constant source color")
    rgba = [*color_keys[0]["rgb"], alpha_keys[0]["alpha"]]
    if not all(math.isfinite(channel) and 0 <= channel <= 1 for channel in rgba):
        raise Hold("LineRenderer color channels are outside the verified range")
    return width, rgba


def line_mesh(package, reader, node, effect, runtime_controlled):
    properties = effect["source_properties"]
    positions = properties["positions"]
    settings = (
        (properties["world_space"], "world-space positions"),
        (properties["alignment"] == 0, "camera-facing alignment"),
        (properties["alignment"] not in {0, 1}, f"alignment mode {properties['alignment']}"),
        (runtime_controlled, "Unity scripts or animation that can drive geometry or visibility"),
        (properties["loop"], "looping"),
        (len(positions) != 2, f"{len(positions)} points"),
        (properties["corner_vertices"], f"{properties['corner_vertices']} corner vertices"),
        (properties["cap_vertices"], f"{properties['cap_vertices']} cap vertices"),
        (properties["generate_lighting_data"], "lighting vertex data"),
        (properties["texture_mode"] not in {None, 0}, f"texture mode {properties['texture_mode']}"),
    )
    unsupported = [reason for enabled, reason in settings if enabled]
    if unsupported:
        raise Hold(f"LineRenderer requires a verified adapter for {', '.join(unsupported)}")
    ancestor = node
    while ancestor is not None:
        if ancestor["scale"] != [1, 1, 1]:
            raise Hold("LineRenderer width with a scaled Transform requires verification in world space")
        ancestor = package.nodes.get(ancestor["parent"])
    if (not all(math.isfinite(co) for point in positions for co in point)
            or not math.isclose(positions[0][2], positions[1][2], abs_tol=1e-6)):
        raise Hold("LineRenderer segment does not lie in the local XY alignment plane")
    width, color = static_line_size_and_color(properties)
    start, end = positions
    dx, dy = end[0] - start[0], end[1] - start[1]
    distance = math.hypot(dx, dy)
    if distance <= 1e-6:
        raise Hold("LineRenderer segment has no usable length")
    if len(effect["materials"]) != 1 or "source" not in effect["materials"][0] or "error" in effect["materials"][0]:
        raise Hold("LineRenderer requires exactly one resolved source material")
    material_id = effect["materials"][0]["source"]["id"]
    if effect["materials"][0]["shader"] != "Unlit/Color":
        raise Hold("LineRenderer requires a verified opaque Unlit/Color shader")
    source_material = package.graph.resolve(package.graph.get(reader).m_Materials[0], "Material")
    package.material(source_material)
    material = package.materials[material_id]
    if material["approximation"] or material["base"] or material["tint"][3] != 1:
        raise Hold("LineRenderer material uses texture, transparency, or a shader approximation")

    # Unity's local Transform-Z alignment uses the perpendicular to the segment in its XY plane.
    sx, sy = -dy * width / (2 * distance), dx * width / (2 * distance)
    a, b = start, end
    points = [[a[0] - sx, a[1] - sy, a[2]], [b[0] - sx, b[1] - sy, b[2]],
              [b[0] + sx, b[1] + sy, b[2]], [a[0] + sx, a[1] + sy, a[2]]]
    uid = effect["source"]["id"]
    mesh_id = f"{uid}-line"
    package.meshes[mesh_id] = {
        "id": mesh_id, "name": node["name"], "vertices": points, "faces": [[0, 1, 2], [0, 2, 3]],
        "slots": [0, 0], "submeshes": 1, "normals": None, "colors": [color] * 4, "tangents": None, "blend_shapes": [],
        "uvs": {"UV0": [[0, 0], [1, 0], [1, 1], [0, 1]]},
    }
    node["renderers"].append({
        "id": uid, "mesh": mesh_id, "materials": [material_id], "skin": None, "enabled": effect["initially_enabled"],
        "component_enabled": effect["renderer_enabled"],
        "blend_weights": [],
        "line": {"positions": positions, "width": width, "color": color},
    })


def capture_effect(package, game_object, reader, node, components, runtime_controlled):
    graph = package.graph
    kind = reader.type.name
    effect = {
        "source": graph.reference(reader), "game_object": graph.reference(game_object), "transform": node["id"],
        "initially_active": node["active"], "initially_enabled": False, "materials": [],
        "source_properties": {}, "reasons": [],
    }
    package.link(game_object, "effect_renderer", reader)
    try:
        raw = reader.parse_as_dict()
        effect["renderer_enabled"] = bool(raw["m_Enabled"])
        effect["initially_enabled"] = bool(effect["renderer_enabled"] and node["active"])
        source_material_slots(package, reader, effect)
        owner = graph.resolve(graph.get(reader).m_GameObject, "GameObject")
        if owner != game_object:
            raise Hold("Renderer points to a different GameObject")
        if kind == "ParticleSystemRenderer":
            properties = {
                "render_mode": raw.get("m_RenderMode"), "render_alignment": raw.get("m_RenderAlignment"),
                "min_screen_size": raw.get("m_MinParticleSize"), "max_screen_size": raw.get("m_MaxParticleSize"),
            }
            effect["source_properties"] = properties
            for name, field in (("mesh_distribution", "m_MeshDistribution"), ("sort_mode", "m_SortMode")):
                if field in raw:
                    properties[name] = raw[field]
            if "m_Pivot" in raw:
                properties["pivot"] = vector(raw["m_Pivot"], "xyz")
            properties["renderer_meshes"] = particle_mesh_slots(package, reader, raw, effect)
            systems = [comp for comp in components if comp.type.name == "ParticleSystem"]
            if len(systems) != 1 or graph.resolve(graph.get(systems[0]).m_GameObject, "GameObject") != game_object:
                raise Hold("Renderer has no unique ParticleSystem on the same GameObject")
            source = systems[0]
            package.link(reader, "particle_system", source)
            properties.update(particle_properties(source, package))
            modules = ", ".join(properties["enabled_modules"])
            raise Hold(f"ParticleSystemRenderer requires Unity simulation for ParticleSystem PathID {source.path_id}: "
                       "runtime seed, emitter poses, particle birth times, and sampled position, remaining lifetime, "
                       f"size and color per particle (enabled source modules: {modules or 'none'})")
        if kind == "TrailRenderer":
            # The local frame in the bundle is evidence, not the emitter's time series.
            effect["source_emitter"] = {
                "transform": package.refs[node["id"]],
                "parent_transform": package.refs.get(node["parent"]),
                "position": node["position"], "rotation_xyzw": node["rotation"], "scale": node["scale"],
            }
            settings = {name: raw[key] for name, key in (
                ("sorting_layer_id", "m_SortingLayerID"), ("sorting_order", "m_SortingOrder"),
                ("render_priority", "m_RendererPriority"), ("cast_shadows_mode", "m_CastShadows"),
                ("receive_shadows", "m_ReceiveShadows"),
            ) if key in raw}
            parameters = raw.get("m_Parameters") or {}
            if "shadowBias" in parameters:
                settings["shadow_bias"] = parameters["shadowBias"]
            effect["source_renderer_settings"] = settings
        properties = line_parameters(raw)
        effect["source_properties"] = properties
        if kind == "TrailRenderer":
            properties.update(lifetime=raw.get("m_Time"), emitting=raw.get("m_Emitting"),
                              min_vertex_distance=raw.get("m_MinVertexDistance"), autodestruct=raw.get("m_Autodestruct"))
            raise Hold("TrailRenderer requires Unity motion history: timestamped emitter poses and emitting state, "
                       "point birth times and positions, and baked width and color for those points as they age")
        properties.update(world_space=raw.get("m_UseWorldSpace"), loop=raw.get("m_Loop"),
                          positions=[vector(position, "xyz") for position in raw.get("m_Positions", [])])
        line_mesh(package, reader, node, effect, runtime_controlled)
    except Exception as exc:
        effect["reasons"].append(error_text(exc))
    effect["status"] = "HOLD" if effect["reasons"] else "SUPPORTED"
    return source_value(effect)
