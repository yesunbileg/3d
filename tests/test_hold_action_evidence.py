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


def test_generic_root_local_transform_is_only_authored_source_evidence(tmp_path):
    source = packed_door_fixture(tmp_path / "input", loop_generic_root=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]},
                     only="Door Regression", index_only=False)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    assert not list((stage / "specs").iterdir())
    clip = next(item for item in door["source_actions"] if item["name"] == "Open Close Loop")
    assert clip["playback_validation"] == "not_run"
    assert clip["source_generic_root_transform"] is True
    assert clip["owner_component"]["path_id"] == "3"
    binding, = clip["bindings"]
    assert binding["target"]["path_id"] == clip["owner"]["path_id"] == "2"
    assert binding["authored_samples"][1] == {"time_seconds": .5, "value": [0., 105., 0.]}


def test_motion_float_binding_is_not_treated_as_generic_root_evidence(tmp_path):
    source = packed_door_fixture(tmp_path / "input", loop_generic_root=True,
                                 loop_motion_float=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]},
                     only="Door Regression", index_only=False)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    assert any("motion float curves" in reason for reason in door["reasons"])
    assert {item["name"] for item in door["source_actions"]} == {"Open", "Close"}
    assert not list((stage / "specs").iterdir())


def test_shared_source_clip_retains_each_nested_animator_owner_separately(tmp_path):
    source = packed_door_fixture(tmp_path / "input", loop_generic_root=True,
                                 nested_generic_owner=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]},
                     only="Door Regression", index_only=False)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    clips = [item for item in door["source_actions"] if item["source"]["path_id"] == "13"]
    assert len(clips) == 2
    assert {(item["owner_component"]["path_id"], item["owner"]["path_id"],
             item["bindings"][0]["target"]["path_id"]) for item in clips} == {
        ("3", "2", "2"), ("9", "5", "5"),
    }
    assert not list((stage / "specs").iterdir())


def test_generic_root_flag_without_an_exact_root_euler_target_stays_unproved(tmp_path):
    source = packed_door_fixture(tmp_path / "input", loop_generic_root=True,
                                 loop_missing_target=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]},
                     only="Door Regression", index_only=True)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    assert {"Open", "Close"} == {item["name"] for item in door["source_actions"]}
    assert any("generic root motion" in reason for reason in door["reasons"])


def test_unknown_visual_scalar_never_claims_root_clip_parity(tmp_path):
    source = packed_door_fixture(tmp_path / "input", loop_generic_root=True,
                                 nested_generic_owner=True, loop_renderer_channels=True)
    stage = tmp_path / "stage"
    stage.mkdir()
    report = extract(source, stage, {"unity-native": ["door.bundle"]},
                     only="Door Regression", index_only=False)
    door = next(entry for entry in report["entries"] if entry["name"] == "Door Regression")
    assert door["status"] == "HOLD"
    clip, = [item for item in door["source_actions"] if item["source"]["path_id"] == "13"]
    assert clip["owner_component"]["path_id"] == "9"
    assert len(clip["bindings"]) == 1 and clip["bindings"][0]["target"]["path_id"] == "5"
    assert clip["source_binding_coverage"] == {"proven": 1, "unmapped": 4}
    assert {item["attribute"] for item in clip["unmapped_source_bindings"]} == {
        "0x0686c589", "0x1686c589", "0x2686c589", "0x3686c589",
    }
    assert {item["renderer"]["path_id"] for item in clip["unmapped_source_bindings"]} == {"7"}
    assert all("authored_samples" not in item for item in clip["unmapped_source_bindings"])
    assert clip["playback_validation"] == "not_run"
    assert not list((stage / "specs").iterdir())
