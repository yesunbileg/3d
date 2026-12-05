"""Decode Unity RGBA64 rows as little-endian, normalized float32 RGBA."""

import struct


_RGBA64 = struct.Struct("<4H")
_RGBA_FLOAT = struct.Struct("<4f")


def decode_rgba64_row(raw: bytes | bytearray | memoryview, width: int) -> bytes:
    """Convert one tightly packed row without changing pixel or channel order.

    All four Unity channels are unsigned 16-bit values. Store their normalized
    values as IEEE float32, which keeps all 65,536 codes distinct, including
    alpha. The image writer decides row orientation and color-space handling.
    """
    if type(width) is not int or width <= 0:
        raise ValueError("RGBA64 row width must be a positive integer")
    try:
        view = memoryview(raw)
        packed_row = view.c_contiguous and view.nbytes == width * _RGBA64.size
    except (TypeError, ValueError):
        raise ValueError("RGBA64 row must be a contiguous byte buffer") from None
    if not packed_row:
        raise ValueError(f"RGBA64 row must contain exactly {width * _RGBA64.size} contiguous bytes")

    output = bytearray(width * _RGBA_FLOAT.size)
    pack = _RGBA_FLOAT.pack_into
    for index, (r, g, b, a) in enumerate(_RGBA64.iter_unpack(view)):
        pack(output, index * _RGBA_FLOAT.size, r / 65535, g / 65535, b / 65535, a / 65535)
    return bytes(output)
