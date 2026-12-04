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
WHITE = (1, 1, 1, 1)


def resolve_property(label, role, candidates, available):
    matches = [key for key in candidates if key in available]
    if not matches:
        return None
    first, *rest = matches
    if any(available[key] != available[first] for key in rest):
        raise Hold(f"Material {label!r} has conflicting {role} properties: {', '.join(matches)}")
    return first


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
    modes = ("_Mode", "_Surface", "_AlphaClip", "_SmoothnessTextureChannel")
    if keywords or any(combined.get(key, 0) for key in modes) or combined.get("_WorkflowMode", 1) != 1:
        reasons.append("Shader keywords or surface mode require review")
    if render_queue not in {None, -1, 2000}:
        reasons.append("Custom render queue requires review")
    extra = list(active.keys() - {texture_slot})
    if extra:
        reasons.append(f"Additional source slots: {', '.join(sorted(extra))}")
    if reasons and not preview:
        raise Hold(f"Material {label!r}: {reasons[0]}")

    emitter = None
    approximation = None
    if reasons:
        if texture_slot not in active:
            texture_slot = resolve_property(label, "base texture", BASE_TEXTURE, active)
        if color_slot not in colors:
            color_slot = resolve_property(label, "base color", BASE_COLOR, colors)
        if not texture_slot and not color_slot:
            raise Hold(f"Material {label!r} has no recognized base color or texture")
        unlit = False
        mapped = {texture_slot}
        approximation = {"reasons": reasons, "base_texture_slot": texture_slot, "color_property": color_slot}
        if not supported or "_EMISSION" in keywords:
            glow = resolve_property(label, "emission tint", EMISSION_COLOR, colors)
            if glow and any(colors[glow][:3]):
                strength = resolve_property(label, "emission strength", EMISSION_STRENGTH, combined)
                emission_slot = resolve_property(label, "emission texture", EMISSION_TEXTURE, active)
                emitter = {
                    "color": colors[glow], "strength": combined.get(strength, 1),
                    "texture": resolve_texture(emission_slot) if emission_slot else None,
                }
                approximation["emission"] = {"color_property": glow, "texture_slot": emission_slot,
                                              "strength_property": strength}
                mapped.add(emission_slot)
        approximation["unmapped_texture_slots"] = sorted(active.keys() - mapped)

    return {
        "id": material_id, "name": label, "shader": shader, "shader_id": shader_id, "unlit": unlit,
        "base": resolve_texture(texture_slot) if texture_slot in active else None,
        "tint": colors.get(color_slot, WHITE), "metallic": combined.get("_Metallic", 0),
        "roughness": 1 - combined.get("_Smoothness", combined.get("_Glossiness", 0.5)),
        "emission": emitter, "approximation": approximation,
        "original": {"floats": floats, "ints": ints, "colors": colors, "keywords": keywords,
                     "texture_slots": textures},
    }


def material_approximations(materials):
    return [
        {"material": item["name"], "shader": item["shader"], **item["approximation"]}
        for item in materials.values() if item["approximation"]
    ]
