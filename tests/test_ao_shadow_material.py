import pytest

from gametoblend.analyzer import analyze
from gametoblend.materials import plan_material
from gametoblend.unity import extract
from tests.fixture import make_fixture


AO_SHADOW = "Custom/AO shadow"


@pytest.mark.parametrize("preview", [False, True])
def test_procedural_ao_shadow_is_held_in_both_modes(tmp_path, preview):
    source = make_fixture(tmp_path / "source", shader_name=AO_SHADOW)
    stage = tmp_path / "stage"
    stage.mkdir()
    asset, = extract(
        source, stage, analyze(source)[2]["files"], only="Survey Beacon", material_preview=preview,
    )["entries"]
    assert asset["status"] == "HOLD", asset
    assert "spec" not in asset
    assert any(
        "Custom/AO shadow" in reason and "sphere" in reason and "transparent compositing" in reason
        for reason in asset["reasons"]
    ), asset["reasons"]


def test_shadow_gate_does_not_apply_to_an_unrelated_surface():
    item = plan_material(
        "i", "color swatch", "Custom/Surface", "shader",
        textures={}, ints={}, floats={}, colors={"_Color": [.2, .3, .4, 1]}, keywords=[],
        render_queue=-1, preview=True, resolve_texture=lambda *args: pytest.fail("no texture"),
    )
    assert item["tint"] == [.2, .3, .4, 1]
    assert item["approximation"]["color_property"] == "_Color"
