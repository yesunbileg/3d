"""Source-only diagnostics never imply unsupported Unity playback parity."""

import pytest

from gametoblend.unity import extract
from tests.test_action_audit import packed_door_fixture


@pytest.mark.parametrize("index_only", [True, False])
def test_loop_pose_blend_remains_hold_with_source_binding_and_samples(tmp_path, index_only):
    source = packed_door_fixture(tmp_path / "input", unsupported_loop=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]}, only="Door Regression",
                     index_only=index_only)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    assert not list((stage / "specs").iterdir())
    pending = next(item for item in door["source_actions"] if item["name"] == "Open Close Loop")
    assert pending["source"]["path_id"] == "13"
    assert pending["owner"]["path_id"] == "2"
    assert pending["owner_component"]["class"] == "Animator"
    assert pending["owner_component"]["path_id"] == "3"
    assert pending["playback_validation"] == "not_run"
    assert pending["source_loop_settings"] == {
        "loop_time": True, "loop_pose_blend": True, "cycle_offset": .25,
    }
    assert "loop cycle offset or loop pose blending" in pending["hold_reason"]
    track, = pending["bindings"]
    assert track["target"]["path_id"] == "5"
    assert track["property"] == "rotation_euler"
    assert track["authored_samples"] == [
        {"time_seconds": 0., "value": [0., 15., 0.]},
        {"time_seconds": .5, "value": [0., 105., 0.]},
        {"time_seconds": 1., "value": [0., 15., 0.]},
    ]



def test_unsupported_loop_with_missing_source_binding_cannot_claim_samples(tmp_path):
    source = packed_door_fixture(tmp_path / "input", unsupported_loop=True,
                                 loop_missing_target=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]}, only="Door Regression",
                     index_only=False)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    assert any("matches 0 Transforms" in reason for reason in door["reasons"])
    assert {item["name"] for item in door["source_actions"]} == {"Open", "Close"}
    assert not list((stage / "specs").iterdir())
