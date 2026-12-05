from types import SimpleNamespace as S

import pytest
from PIL import Image

from gametoblend.common import Hold
from gametoblend.unity import UnityCache


@pytest.fixture
def asset(tmp_path):
    render = S(settingsRaw=3, downscaleMultiplier=1, secondaryTextures=None,
               textureRect=S(x=1, y=0, width=2, height=2),
               textureRectOffset=S(x=0, y=0), atlasRectOffset=None,
               texture="texture", alphaTexture="alpha")
    atlas = S(m_IsVariant=False, m_PackedSprites=["sprite"],
              m_RenderDataMap=[(("guid", 7), render)])
    sprite = S(m_SpriteAtlas="atlas", m_AtlasTags=["atlas-tag"],
               m_RenderDataKey=("guid", 7), m_Rect=S(width=2, height=2))
    objects = {key: S(type=S(name=kind), path_id=17, file=key) for key, kind in
               (("atlas", "SpriteAtlas"), ("texture", "Texture2D"),
                ("alpha", "Texture2D"), ("sprite", "Sprite"))}
    parsed = {"atlas": atlas, "sprite": sprite}

    class Graph:
        def object_record(self, reader, scope):
            return {"id": "sprite", "category": scope}

        def get(self, reader):
            return parsed[reader.file]

        def resolve(self, pointer, expected):
            reader = objects.get(pointer)
            if reader is None or reader.type.name != expected:
                raise Hold("incompatible reference")
            return reader

        def identity(self, reader):
            # Color + alpha intentionally share PathID, but differ by source file.
            return reader.file + ":" + str(reader.path_id)

    cache = UnityCache(Graph(), tmp_path)
    (tmp_path / "files").mkdir()
    color = Image.new("RGBA", (3, 3), (99, 99, 99, 255))
    alpha = Image.new("RGB", (3, 3), (0, 3, 250))
    expected = [(255, 0, 0, 0), (0, 255, 0, 32), (0, 0, 255, 128), (255, 255, 0, 255)]
    for (x, y), pixel in zip(((1, 1), (2, 1), (1, 2), (2, 2)), expected):
        color.putpixel((x, y), pixel[:3] + (99,))
        alpha.putpixel((x, y), (pixel[3], 3, 250))
    color.save(tmp_path / "images" / "texture.png")
    alpha.save(tmp_path / "images" / "alpha.png")
    cache.texture = lambda reader: {"path": "images/" + reader.file + ".png"}
    return cache, objects["sprite"], sprite, atlas, render, expected


def test_atlas_export_has_exact_color_alpha_and_source_ids(asset):
    cache, reader, _, _, _, expected = asset
    result = cache.export_file(reader)
    assert result["status"] == "FILE"
    assert result["file_meta"]["atlas_id"] == "atlas:17"
    assert result["file_meta"]["texture_id"] == "texture:17"
    assert result["file_meta"]["alpha_texture_id"] == "alpha:17"
    assert result["file_meta"]["texture_rect"] == [1, 0, 2, 2]
    with Image.open(cache.stage / result["staged_file"]) as written:
        assert written.size == (2, 2)
        assert written.tobytes() == bytes(channel for pixel in expected for channel in pixel)


@pytest.mark.parametrize("case,reason", [
    ("duplicate", "exactly once"),
    ("missing", "exactly once"),
    ("tags-only", "tags alone"),
    ("invalid-atlas", "incompatible reference"),
    ("wrong-member", "incompatible reference"),
    ("tight", "packing"),
    ("rotate", "packing"),
    ("out-of-bounds", "beyond"),
    ("variant", "variant"),
    ("trim", "offset"),
])
def test_unsupported_atlas_export_fails_before_publishing(asset, case, reason):
    cache, reader, sprite, atlas, render, _ = asset
    if case == "duplicate":
        atlas.m_RenderDataMap *= 2
    elif case == "missing":
        sprite.m_RenderDataKey = ("other-guid", 7)
    elif case == "tags-only":
        sprite.m_SpriteAtlas = None
    elif case == "invalid-atlas":
        sprite.m_SpriteAtlas = "texture"
    elif case == "wrong-member":
        atlas.m_PackedSprites = ["texture"]
    elif case == "tight":
        render.settingsRaw = 1
    elif case == "rotate":
        render.settingsRaw = 3 | (4 << 2)
    elif case == "out-of-bounds":
        render.textureRect.x = 2
    elif case == "variant":
        atlas.m_IsVariant = True
    elif case == "trim":
        render.textureRectOffset.x = 1
    with pytest.raises(Hold, match=reason):
        cache.export_file(reader)
    assert not list((cache.stage / "files").iterdir())


def test_atlas_keeps_embedded_alpha_without_split_texture(asset):
    cache, reader, _, _, render, expected = asset
    render.alphaTexture = None
    result = cache.export_file(reader)
    assert "alpha_texture_id" not in result["file_meta"]
    with Image.open(cache.stage / result["staged_file"]) as image:
        assert [image.getpixel(p) for p in ((0, 0), (1, 0), (0, 1), (1, 1))] == [
            rgb[:3] + (99,) for rgb in expected
        ]


def test_atlas_rejects_wrong_sized_split_alpha(asset):
    cache, reader, _, _, _, _ = asset
    Image.new("L", (2, 2)).save(cache.stage / "images" / "alpha.png")
    with pytest.raises(Hold, match="alpha texture dimensions"):
        cache.export_file(reader)
