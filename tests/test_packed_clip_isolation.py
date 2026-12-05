"""A broken standalone take cannot remove proven takes or claim a guessed target."""
import json
from zlib import crc32

import pytest

from gametoblend.unity import extract
from tests.fixture import CAB, asset_info, bundle, filled, game_object, material, model, ptr, serialize, transform, version_tree


def source_fixture(path, mode):
    path.mkdir()
    child = crc32(b"Slider")
    absent = crc32(b"OtherMachine/ForeignSlider")
    second_absent = crc32(b"OtherMachine/ForeignArm")
    shader = filled(version_tree("Shader"))
    shader["m_ParsedForm"]["m_Name"] = "Standard"

    def clip(name, bindings):
        record = filled(version_tree("AnimationClip"))
        record.update(m_Name=name, m_SampleRate=30, m_MuscleClipSize=1)
        muscle = record["m_MuscleClip"]
        muscle["m_StopTime"] = 1.
        count = sum(3 if kind == 4 else 1 for kind, _, _ in bindings)
        muscle["m_Clip"]["data"]["m_DenseClip"].update(
            m_CurveCount=count, m_FrameCount=3, m_SampleRate=2.,
            m_SampleArray=[frame * .125 for frame in range(3) for _ in range(count)],
        )
        record["m_ClipBindingConstant"]["genericBindings"] = [
            {"path": target, "attribute": prop, "script": ptr(), "typeID": kind,
             "customType": 0, "isPPtrCurve": 0}
            for kind, prop, target in bindings
        ]
        return record

    branch = [(4, 1, absent), (4, 1, second_absent)]
    if mode == "partial":
        branch[1] = (4, 1, child)
    elif mode == "class95":
        branch = [(95, 7, 0)]
    elif mode == "bad-attribute":
        branch = [(4, 1, absent), (4, 1, second_absent)]
    objects = {
        1: ("GameObject", game_object("Calibration Rig", 2, 3)),
        2: ("Transform", transform(1, children=[5])),
        3: ("Animator", {"m_GameObject": ptr(1), "m_Enabled": True, "m_Controller": ptr(10),
                         "m_HasTransformHierarchy": True}),
        4: ("GameObject", game_object("Slider", 5, 6, 7)),
        5: ("Transform", transform(4, parent=2)),
        6: ("MeshFilter", {"m_GameObject": ptr(4), "m_Mesh": ptr(8)}),
        7: ("MeshRenderer", {"m_GameObject": ptr(4), "m_Enabled": True,
                             "m_Materials": [ptr(21), ptr(21)], "m_LightmapIndex": 65535,
                             "m_LightmapIndexDynamic": 65535}),
        8: ("Mesh", model("Calibration geometry")),
        10: ("AnimatorController", {"m_Name": "Calibration Model",
                                    "m_AnimationClips": [ptr(12)] if mode == "no-good" else [ptr(12), ptr(11)]}),
        11: ("AnimationClip", clip("Verified Slider", [(4, 1, child)])),
        12: ("AnimationClip", clip("Foreign Take", branch)),
        20: ("Shader", shader),
        21: ("Material", material("Finish", (.2, .3, .4, 1)) | {"m_Shader": ptr(20)}),
        200: ("AssetBundle", {"m_Container": [("assets/fixture/calibration.prefab", asset_info(1))]}),
    }
    if mode == "bad-attribute":
        record = objects[12][1]
        record["m_ClipBindingConstant"]["genericBindings"][1]["customType"] = 99
    (path / "calibration.bundle").write_bytes(bundle({CAB: (serialize(objects), 4)}))
    return path


def report(tmp_path, mode, *, index_only=False):
    source = source_fixture(tmp_path / "input", mode)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(source, stage, {"unity-native": ["calibration.bundle"]},
                     only="Calibration Rig", index_only=index_only)
    return next(e for e in result["entries"] if e["name"] == "Calibration Rig"), stage


@pytest.mark.parametrize("index_only", [False, True])
def test_fully_unbound_take_is_reported_and_verified_peer_is_retained(tmp_path, index_only):
    entry, stage = report(tmp_path, "fully-unbound", index_only=index_only)
    assert entry["status"] == ("SOURCE_PASS" if index_only else "BUILD"), entry
    assert any("not exported" in reason for reason in entry["preview_reasons"])
    omitted, = entry["omitted_source_actions"]
    assert omitted["name"] == "Foreign Take"
    assert omitted["source"]["path_id"] == "12"
    assert omitted["owner"]["path_id"] == "2"
    assert omitted["owner_component"]["path_id"] == "3"
    assert {binding["path_hash"] for binding in omitted["unmatched_bindings"]} == {
        f"0x{crc32(name):08x}" for name in (b"OtherMachine/ForeignSlider", b"OtherMachine/ForeignArm")
    }
    if not index_only:
        spec = json.loads((stage / entry["spec"]).read_text())
        assert [action["name"] for action in spec["actions"]] == ["Verified Slider"]
        assert spec["omitted_source_actions"] == entry["omitted_source_actions"]
        # Source/controller link is retained, but there must be no invented binding edge.
        assert not any(e["from"] == omitted["source"]["id"] for e in spec["edges"])


@pytest.mark.parametrize("mode", ["partial", "no-good", "bad-attribute"])
def test_unverified_or_no_surviving_take_stays_hold(tmp_path, mode):
    entry, _ = report(tmp_path, mode)
    assert entry["status"] == "HOLD"
    assert "omitted_source_actions" not in entry


def test_class95_binding_has_exact_runtime_validation_diagnostic(tmp_path):
    entry, _ = report(tmp_path, "class95")
    assert entry["status"] == "HOLD"
    assert any("PathID 12" in reason and
               "packed binding class 95 (Animator), attribute 7, path 0x00000000" in reason and
               "Unity runtime target" in reason for reason in entry["reasons"])


def test_partial_preview_publishes_verified_playback_only(tmp_path):
    from gametoblend.pipeline import run

    source = source_fixture(tmp_path / "input", "fully-unbound")
    library, index = run(source, tmp_path / "out", tmp_path / "history.sqlite",
                         "Original procedural clip provenance fixture")
    entry = next(e for e in index["entries"] if e["name"] == "Calibration Rig")
    assert entry["status"] == "PREVIEW", entry
    assert {"packed_clip_binding", "action_playback"} <= set(entry["qa"])
    assert (library / entry["file"]).is_file()
    omitted, = entry["omitted_source_actions"]
    assert omitted["name"] == "Foreign Take"
    assert omitted["playback_validation"] == "not_run"
