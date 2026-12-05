"""Regression: source RGB and data alpha must be sampled independently."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess

from PIL import Image
import pytest

from gametoblend.pipeline import run
from tests import fixture


RGB = (181, 42, 213)


@pytest.mark.parametrize("variant", ["opaque", "cutout", "smoothness"])
def test_albedo_rgb_and_alpha_survive_reopened_blend(tmp_path, monkeypatch, required_blender, variant):
    serialize = fixture.serialize

    def independent_source_channels(objects, *args, **kwargs):
        objects = deepcopy(objects)
        if 41 in objects:
            mat = objects[41][1]
            properties = mat["m_SavedProperties"]
            properties["m_Colors"][0][1].update(r=1, g=1, b=1, a=1)
            if variant == "smoothness":
                mat["m_ValidKeywords"] = ["_SMOOTHNESS_TEXTURE_ALBEDO_CHANNEL_A"]
                properties["m_Floats"].append(("_GlossMapScale", .6))
        if 100 in objects:
            tex = objects[100][1]
            if "m_TextureFormat" in tex:
                payload = bytes(channel for _ in range(32) for x in range(32)
                                for channel in (*RGB, 255 if x < 16 else 0))
                tex.update({"image data": payload, "m_CompleteImageSize": len(payload),
                            "m_StreamData": {"offset": 0, "size": 0, "path": ""}})
        return serialize(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "serialize", independent_source_channels)
    source = fixture.make_fixture(tmp_path / "input", cutout=variant == "cutout")
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original synthetic albedo channel fixture", only="Survey Beacon",
                         material_preview=variant != "opaque")
    asset, = index["entries"]
    assert asset["status"] == ("READY" if variant == "opaque" else "PREVIEW"), asset

    script = Path(__file__).with_name("albedo_channels_render.py")
    result = subprocess.run(
        [str(required_blender), "-b", "--factory-startup", "--disable-autoexec", "-t", "1",
         "--python-exit-code", "73", "--python", str(script), "--",
         str(library / asset["file"]), str(tmp_path), variant],
        env={**os.environ, "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "cache"),
             "XDG_CONFIG_HOME": str(tmp_path / "config")},
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]

    def pixels(name):
        with Image.open(tmp_path / name) as image:
            return [image.convert("RGB").getpixel(point) for point in ((16, 32), (48, 32))]

    left, right = pixels("albedo.png")
    assert left == right
    assert left == pytest.approx(RGB, abs=1)
    metrics = json.loads((tmp_path / "material.json").read_text())
    assert metrics == {"alpha_mode": "CHANNEL_PACKED", "color_space": "sRGB",
                       "alpha_linked": variant != "opaque"}
    if variant == "cutout":
        assert pixels("data.png") == [(255,) * 3, (0,) * 3]
    if variant == "smoothness":
        a, b = pixels("data.png")
        assert a == pytest.approx((170,) * 3, abs=1)  # linear 1 - .6 * 1 -> sRGB
        assert b == (255,) * 3                      # linear 1 - .6 * 0


@pytest.mark.parametrize("shader_name", ["Standard", "Universal Render Pipeline/Lit"])
@pytest.mark.parametrize("shared_map", [True, False], ids=["shared-map", "separate-map"])
def test_emission_rgb_is_independent_of_alpha(tmp_path, monkeypatch, required_blender, shader_name, shared_map):
    serialize = fixture.serialize
    payload = bytes(channel for _ in range(32) for x in range(32)
                    for channel in (*RGB, (0, 128, 255)[min(x // 11, 2)]))

    def emission_source(objects, *args, **kwargs):
        objects = deepcopy(objects)
        if 41 in objects:
            panel = objects[41][1]
            panel["m_ValidKeywords"] = ["_EMISSION"]
            props = panel["m_SavedProperties"]
            base = props["m_TexEnvs"][0][1]
            if shader_name != "Standard":
                props["m_TexEnvs"][0] = ("_BaseMap", base)
                props["m_Colors"][0] = ("_BaseColor", props["m_Colors"][0][1])
            props["m_Colors"].append(("_EmissionColor", dict(r=1, g=1, b=1, a=1)))
            emission = base if shared_map else base | {"m_Texture": fixture.ptr(104, 1)}
            props["m_TexEnvs"].append(("_EmissionMap", deepcopy(emission)))
        if 100 in objects:
            if not shared_map:
                objects[104] = ("Texture2D", objects[100][1] | {"m_Name": "Separate Emission"})
            texture = objects[100 if shared_map else 104][1]
            texture.update({"image data": payload, "m_CompleteImageSize": len(payload),
                            "m_StreamData": {"offset": 0, "size": 0, "path": ""}})
        return serialize(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "serialize", emission_source)
    source = fixture.make_fixture(tmp_path / "input", shader_name=shader_name)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db",
                         "Original synthetic emission channel fixture", only="Survey Beacon",
                         material_preview=True)
    asset, = index["entries"]
    assert asset["status"] == "PREVIEW", asset
    for mode in ("reopen", "append"):
        directory = tmp_path / mode
        directory.mkdir()
        result = subprocess.run(
            [str(required_blender), "-b", "--factory-startup", "--disable-autoexec", "-t", "1",
             "--python-exit-code", "73", "--python", str(Path(__file__).with_name("albedo_channels_render.py")),
             "--", str(library / asset["file"]), str(directory), "emission", mode],
            env={**os.environ, "HOME": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / "cache"),
                 "XDG_CONFIG_HOME": str(tmp_path / "config")},
            capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
        with Image.open(directory / "emission.png") as rendered:
            rgb = rendered.convert("RGB")
            samples = [rgb.getpixel((x, 32)) for x in (10, 32, 54)]
        assert samples == [pytest.approx(RGB, abs=1)] * 3, (shader_name, mode, samples)
        with Image.open(directory / "emission-source.png") as packed:
            assert packed.size == (32, 32) and packed.mode == "RGBA"
            assert packed.tobytes() == payload, (shader_name, mode)
        metrics = json.loads((directory / "material.json").read_text())
        assert metrics == {"alpha_mode": "CHANNEL_PACKED", "color_space": "sRGB", "alpha_linked": False}
