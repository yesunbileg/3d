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
