import struct

import pytest

from gametoblend.texture_rgba64 import decode_rgba64_row


def test_rgba64_preserves_every_u16_value_and_little_endian_channel_order():
    # A full ramp includes the adjacent 32768/32769 values and every alpha code.
    values = range(65536)
    source = struct.pack("<65536H", *values)
    output = decode_rgba64_row(memoryview(source), 16384)
    decoded = struct.unpack("<65536f", output)
    assert decoded[0] == 0 and decoded[-1] == 1
    assert decoded[32768:32770] == (0.5000076293945312, 0.5000228881835938)
    assert tuple(round(v * 65535) for v in decoded) == tuple(values)
    # Explicit two-texel check uses different R,G,B,A values in each texel.
    rgba = bytes.fromhex("0080 0100 ffff 0000 0180 0101 0000 0280")
    pairs = [(32768, 1, 65535, 0), (32769, 257, 0, 32770)]
    for actual, expected in zip(struct.iter_unpack("<4f", decode_rgba64_row(rgba, 2)), pairs, strict=True):
        assert tuple(round(v * 65535) for v in actual) == expected


@pytest.mark.parametrize("source,width", [(b"", 0), (b"", -1), (b"\0"*8, True), (b"\0"*8, 1.0),
                                           (b"\0"*7, 1), (b"\0"*9, 1),
                                           (memoryview(b"\0"*16)[::2], 1), ("not bytes", 1)])
def test_rgba64_rejects_malformed_rows(source, width):
    with pytest.raises(ValueError, match="RGBA64"):
        decode_rgba64_row(source, width)
