"""Check high-precision source metadata, mip layout and fail-closed EXR writing."""
import struct
from types import SimpleNamespace

import pytest
from UnityPy.enums import BuildTarget, TextureFormat

from gametoblend.common import Hold
from gametoblend.textures import write_rgba_precision


def texture_and_reader(payload, *, width=2, height=2, count=1, **overrides):
    texture = SimpleNamespace(**({
        "m_TextureFormat": TextureFormat.RGBAFloat, "m_TextureDimension": 2, "m_ImageCount": 1,
        "m_ColorSpace": 0, "m_PlatformBlob": None, "m_MipsStripped": 0, "m_MipCount": count,
        "m_MipMap": None, "m_Width": width, "m_Height": height, "m_CompleteImageSize": len(payload),
        "get_image_data": lambda: payload,
    } | overrides))
    reader = SimpleNamespace(path_id=100, assets_file=SimpleNamespace(
        header=SimpleNamespace(endian="<"), target_platform=BuildTarget.StandaloneWindows64,
    ))
    return texture, reader


def test_float_exr_stores_first_mip_top_down_and_keeps_original_channel_words(tmp_path):
    # 3x2 base mip plus 1x1 second mip; each asymmetric row has distinct RGBA values.
    bottom = (3.000244140625, -.25, .50006103515625, 0)
    top = (8, .25, 2, .75)
    payload = struct.pack("<28f", *(bottom * 3 + top * 3 + (99,) * 4))
    texture, reader = texture_and_reader(payload, width=3, height=2, count=2)
    path = tmp_path / "packed.exr"
    write_rgba_precision(path, texture, reader)
    data = path.read_bytes()
    assert struct.unpack_from("<II", data) == (20000630, 2)
    # After the channel list the spec writes FLOAT channels in A/B/G/R order.
    expected = lambda row: tuple(row[i] for i in (3, 2, 1, 0) for _ in range(3))
    size = (8 + 12 * 4) * 2
    assert struct.unpack_from("<ii12f", data, len(data) - size) == (0, 48, *expected(top))
    assert struct.unpack_from("<ii12f", data, len(data) - size // 2) == (1, 48, *expected(bottom))


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"m_MipCount": 2}, "needs 80 bytes"),
    ({"m_CompleteImageSize": 65}, "reports 65 payload bytes"),
    ({"m_ColorSpace": 1}, "requires a linear"),
    ({"m_MipsStripped": 1}, "no stripped mips"),
    ({"m_PlatformBlob": [1]}, "unswizzled"),
])
def test_precision_rejects_unverified_metadata(tmp_path, overrides, reason):
    texture, reader = texture_and_reader(bytes(64), **overrides)
    with pytest.raises(Hold, match=f"RGBAFloat Texture2D PathID 100.*{reason}"):
        write_rgba_precision(tmp_path / "encoded.exr", texture, reader)
    assert not list(tmp_path.iterdir())


def test_nonfinite_float_never_replaces_existing_output(tmp_path):
    payload = struct.pack("<16f", float("nan"), *([1] * 15))
    texture, reader = texture_and_reader(payload)
    path = tmp_path / "encoded.exr"
    path.write_bytes(b"previous")
    with pytest.raises(Hold, match="non-finite value in source row 0"):
        write_rgba_precision(path, texture, reader)
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]
