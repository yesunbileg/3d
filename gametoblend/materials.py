"""Map Unity material properties to Blender with source slot evidence."""
from .common import Hold


SHADERS = {
    "Standard": ("_MainTex", "_Color", False),
    "Universal Render Pipeline/Lit": ("_BaseMap", "_BaseColor", False),
    "Unlit/Texture": ("_MainTex", "_Color", True),
    "Unlit/Color": ("_MainTex", "_Color", True),
    "Universal Render Pipeline/Unlit": ("_BaseMap", "_BaseColor", True),
}
BASE_TEXTURE = ("_BaseMap", "_MainTex", "_BaseColorMap", "_Base_Texture", "_Albedo_Map", "_MainTexture", "_Texture")
BASE_COLOR = ("_BaseColor", "_Color", "_Color_Tint", "_ColorTint", "_BaseColour")
EMISSION_TEXTURE = ("_EmissionMap", "_Emission_Texture", "_Emission_Map")
EMISSION_COLOR = ("_EmissionColor", "_Emission_Color", "_Emission_Color_Tint")
EMISSION_STRENGTH = ("_EmissionIntensity", "_Emission_Intensity", "_EmissionStrength", "_Emission_Strength")
NORMAL_TEXTURE = ("_BumpMap", "_NormalMap", "_Normal_Texture", "_Normal_Map")
PBR_VARIANTS = {
    "Standard": ("_METALLICGLOSSMAP", "_Glossiness", "_GlossMapScale"),
    "Universal Render Pipeline/Lit": ("_METALLICSPECGLOSSMAP", "_Smoothness", "_Smoothness"),
}
ALBEDO_ALPHA_KEYWORD = "_SMOOTHNESS_TEXTURE_ALBEDO_CHANNEL_A"
URP_LIT = "Universal Render Pipeline/Lit"
WHITE = (1, 1, 1, 1)


def resolve_property(label, role, candidates, available):
    matches = [key for key in candidates if key in available]
    if not matches:
        return None
    first, *rest = matches
    if any(available[key] != available[first] for key in rest):
        raise Hold(f"Material {label!r} has conflicting {role} properties: {', '.join(matches)}")
    return first


def map_pbr(shader, active, properties, keywords, base, resolve_texture):
    """Follow the channel layout of the recognized Unity metallic shader variant."""
    if shader not in PBR_VARIANTS:
        return None, None
    if shader == URP_LIT and (properties.get("_WorkflowMode", 1) != 1 or "_SPECULAR_SETUP" in keywords):
        return None, None
    map_keyword, _, strength_property = PBR_VARIANTS[shader]
    metallic = None
    if map_keyword in keywords and "_MetallicGlossMap" in active:
        metallic = resolve_texture("_MetallicGlossMap", "packed")
    alpha_source = "base" if ALBEDO_ALPHA_KEYWORD in keywords else "metallic"
    binding = base if alpha_source == "base" else metallic
    if binding is None or not binding.get("alpha_from_input", True):
        return metallic, None
    # Unity samples the alpha independently from the color channels.
    scale_default = 0.5 if shader == URP_LIT else 1.0
    return metallic, {"source": alpha_source, "scale": properties.get(strength_property, scale_default),
                      "scale_property": strength_property}


