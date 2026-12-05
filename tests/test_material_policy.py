import pytest

from gametoblend.common import Hold
from gametoblend.materials import WZ_CORE_WAR, WZ_CORE_WAR_PROPERTIES, plan_material


@pytest.mark.parametrize("shader", [WZ_CORE_WAR, WZ_CORE_WAR + "NoFog"])
@pytest.mark.parametrize("declarations", [None, {}, WZ_CORE_WAR_PROPERTIES | {"_StandaloneColor": 2}])
def test_wzcorewar_preview_rejects_unverified_property_schema(shader, declarations):
    def resolve(slot, usage="color"):
        pytest.fail(f"preview resolved {slot} as {usage} before checking the declarations")

    with pytest.raises(Hold, match="WzCoreWar(?:NoFog)? preview requires verified shader property declarations"):
        plan_material(
            "id", "candle-preview", shader, "shader-id",
            textures={
                slot: {"reference": {"id": slot}, "scale": [1, 1], "offset": [0, 0]}
                for slot in ("_MainTex", "_EmissionMap", "_EmissivieTexture")
            },
            floats={"_EmissiveIntensity": 2.0},
            ints={},
            colors={
                "_Color": [1, 0, 0, 1], "_StandaloneColor": [0, 1, 0, 1],
                "_EmissionColor": [1, 0, 0, 1], "_EmisColor": [0, 1, 0, 1],
            },
            keywords=["_EMISSION"],
            render_queue=-1,
            preview=True,
            resolve_texture=resolve,
            shader_properties=declarations,
        )


@pytest.mark.parametrize("property_value", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_material_scalar_is_held_before_publication(property_value):
    def resolve(slot, usage="color"):
        pytest.fail(f"resolved {slot} before validating material scalar evidence")

    with pytest.raises(Hold, match="Non-finite material scalar '_Glossiness'"):
        plan_material(
            "id", "surface", "Standard", "shader-id",
            textures={"_MainTex": {"reference": [0, "1"], "scale": [1, 1], "offset": [0, 0]}},
            floats={"_Glossiness": property_value}, ints={}, colors={}, keywords=[],
            render_queue=-1, preview=True, resolve_texture=resolve,
        )


@pytest.mark.parametrize("field", ["color", "scale", "offset"])
def test_nonfinite_material_vectors_are_held_before_publication(field):
    def resolve(slot, usage="color"):
        pytest.fail(f"resolved {slot} before validating material vector evidence")

    colors = {"_Color": [1, 0, 0, float("inf")]} if field == "color" else {}
    slot = {"reference": [0, "1"], "scale": [1, 1], "offset": [0, 0]}
    if field != "color":
        slot[field][0] = float("nan")
    with pytest.raises(Hold, match=f"Non-finite material {field}"):
        plan_material(
            "id", "surface", "Standard", "shader-id",
            textures={"_MainTex": slot}, floats={}, ints={}, colors=colors,
            keywords=[], render_queue=-1, preview=True, resolve_texture=resolve,
        )
