"""Keep the compiled Wz base and emission RGB previews independent of source alpha."""

from copy import deepcopy

import pytest
from PIL import Image

from gametoblend.analyzer import analyze
from gametoblend.common import read
from gametoblend.materials import WZ_CORE_WAR, plan_material
from gametoblend.unity import extract
from tests import fixture


@pytest.mark.parametrize("shader", [WZ_CORE_WAR, WZ_CORE_WAR + "NoFog"])
def test_wz_base_and_emission_preserve_shared_rgba_srgb_without_sampling_alpha(tmp_path, monkeypatch, shader):
    original_serialize = fixture.serialize
    colors = (
        (242, 22, 45, 255), (55, 146, 165, 128),
        (85, 199, 37, 255), (181, 42, 213, 0),
    )

    def asymmetric(objects, *args, **kwargs):
        objects = dict(objects)
        if 104 in objects:
            kind, image = objects[104]
            pixels = bytes(
                channel
                for y in range(32)
                for x in range(32)
                for channel in colors[x // 16 + 2 * (y // 16)]
            )
            objects[104] = (kind, image | {"image data": pixels})
        if 41 in objects:
            kind, material = objects[41]
            material = deepcopy(material)
            for slot, texture in material["m_SavedProperties"]["m_TexEnvs"]:
                if slot == "_MainTex":
                    # Both RGB-only preview roles can share a packed image.
                    texture["m_Texture"] = fixture.ptr(104, 1)
            objects[41] = (kind, material)
        return original_serialize(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "serialize", asymmetric)
    source = fixture.make_fixture(tmp_path / "input", shader_name=shader)
    stage = tmp_path / "stage"
    stage.mkdir()
    entry, = extract(
        source, stage, analyze(source)[2]["files"], only="Survey Beacon", material_preview=True,
    )["entries"]
    spec = read(stage / entry["spec"])
    panel, = [mat for mat in spec["materials"].values() if mat["name"] == "Panel Finish"]
    base = panel["base"]["image"]
    emission = panel["emission"]["texture"]["image"]
    assert base == emission and base.endswith("-packed")
    assert panel["approximation"]["base_texture_alpha"] == "not_sampled"
    assert panel["opacity"] is None
    assert panel["tint"] == [.375, .5, .625, 1]
    assert panel["emission"]["strength"] == 1.75
    assert panel["approximation"]["emission"]["preview_texture_alpha"] == "not_sampled"
    assert spec["images"][emission]["alpha_mode"] == "CHANNEL_PACKED"
    assert spec["images"][base]["color_space"] == spec["images"][emission]["color_space"] == 1
    with Image.open(stage / spec["images"][emission]["path"]) as decoded:
        assert decoded.mode == "RGBA"
        assert {decoded.getpixel((x, y)) for x in (8, 24) for y in (8, 24)} == set(colors)
    source_ids = {
        edge["to"] for edge in spec["edges"]
        if edge["link"] in {"_MainTex", "_EmissivieTexture"} and edge["from"] == panel["id"]
    }
    assert source_ids == {base.removesuffix("-packed")}
    assert spec["dependencies"][base.removesuffix("-packed")]["path_id"] == "104"


@pytest.mark.parametrize(("slot", "usage"), [("_EmissionMap", "packed"), ("_Emission_Texture", "color")])
def test_standard_emission_uses_independent_rgb_only_for_its_authored_slot(slot, usage):
    texture = {"reference": ["0", "1"], "scale": [1, 1], "offset": [0, 0]}
    bindings = []

    def resolve(slot, role="color"):
        bindings.append((slot, role))
        return {"image": slot, "scale": [1, 1], "offset": [0, 0]}

    plan_material(
        "material", "Standard surface", "Standard", "shader",
        textures={"_MainTex": texture, slot: texture},
        floats={}, ints={}, colors={"_EmissionColor": (1, 1, 1, 1)},
        keywords=["_EMISSION"], render_queue=-1, preview=True, resolve_texture=resolve,
    )
    assert bindings == [(slot, usage), ("_MainTex", "packed")]
