import pytest

from gametoblend.common import Hold
from gametoblend.materials import plan_material


TERRAIN = "Custom/Standalone/WzTerrain"
DECLARATIONS = {"_MainTex": 4, "_SecondTex": 4, "_StandaloneColor": 0}


def plan(*, preview=True, declarations=DECLARATIONS, include_tint=True, shader=TERRAIN):
    slots = {
        "_MainTex": {"reference": [0, "1"], "scale": [1, 1], "offset": [0, 0]},
        "_SecondTex": {"reference": [0, "2"], "scale": [3, 3], "offset": [1, 1]},
    }
    tint = [0.4528301954269409] * 3 + [1]

    def texture(slot, usage="color"):
        return {
            "image": slot + "-" + usage, "scale": slots[slot]["scale"], "offset": slots[slot]["offset"],
        }

    return plan_material(
        "id", "WzCoreWarDirt", shader, "shader-id",
        textures=slots, floats={"_Metallic": .8, "_Glossiness": .8}, ints={},
        colors={"_Color": [1, 1, 1, 1], **({"_StandaloneColor": tint} if include_tint else {})},
        keywords=["_SPECULAR_OFF"], render_queue=-1, preview=preview, resolve_texture=texture,
        shader_properties=declarations,
    )


def test_terrain_preview_uses_declared_albedo_and_retains_unmapped_layer():
    material = plan()
    approximation = material["approximation"]
    assert material["tint"] == [0.4528301954269409] * 3 + [1]
    assert material["base"]["image"] == "_MainTex-packed"
    assert approximation["base_texture_alpha"] == "not_sampled"
    assert material["metallic"] == 0 and material["roughness"] == .5
    assert material["emission"] is material["opacity"] is None
    assert approximation["color_property"] == "_StandaloneColor"
    assert approximation["unmapped_texture_slots"] == ["_SecondTex"]
    assert any("_SecondTex" in reason and "layer" in reason for reason in approximation["reasons"])
    assert material["retained_textures"]["_SecondTex"] == {
        "image": "_SecondTex-packed", "scale": [3, 3], "offset": [1, 1],
    }


@pytest.mark.parametrize("declarations,include_tint", [(None, True), (DECLARATIONS | {"_SecondTex": 2}, True),
                                                       (DECLARATIONS, False)])
def test_terrain_preview_holds_unverified_typed_slots_or_missing_tint(declarations, include_tint):
    with pytest.raises(Hold, match="WzTerrain preview requires"):
        plan(declarations=declarations, include_tint=include_tint)


def test_terrain_does_not_promote_strict_or_opt_in_unverified_sibling():
    with pytest.raises(Hold, match="Unsupported shader"):
        plan(preview=False)
    material = plan(shader=TERRAIN + "Night")
    assert material["tint"] == [1, 1, 1, 1]
    assert material["approximation"]["color_property"] == "_Color"


def test_compiled_terrain_serialized_shader_controls_preview(tmp_path, monkeypatch):
    from copy import deepcopy

    from gametoblend.analyzer import analyze
    from gametoblend.common import read
    from gametoblend.unity import extract
    from tests import fixture

    serialize = fixture.serialize

    def terrain_objects(objects, *args, **kwargs):
        objects = deepcopy(objects)
        if 40 in objects:
            _, shader = objects[40]
            shader["m_Name"] = shader["m_ParsedForm"]["m_Name"] = TERRAIN
            props = shader["m_ParsedForm"]["m_PropInfo"]["m_Props"]
            props[:] = [p for p in props if p["m_Name"] in {"_MainTex", "_StandaloneColor", "_EmissivieTexture"}]
            next(p for p in props if p["m_Name"] == "_EmissivieTexture")["m_Name"] = "_SecondTex"
            for i in (41, 42):
                _, mat = objects[i]
                saved = mat["m_SavedProperties"]
                if i == 42:
                    base = next(
                        item for item in objects[41][1]["m_SavedProperties"]["m_TexEnvs"] if item[0] == "_MainTex"
                    )
                    saved["m_TexEnvs"] = [item for item in saved["m_TexEnvs"] if item[0] != "_MainTex"]
                    saved["m_TexEnvs"].append(deepcopy(base))
                for j, (slot, value) in enumerate(saved["m_TexEnvs"]):
                    if slot == "_EmissivieTexture":
                        saved["m_TexEnvs"][j] = ("_SecondTex", value)
        return serialize(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "serialize", terrain_objects)
    source = fixture.make_fixture(tmp_path / "input", shader_name="Custom/Standalone/WzCoreWar")
    files = analyze(source)[2]["files"]
    for preview in (False, True):
        out = tmp_path / str(preview)
        out.mkdir()
        asset, = extract(source, out, files, only="Survey Beacon", material_preview=preview)["entries"]
        if not preview:
            assert asset["status"] == "HOLD"
            continue
        assert "spec" in asset, asset
        spec = read(out / asset["spec"])
        panel, = [p for p in spec["materials"].values() if p["name"] == "Panel Finish"]
        assert panel["approximation"]["color_property"] == "_StandaloneColor"
        assert panel["tint"] == [.375, .5, .625, 1]
        assert panel["emission"] is None
        assert panel["base"]["image"].endswith("-packed")
        assert spec["images"][panel["base"]["image"]]["alpha_mode"] == "CHANNEL_PACKED"
        assert panel["retained_textures"]["_SecondTex"]["scale"] == [2, 3]
        assert panel["retained_textures"]["_SecondTex"]["offset"] == [.125, .25]


def test_terrain_preview_rgb_survives_packing_reopen_and_an_alpha_zero_texel(tmp_path):
    import json
    import os
    from pathlib import Path
    import subprocess

    from PIL import Image

    from gametoblend.isolation import blender_executable

    executable = blender_executable()
    if executable is None:
        pytest.skip("Blender not installed")
    texture = Image.new("RGBA", (16, 16))
    for y in range(16):
        for x in range(16):
            texture.putpixel((x, y), (181, 42, 213, 255 if x < 8 else 0))
    texture.save(tmp_path / "asymmetric.png")
    material = plan()
    material["tint"] = (1, 1, 1, 1)  # Isolate RGB sampling from authored tint.
    (tmp_path / "material.json").write_text(json.dumps(material))
    script = Path(__file__).with_name("terrain_preview_render.py")
    run = subprocess.run(
        [str(executable), "-b", "--factory-startup", "--disable-autoexec",
         "-t", "1", "--python-exit-code", "73", "--python", str(script), "--", str(tmp_path)],
        env={**os.environ, "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "cache"),
             "XDG_CONFIG_HOME": str(tmp_path / "config")},
        capture_output=True, text=True, timeout=60,
    )
    assert run.returncode == 0, run.stdout[-3000:] + run.stderr[-1500:]
    with Image.open(tmp_path / "reopened.png") as image:
        opaque, zero_alpha = [image.convert("RGB").getpixel(point) for point in ((16, 32), (48, 32))]
    assert opaque == zero_alpha
    assert opaque == pytest.approx((181, 42, 213), abs=1)
    differences = json.loads((tmp_path / "validation.json").read_text())
    assert differences == {
        "alpha_instead_of_rgb": "Source base RGB texture or tint is disconnected",
        "unexpected_opacity": "RGB-only preview must not sample source base texture alpha",
        "dynamic_tint_factor": "Source base RGB texture or tint is disconnected",
        "unverified_secondary_connection": "Unmapped source texture '_SecondTex' must not imply a verified shader connection",
        "vector_instead_of_point_uv": "Source base UV transform changed",
        "unexpected_uv_rotation": "Source base UV transform changed",
    }
