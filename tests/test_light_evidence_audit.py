"""Static illumination is evidence, not a claimed Blender lighting conversion."""
import pytest

from gametoblend.analyzer import analyze
from gametoblend.unity import extract
from tests.fixture import CAB, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, version_tree


def fixture(path, *, mesh, enabled):
    path.mkdir()
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"
    light = filled(version_tree("Light"), {
        "m_GameObject": ptr(1), "m_Enabled": enabled, "m_Type": 2,
        "m_Intensity": 12.5, "m_Range": 8.,
        "m_Color": {"r": 1., "g": .4, "b": .2, "a": 1.},
    })
    components = (2, 3, 4, 5) if mesh else (2, 3)
    objects = {
        1: ("GameObject", game_object("Audit Lamp", *components)),
        2: ("Transform", transform(1)),
        3: ("Light", light),
        200: ("AssetBundle", {"m_Container": [("assets/lamp.prefab", asset_info(1))]}),
    }
    if mesh:
        objects.update({
            4: ("MeshFilter", {"m_GameObject": ptr(1), "m_Mesh": ptr(30)}),
            5: ("MeshRenderer", {"m_GameObject": ptr(1), "m_Enabled": True, "m_Materials": [ptr(41), ptr(41)],
                                "m_LightmapIndex": 65535, "m_LightmapIndexDynamic": 65535}),
            30: ("Mesh", model("Lamp Housing")),
            40: ("Shader", shader),
            41: ("Material", material("Housing", (1., .8, .2, 1.))),
        })
    (path / "lamp.bundle").write_bytes(bundle({CAB: (serialize(objects), 4)}))
    return path


@pytest.mark.parametrize("mesh,enabled", [(True, True), (True, False), (False, True)])
def test_light_is_not_silently_dropped(tmp_path, mesh, enabled):
    src = fixture(tmp_path / "source", mesh=mesh, enabled=enabled)
    _, root, probe = analyze(src)
    input_dir = tmp_path / "stage"
    input_dir.mkdir()
    result = extract(root, input_dir, probe["files"], index_only=True)
    lamp, = [row for row in result["entries"] if row["name"] == "Audit Lamp"]
    effect, = lamp["effects"]
    assert effect["source"]["class"] == "Light" and effect["source"]["path_id"] == "3"
    assert effect["initially_enabled"] is enabled
    assert effect["source_properties"]["intensity"] == 12.5
    assert effect["source_properties"]["rgba"] == pytest.approx([1., .4, .2, 1.])
    if mesh:
        assert lamp["status"] == "SOURCE_PASS" and effect["status"] == "PREVIEW"
        assert any("illumination is not reconstructed" in msg for msg in lamp["preview_reasons"])
    else:
        assert lamp["status"] == "HOLD" and effect["status"] == "HOLD"
        assert "Light-only" in lamp["reasons"][0]
