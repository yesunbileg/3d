"""Source-authored UnityFS assets measured in real Blender after export."""
from copy import deepcopy
from pathlib import Path
import struct
import subprocess

import pytest
from UnityPy.enums import TextureFormat

from gametoblend.learning import METHODS
from gametoblend.pipeline import run
from tests import fixture
from tests.test_packed_animation import packed_fixture
from tests.test_pipeline import read_saved_blend


NOTE = "Original synthetic UnityFS textures and animation authored for the fidelity audit"


@pytest.mark.parametrize(("texture_format", "layout", "bottom", "top", "divisor", "streamed"), [
    (TextureFormat.RGBAHalf, "<4e", (1.25, .5, -.25, 1), (3, .125, .75, 1), 1, False),
    (TextureFormat.RGBAFloat, "<4f", (1.25, .50006103515625, -.25, 0),
     (3.000244140625, .125, .75, .75), 1, False),
    (TextureFormat.RGBA64, "<4H", (32768, 100, 65534, 0),
     (32769, 101, 65535, 32770), 65535, False),
    (TextureFormat.RGBA64, "<4H", (32768, 100, 65534, 0),
     (32769, 101, 65535, 32770), 65535, True),
], ids=["rgba-half", "rgba-float", "rgba64", "rgba64-streamed"])
def test_texture_precision_after_reopen(tmp_path, monkeypatch, required_blender, texture_format,
                                       layout, bottom, top, divisor, streamed):
    serialize, bundle = fixture.serialize, fixture.bundle
    stream_payload = None

    def add_stream(files, *args, **kwargs):
        if streamed:
            original, flags = files[fixture.RES]
            assert stream_payload is not None
            files = files | {fixture.RES: (original + stream_payload, flags)}
        return bundle(files, *args, **kwargs)

    def replace_texture(objects, *args, **kwargs):
        nonlocal stream_payload
        if 100 in objects:
            objects = deepcopy(objects)
            texture = objects[100][1]
            half_image = texture["m_Width"] * texture["m_Height"] // 2
            data = b"".join(struct.pack(layout, *pixel) * half_image for pixel in (bottom, top))
            texture.update({"m_TextureFormat": int(texture_format), "m_CompleteImageSize": len(data),
                            "image data": data})
            if streamed:
                stream_payload = data
                texture["image data"] = b""
                texture["m_StreamData"] = {"offset": len(fixture.tone()) + half_image * 2 * 4,
                                           "size": len(data), "path": fixture.RES}
        return serialize(objects, *args, **kwargs)

    monkeypatch.setattr(fixture, "bundle", add_stream)
    monkeypatch.setattr(fixture, "serialize", replace_texture)
    source = fixture.make_fixture(tmp_path / "input", hdr=True)
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE, only="Survey Beacon")
    asset, = index["entries"]
    assert asset["status"] == "READY", (texture_format.name, asset.get("reasons"))
    probe = read_saved_blend(tmp_path, library / asset["file"])
    assert probe["image_packed"] and Path(probe["image_path"]).suffix == ".exr"
    for pixel, authored in zip(probe["hdr_pixels"], (bottom, top), strict=True):
        assert pixel == pytest.approx([n / divisor for n in authored], abs=1e-7, rel=0), texture_format.name


@pytest.mark.parametrize("recipe", list(METHODS))
def test_rig_and_face_after_collection_append(tmp_path, required_blender, recipe):
    source = packed_fixture(tmp_path / "input")
    library, index = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                         only="Animated Calibration", recipe=recipe)
    asset, = index["entries"]
    assert asset["status"] == "READY", asset.get("reasons")
    assert {"bind_pose", "skin_weights", "blend_shape_playback", "source_skin_deformation"} <= set(asset["qa"])
    result = subprocess.run(
        [str(required_blender), "-b", "--factory-startup", "--disable-autoexec", "-t", "1",
         "--python-exit-code", "73", "--python", str(Path(__file__).with_name("probe_rig_face_append.py")),
         "--", str(library / asset["file"])],
        cwd=tmp_path, capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
