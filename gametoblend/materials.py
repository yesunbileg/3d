"""Map Unity material properties to Blender with source slot evidence."""
import math

from .common import Hold, error_text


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
AO_SHADOW = "Custom/AO shadow"
WZ_CORE_WAR = "Custom/Standalone/WzCoreWar"
# Do not expand by prefix: blinking, layered and transparent variants
# require distinct source evidence and do not share this preview contract.
WZ_CORE_WAR_SHADERS = {WZ_CORE_WAR, WZ_CORE_WAR + "NoFog"}
WZ_CORE_WAR_PROPERTIES = {
    "_MainTex": 4, "_StandaloneColor": 0, "_EmissivieTexture": 4,
    "_EmisColor": 0, "_EmissiveIntensity": 3,
}
WZ_TERRAIN = "Custom/Standalone/WzTerrain"
WZ_TERRAIN_PROPERTIES = {"_MainTex": 4, "_SecondTex": 4, "_StandaloneColor": 0}
TYPED_PREVIEW_PROPERTIES = {
    **{name: WZ_CORE_WAR_PROPERTIES for name in WZ_CORE_WAR_SHADERS},
    WZ_TERRAIN: WZ_TERRAIN_PROPERTIES,
}


class UnsupportedAOShadow(Hold):
    """The exact serialized Custom/AO shadow pass cannot be mapped."""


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


def cutout_opacity(shader, properties, keywords, base, tint):
    standard = shader == "Standard" and properties.get("_Mode") == 1
    urp = shader == URP_LIT and properties.get("_AlphaClip") == 1 and properties.get("_Surface", 0) == 0
    if not (standard or urp) or "_ALPHATEST_ON" not in keywords:
        return None
    if {"_ALPHABLEND_ON", "_ALPHAPREMULTIPLY_ON", "_SURFACE_TYPE_TRANSPARENT"}.intersection(keywords):
        return None
    cutoff = properties.get("_Cutoff", 0.5)
    if not (0 <= cutoff <= 1 and 0 <= tint[3] <= 1):
        raise Hold("Source alpha cutoff or alpha tint is outside [0, 1]")
    gloss_uses_alpha = ALBEDO_ALPHA_KEYWORD in keywords or (urp and "_GLOSSINESS_FROM_BASE_ALPHA" in keywords)
    texture_alpha = base is not None and not gloss_uses_alpha
    if texture_alpha and not base.get("alpha_from_input", True):
        return None
    return {"cutoff": cutoff, "tint_alpha": tint[3], "texture_alpha": texture_alpha}