def plan_material(
    material_id, label, shader, shader_id, *, textures, floats, ints, colors, keywords,
    render_queue, preview, resolve_texture,
):
    supported = shader in SHADERS
    texture_slot, color_slot, unlit = SHADERS.get(shader, (None, None, False))
    active = {key: slot for key, slot in textures.items() if slot["reference"] is not None}
    combined = floats | ints
    reasons = []
    if not supported:
        reasons.append(f"Unsupported shader {shader!r}")
    modes = ("_Surface", "_AlphaClip", "_SmoothnessTextureChannel")
    if shader != URP_LIT:
        modes += ("_Mode",)
    if (keywords or any(combined.get(key, 0) for key in modes)
            or shader == URP_LIT and combined.get("_WorkflowMode", 1) != 1):
        reasons.append("Shader keywords or surface mode require review")
    if render_queue not in {None, -1, 2000}:
        reasons.append("Custom render queue requires review")
    # URP keeps the old _MainTex serialized as a hidden compatibility property.
    obsolete = {"_MainTex"} & active.keys() if shader == URP_LIT else set()
    extra = active.keys() - {texture_slot} - obsolete
    if extra:
        reasons.append(f"Additional source slots: {', '.join(sorted(extra))}")
    if reasons and not preview:
        raise Hold(f"Material {label!r}: {reasons[0]}")

    emitter = normal = metallic_map = smoothness_map = None
    approximation = None

    def pbr_texture(slot, usage="color"):
        binding = resolve_texture(slot, usage) if usage != "color" else resolve_texture(slot)
        if binding and shader in PBR_VARIANTS:
            # The Standard and URP Lit shaders sample these maps using the base-map UV transform.
            uv = textures.get(SHADERS[shader][0], {"scale": [1, 1], "offset": [0, 0]})
            binding = binding | {"scale": uv["scale"], "offset": uv["offset"]}
        return binding

    if reasons:
        if not supported:
            texture_slot = resolve_property(label, "base texture", BASE_TEXTURE, active)
            color_slot = resolve_property(label, "base color", BASE_COLOR, colors)
            if not texture_slot and not color_slot:
                raise Hold(f"Material {label!r} has no recognized base color or texture")
        unlit = False
        mapped = {texture_slot}
        approximation = {"reasons": reasons, "base_texture_slot": texture_slot if texture_slot in active else None,
                         "color_property": color_slot if color_slot in colors else None}
        if obsolete:
            approximation["ignored_obsolete_slots"] = sorted(obsolete)
        if not supported or "_EMISSION" in keywords:
            glow = resolve_property(label, "emission tint", EMISSION_COLOR, colors)
            if glow and any(colors[glow][:3]):
                strength = resolve_property(label, "emission strength", EMISSION_STRENGTH, combined)
                emission_slot = resolve_property(label, "emission texture", EMISSION_TEXTURE, active)
                emitter = {
                    "color": colors[glow], "strength": combined.get(strength, 1),
                    "texture": pbr_texture(emission_slot) if emission_slot else None,
                }
                approximation["emission"] = {"color_property": glow, "texture_slot": emission_slot,
                                              "strength_property": strength}
                mapped.add(emission_slot)
        normal_slot = None
        if shader in PBR_VARIANTS and "_NORMALMAP" in keywords and "_BumpMap" in active:
            normal_slot = "_BumpMap"
        elif not supported:
            normal_slot = resolve_property(label, "normal texture", NORMAL_TEXTURE, active)
        if normal_slot:
            binding = pbr_texture(normal_slot, "normal")
            if binding:
                strength = combined.get("_BumpScale", combined.get("_NormalScale", 1.0))
                normal = {"texture": binding, "strength": strength}
                approximation["normal"] = {"texture_slot": normal_slot, "strength": strength,
                                           "flip_green": binding["flip_green"]}
                mapped.add(normal_slot)
            else:
                reasons.append("Normal texture lacks verified authored tangent-space encoding")

    base = resolve_texture(texture_slot) if texture_slot in active else None
    if approximation:
        metallic_map, smoothness_map = map_pbr(shader, active, combined, keywords, base, pbr_texture)
        if metallic_map:
            mapped.add("_MetallicGlossMap")
            approximation["metallic"] = {"texture_slot": "_MetallicGlossMap", "channel": "red"}
        if smoothness_map:
            approximation["roughness"] = {
                "texture_slot": texture_slot if smoothness_map["source"] == "base" else "_MetallicGlossMap",
                "channel": "alpha", "scale_property": smoothness_map["scale_property"],
                "scale": smoothness_map["scale"],
            }
        approximation["unmapped_texture_slots"] = sorted(active.keys() - mapped - obsolete)

    if shader in PBR_VARIANTS:
        smoothness = combined.get(PBR_VARIANTS[shader][1], 0.5)
    else:
        smoothness = combined.get("_Smoothness", combined.get("_Glossiness", 0.5))
    return {
        "id": material_id, "name": label, "shader": shader, "shader_id": shader_id, "unlit": unlit,
        "base": base,
        "tint": colors.get(color_slot, WHITE), "metallic": combined.get("_Metallic", 0),
        "roughness": 1 - smoothness,
        "emission": emitter, "normal": normal, "metallic_map": metallic_map, "smoothness_map": smoothness_map,
        "approximation": approximation,
        "original": {"floats": floats, "ints": ints, "colors": colors, "keywords": keywords,
                     "texture_slots": textures},
    }


def material_approximations(materials):
    return [
        {"material": item["name"], "shader": item["shader"], **item["approximation"]}
        for item in materials.values() if item["approximation"]
    ]
