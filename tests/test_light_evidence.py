"""Never qualify an asset that silently drops an authored Unity light."""
from gametoblend.analyzer import analyze
from gametoblend.indexing import diagnostic
from gametoblend.unity import extract
from tests.fixture import CAB, bundle, filled, game_object, ptr, serialize, transform, version_tree


def test_root_discovery_keeps_source_light_without_certifying_playback(tmp_path):
    obj = game_object("Fixture Candle Light", 2, 3) | {"m_IsActive": False}
    light = filled(version_tree("Light"), {
        "m_GameObject": ptr(1), "m_Enabled": True, "m_Type": 2,
        "m_Intensity": 2.0, "m_Range": 3.5,
        "m_Color": {"r": 1.0, "g": 0.5, "b": 0.25, "a": 1.0},
    })
    source = tmp_path / "light.bundle"
    source.write_bytes(bundle({CAB: (serialize({
        1: ("GameObject", obj),
        2: ("Transform", transform(1)),
        3: ("Light", light),
    }), 0)}))
    for index_only in (True, False):
        staging = tmp_path / f"stage-{index_only}"
        staging.mkdir()
        result = extract(tmp_path, staging, analyze(source)[2]["files"], "Fixture Candle Light",
                         index_only=index_only)
        item, = result["entries"]
        evidence, = item["source_lights"]
        assert item["status"] == "HOLD"
        assert evidence["source"]["path_id"] == "3"
        assert evidence["owner"]["path_id"] == "1"
        assert evidence["active_in_hierarchy"] is False
        assert evidence["enabled_component"] is True
        assert evidence["type"] == 2
        assert evidence["range"] == 3.5
        assert evidence["intensity"] == 2
        assert evidence["color"] == [1.0, 0.5, 0.25, 1.0]
        reason, = item["reasons"]
        assert "Light PathID 3" in reason and "verified" in reason
        assert diagnostic(reason)["code"] == "light_fidelity"
        assert not list((staging / "specs").iterdir())
