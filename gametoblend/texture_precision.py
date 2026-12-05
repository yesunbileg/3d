"""Store supported high-precision Unity RGBA base mips in FLOAT OpenEXR."""
from array import array
from pathlib import Path
from struct import pack
from sys import byteorder
from tempfile import NamedTemporaryFile

from UnityPy.enums import TextureFormat

from .texture_rgba64 import decode_rgba64_row


_COMPONENTS = (("A", 3), ("B", 2), ("G", 1), ("R", 0))
_BYTES_PER_PIXEL = {TextureFormat.RGBAFloat: 16, TextureFormat.RGBA64: 8}
_FLOAT_CHANNELS = b"".join(
    name.encode("ascii") + b"\0" + pack("<iB3xii", 2, 0, 1, 1)
    for name, _ in _COMPONENTS
) + b"\0"


def _attribute(name, kind, payload):
    return name + b"\0" + kind + b"\0" + pack("<I", len(payload)) + payload


def _header(width, height):
    window = pack("<4i", 0, 0, width - 1, height - 1)
    return b"".join((
        pack("<II", 20000630, 2),
        _attribute(b"channels", b"chlist", _FLOAT_CHANNELS),
        _attribute(b"compression", b"compression", b"\0"),
        _attribute(b"dataWindow", b"box2i", window),
        _attribute(b"displayWindow", b"box2i", window),
        _attribute(b"lineOrder", b"lineOrder", b"\0"),
        _attribute(b"pixelAspectRatio", b"float", pack("<f", 1)),
        _attribute(b"screenWindowCenter", b"v2f", pack("<2f", 0, 0)),
        _attribute(b"screenWindowWidth", b"float", pack("<f", 1)),
        b"\0",
    ))


def write_rgba_precision_exr(path, payload, width, height, *, texture_format, mip_count=1):
    """Write the first mip of a tightly packed, little-endian Unity 2D texture.

    The caller validates platform swizzling, metadata, and color space. Later
    mips are checked for layout but not exported. Output has one FLOAT plane per
    channel; native f32 words are moved without numerical conversion.
    """
    bytes_per_pixel = _BYTES_PER_PIXEL.get(texture_format)
    if bytes_per_pixel is None:
        raise ValueError(f"Unsupported high-precision RGBA texture format {texture_format!r}")
    # OpenEXR uses signed 32-bit coordinates and scanline byte counts.
    if not (1 <= width <= 0x7fffffff // 16 and 1 <= height <= 0x7fffffff):
        raise ValueError(f"Invalid high-precision texture dimensions {width}x{height}")
    if not (1 <= mip_count <= max(width, height).bit_length()):
        raise ValueError(f"Invalid mip count {mip_count} for {width}x{height} texture")
    source = memoryview(payload).cast("B")
    expected_size = bytes_per_pixel * sum(
        max(1, width >> level) * max(1, height >> level)
        for level in range(mip_count)
    )
    if len(source) != expected_size:
        raise ValueError(f"High-precision texture payload needs {expected_size} bytes, found {len(source)}")
    row_size_input = width * bytes_per_pixel
    row_size_output = width * 16
    header = _header(width, height)
    first_scanline = len(header) + 8 * height
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as target:
            temporary = Path(target.name)
            target.write(header)
            for y in range(height):
                target.write(pack("<Q", first_scanline + y * (8 + row_size_output)))
            for y in range(height):
                # Unity's interleaved rows run bottom-up. EXR's planar rows run top-down.
                start = (height - y - 1) * row_size_input
                raw = source[start:start + row_size_input]
                if texture_format == TextureFormat.RGBA64:
                    raw = decode_rgba64_row(raw, width)
                words = array("I")
                if words.itemsize != 4:
                    raise ValueError("Platform does not provide 32-bit unsigned array words")
                words.frombytes(raw)
                if byteorder != "little":
                    words.byteswap()
                if texture_format == TextureFormat.RGBAFloat and any(
                    (word & 0x7f800000) == 0x7f800000 for word in words
                ):
                    raise ValueError(f"High-precision texture has a non-finite value in source row {height - y - 1}")
                target.write(pack("<ii", y, row_size_output))
                for _, component in _COMPONENTS:
                    plane = words[component::4]
                    if byteorder != "little":
                        plane.byteswap()
                    target.write(plane)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