def plan_material(
    material_id, label, shader, shader_id, *, textures, floats, ints, colors, keywords,
    render_queue, preview, resolve_texture, shader_properties=None,
):
    # Python accepts NaN/Infinity even though they are not portable JSON
    # and cannot be faithful Blender material parameters. Reject before
    # resolving textures or marking the material as mapped.
    for key, value in floats.items():
        if not math.isfinite(value):
            raise Hold(f"Material {label!r}: Non-finite material scalar {key!r}")
    for key, channels in colors.items():
        if not all(math.isfinite(value) for value in channels):
            raise Hold(f"Material {label!r}: Non-finite material color {key!r}")
    for slot, binding in textures.items():
        for field in ("scale", "offset"):
            if not all(math.isfinite(value) for value in binding.get(field, ())):
                raise Hold(f"Material {label!r}: Non-finite material {field} for texture {slot!r}")
    if shader == AO_SHADOW:
        # The source pass blends procedural sphere AO against the scene;
        # a serialized legacy _Color is not an authored surface color.
        raise UnsupportedAOShadow(
            f"Material {label!r}: Unsupported shader {shader!r}; sphere-driven ambient occlusion "
            "and transparent compositing require Unity runtime verification"
        )
    supported = shader in SHADERS
    texture_slot, color_slot, unlit = SHADERS.get(shader, (None, None, False))
    declarations = TYPED_PREVIEW_PROPERTIES.get(shader)
    typed_preview = declarations is not None and declarations.items() <= (shader_properties or {}).items()
    wz_core_war = typed_preview and shader in WZ_CORE_WAR_SHADERS
    wz_terrain = typed_preview and shader == WZ_TERRAIN
    active = {key: slot for key, slot in textures.items() if slot["reference"] is not None}
    if preview and declarations is not None and not typed_preview:
        # Saved materials can contain stale slots from a previous shader.
        raise Hold(f"Material {label!r}: {shader.rsplit('/', 1)[-1]} preview requires verified shader property declarations")
    if typed_preview:
        texture_slot, color_slot = "_MainTex", "_StandaloneColor"
    if preview and wz_terrain and (texture_slot not in active or color_slot not in colors):
        raise Hold(f"Material {label!r}: WzTerrain preview requires saved _MainTex and _StandaloneColor")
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
            if not typed_preview:
                texture_slot = resolve_property(label, "base texture", BASE_TEXTURE, active)
                color_slot = resolve_property(label, "base color", BASE_COLOR, colors)
            if texture_slot not in active and color_slot not in colors:
                raise Hold(f"Material {label!r} has no recognized base color or texture")
        unlit = False
        mapped = {texture_slot}
        approximation = {"reasons": reasons, "base_texture_slot": texture_slot if texture_slot in active else None,
                         "color_property": color_slot if color_slot in colors else None}
        if obsolete:
            approximation["ignored_obsolete_slots"] = sorted(obsolete)
        if wz_terrain and "_SecondTex" in active:
            reasons.append("WzTerrain _SecondTex layer blending and UV selection are unverified")
        if not wz_terrain and ((not supported and not wz_core_war) or "_EMISSION" in keywords):
            glow = resolve_property(label, "emission tint", ("_EmisColor",) if wz_core_war else EMISSION_COLOR, colors)
            if glow and any(colors[glow][:3]):
                strength = resolve_property(label, "emission strength",
                                            ("_EmissiveIntensity",) if wz_core_war else EMISSION_STRENGTH, combined)
                emission_slot = resolve_property(label, "emission texture",
                                                 ("_EmissivieTexture",) if wz_core_war else EMISSION_TEXTURE, active)
                if wz_core_war and (not strength or not emission_slot):
                    reasons.append("WzCoreWar emission requires the saved intensity and texture")
                else:
                    # In this RGB preview, alpha is not connected. Keep it from
                    # dimming the sampled color via Blender's straight-alpha handling.
                    # The packed image variant preserves source bytes and color space.
                    rgb_only = wz_core_war or (shader in PBR_VARIANTS and emission_slot == "_EmissionMap")
                    usage = "packed" if rgb_only else "color"
                    emitter = {
                        "color": colors[glow], "strength": combined.get(strength, 1),
                        "texture": pbr_texture(emission_slot, usage) if emission_slot else None,
                    }
                    approximation["emission"] = {"color_property": glow, "texture_slot": emission_slot,
                                                  "strength_property": strength}
                    if rgb_only:
                        approximation["emission"]["preview_texture_alpha"] = "not_sampled"
                    mapped.add(emission_slot)
        normal_slot = None
        if shader in PBR_VARIANTS and "_NORMALMAP" in keywords and "_BumpMap" in active:
            normal_slot = "_BumpMap"
        elif not supported and not typed_preview:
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

    # Unity samples albedo RGB independently of alpha for the mapped
    # shaders. Blender's straight-alpha sampling can destroy RGB beneath
    # zero alpha, including when the same alpha is used for a data channel.
    # Use the byte-preserving, channel-independent variant; cutout and
    # smoothness may still read its original Alpha output explicitly.
    rgb_only_wz_preview = wz_core_war or wz_terrain
    if texture_slot in active:
        base = (resolve_texture(texture_slot, "packed") if supported or rgb_only_wz_preview
                else resolve_texture(texture_slot))
    else:
        base = None
    if approximation and rgb_only_wz_preview and base:
        approximation["base_texture_alpha"] = "not_sampled"
    tint = colors.get(color_slot, WHITE)
    opacity = cutout_opacity(shader, combined, keywords, base, tint)
    if approximation:
        if opacity:
            approximation["opacity"] = {"mode": "cutout", "cutoff": opacity["cutoff"],
                                        "texture_slot": texture_slot if opacity["texture_alpha"] else None,
                                        "color_property": color_slot if color_slot in colors else None}
        elif (tint[3] != 1 or any("ALPHA" in key or "TRANSPARENT" in key for key in keywords)
              or any(combined.get(key, 0) for key in ("_Mode", "_AlphaClip", "_Surface"))
              or render_queue is not None and render_queue >= 2450):
            reasons.append("Source opacity mode is outside the verified cutout mapping")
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

    retained = {}
    if approximation:
        failures = {}
        for slot in sorted(active.keys() - mapped):
            try:
                binding = resolve_texture(slot, "packed")
                if not binding:
                    raise Hold("No verified decoded image")
                retained[slot] = binding
            except Exception as exc:
                failures[slot] = error_text(exc)
        approximation["retained_texture_slots"] = sorted(retained)
        approximation["unretained_texture_slots"] = failures

    if typed_preview:
        # These shaders do not declare the saved Standard material scalars.
        smoothness = 0.5
    elif shader in PBR_VARIANTS:
        smoothness = combined.get(PBR_VARIANTS[shader][1], 0.5)
    else:
        smoothness = combined.get("_Smoothness", combined.get("_Glossiness", 0.5))
    return {
        "id": material_id, "name": label, "shader": shader, "shader_id": shader_id, "unlit": unlit,
        "base": base,
        "tint": tint, "metallic": 0 if typed_preview else combined.get("_Metallic", 0),
        "roughness": 1 - smoothness,
        "emission": emitter, "normal": normal, "metallic_map": metallic_map, "smoothness_map": smoothness_map,
        "opacity": opacity,
        "approximation": approximation, "retained_textures": retained,
        "original": {"floats": floats, "ints": ints, "colors": colors, "keywords": keywords,
                     "texture_slots": textures, "render_queue": render_queue},
    }


def material_approximations(materials):
    return [
        {"material": item["name"], "shader": item["shader"], **item["approximation"]}
        for item in materials.values() if item["approximation"]
    ]
