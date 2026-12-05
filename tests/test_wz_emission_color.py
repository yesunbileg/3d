"""Keep the compiled Wz emission RGB preview independent of source alpha."""

from copy import deepcopy

from PIL import Image

from gametoblend.analyzer import analyze
from gametoblend.common import read
from gametoblend.materials import WZ_CORE_WAR, plan_material
from gametoblend.unity import extract
from tests import fixture


def test_wz_emission_preserves_rgba_srgb_and_has_own_image_identity(tmp_path, monkeypatch):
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
                    # Both roles use the same RGBA source but must not share
                    # the same Blender image alpha policy.
                    texture["m_Texture"] = fixture.ptr(104, 1)
            objects[41] = (kind, material)
        return original_serialize(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "serialize", asymmetric)
    source = fixture.make_fixture(tmp_path / "input", shader_name=WZ_CORE_WAR)
    stage = tmp_path / "stage"
    stage.mkdir()
    entry, = extract(
        source, stage, analyze(source)[2]["files"], only="Survey Beacon", material_preview=True,
    )["entries"]
    spec = read(stage / entry["spec"])
    panel, = [mat for mat in spec["materials"].values() if mat["name"] == "Panel Finish"]
    base = panel["base"]["image"]
    emission = panel["emission"]["texture"]["image"]
    assert emission == f"{base}-packed"
    assert panel["approximation"]["emission"]["preview_texture_alpha"] == "not_sampled"
    assert spec["images"][base]["alpha_mode"] == "STRAIGHT"
    assert spec["images"][emission]["alpha_mode"] == "CHANNEL_PACKED"
    assert spec["images"][base]["color_space"] == spec["images"][emission]["color_space"] == 1
    assert spec["images"][base]["sha256"] == spec["images"][emission]["sha256"]
    with Image.open(stage / spec["images"][emission]["path"]) as decoded:
        assert decoded.mode == "RGBA"
        assert {decoded.getpixel((x, y)) for x in (8, 24) for y in (8, 24)} == set(colors)
    source_ids = {
        edge["to"] for edge in spec["edges"]
        if edge["link"] in {"_MainTex", "_EmissivieTexture"} and edge["from"] == panel["id"]
    }
    assert source_ids == {base}
    assert spec["dependencies"][base]["path_id"] == "104"


def test_standard_emission_keeps_its_existing_color_role():
    texture = {"reference": ["0", "1"], "scale": [1, 1], "offset": [0, 0]}
    bindings = []

    def resolve(slot, role="color"):
        bindings.append((slot, role))
        return {"image": slot, "scale": [1, 1], "offset": [0, 0]}

    plan_material(
        "material", "Standard surface", "Standard", "shader",
        textures={"_MainTex": texture, "_EmissionMap": texture},
        floats={}, ints={}, colors={"_EmissionColor": (1, 1, 1, 1)},
        keywords=["_EMISSION"], render_queue=-1, preview=True, resolve_texture=resolve,
    )
    assert bindings == [("_EmissionMap", "color"), ("_MainTex", "color")]
