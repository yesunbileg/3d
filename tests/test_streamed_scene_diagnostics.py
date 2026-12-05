import pytest

from gametoblend.analyzer import analyze
from gametoblend.common import dump, read
from gametoblend.pipeline import run
from gametoblend.unity import extract
from tests.fixture import asset_info, bundle, make_fixture, serialize


SCENE_MARKER = "m_IsStreamedSceneAssetBundle"
SCENE_CODE = "unsupported_unity_streamed_scene"


def write_scene(path, *, marked=True, conflicting=False):
    metadata = {
        "m_Name": "Synthetic scene metadata",
        SCENE_MARKER: marked,
        "m_Container": [("assets/scenes/original-regression.unity", asset_info(999))],
    }
    members = {"CAB-synthetic-scene": (serialize({1: ("AssetBundle", metadata)}), 4)}
    if conflicting:
        members["CAB-synthetic-other"] = (serialize({1: ("AssetBundle", {SCENE_MARKER: False})}), 4)
    path.write_bytes(bundle(members))


@pytest.mark.parametrize("selected_only", [False, True])
def test_marked_scene_does_not_form_a_phantom_asset(tmp_path, selected_only):
    source = make_fixture(tmp_path / "input")
    scene = source / "not-named-as-a-scene.bundle"
    write_scene(scene)
    _, root, probe = analyze(scene if selected_only else source)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(root, stage, probe["files"], selected_file=probe["selected_file"], index_only=True)
    assert result["errors"] == []
    [diagnostic] = result["input_diagnostics"]
    assert diagnostic["source"] == scene.name
    assert diagnostic["code"] == SCENE_CODE
    assert diagnostic["evidence"][0]["field"] == SCENE_MARKER
    assert diagnostic["evidence"][0]["value"] is True
    if selected_only:
        assert result["entries"] == []
        assert result["inventory"] == {}
    else:
        assert any(row["name"] == "Survey Beacon" and row["status"] == "SOURCE_PASS" for row in result["entries"])


@pytest.mark.parametrize("marked,conflicting", [(False, False), (True, True)])
def test_filename_and_conflicting_markers_do_not_hide_native_errors(tmp_path, marked, conflicting):
    scene = tmp_path / "scene-bundle-name.bundle"
    write_scene(scene, marked=marked, conflicting=conflicting)
    _, root, probe = analyze(scene)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(root, stage, probe["files"], selected_file=probe["selected_file"], index_only=True)
    assert not result.get("input_diagnostics")
    assert len(result["errors"]) == 1 and result["errors"][0]["source"] == scene.name
    assert "Unity PathID 999" in result["errors"][0]["reason"]


def test_scene_only_diagnostic_is_published_without_fake_hold_or_recovery(tmp_path, monkeypatch):
    from gametoblend import pipeline
    src = tmp_path / "scene.bundle"
    write_scene(src)
    status_messages = []

    def synthetic_extractor(command, stage, log, **kwargs):
        assert command[1].name == "extract_worker.py"
        request = read(stage / "input.json")
        dump(stage / "extraction.json",
             extract(src.parent, stage, request["files"], selected_file=request["selected_file"], index_only=True))
        return 0

    def invalid_recovery(*args, **kwargs):
        pytest.fail("Unsupported scene-only input reached FBX recovery")

    monkeypatch.setattr(pipeline, "toolchain", lambda: "test")
    monkeypatch.setattr(pipeline, "check_isolation", lambda *args, **kwargs: None)
    monkeypatch.setattr(pipeline, "worker", synthetic_extractor)
    monkeypatch.setattr(pipeline, "recover_fbx", invalid_recovery)
    library, result = run(src, tmp_path / "out", tmp_path / "history.db", "Authored synthetic scene",
                          recovery=True, progress=status_messages.append)
    assert result["summary"] == {"READY": 0, "FILE": 0, "PREVIEW": 0, "HOLD": 0}
    assert result["entries"] == [] and result["input_diagnostics"][0]["code"] == SCENE_CODE
    assert result == read(library / "asset_index.json")
    assert any("Streamed Unity scene bundle" in line for line in status_messages)
