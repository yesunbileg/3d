from pathlib import Path

import pytest

from gametoblend import pipeline
from gametoblend.common import read


@pytest.fixture
def paths(tmp_path):
    stage = tmp_path / "stage"
    library = tmp_path / "library"
    source = tmp_path / "source"
    for folder in (stage, library / "logs", library / "HOLD", source):
        folder.mkdir(parents=True, exist_ok=True)
    return stage, library, source


def test_missing_recovery_cli_reports_fix_and_does_not_start_worker(monkeypatch, paths):
    stage, library, source = paths
    monkeypatch.setattr(pipeline, "RECOVERY_MODEL", source / "missing")
    monkeypatch.setattr(pipeline, "worker", lambda *a, **k: pytest.fail("unexpected recovery worker"))
    messages = []

    result = pipeline.recover_fbx(stage, library, source, "beacons.bundle", None, 30, messages.append)

    assert result["status"] == "HOLD"
    assert result["code"] == "tool_unavailable"
    assert any("bin/setup --unity-tools" in line for line in messages)
    assert read(library / "HOLD" / "assetstudio-recovery.json") == result


def test_successful_recovery_without_fbx_is_not_validation_pending(monkeypatch, paths):
    stage, library, source = paths
    fake = source / "available"
    fake.write_text("")
    fake.chmod(0o700)
    monkeypatch.setattr(pipeline, "RECOVERY_MODEL", fake)

    def worker(command, _stage, log, **kwargs):
        log.write_text("No FBX to export")
        return 0

    monkeypatch.setattr(pipeline, "worker", worker)
    messages = []

    result = pipeline.recover_fbx(stage, library, source, "beacons.bundle", None, 30, messages.append)

    assert result["status"] == "HOLD"
    assert result["code"] == "no_fbx"
    assert all(export["exit"] == 0 and not export["files"] for export in result["exports"])
    assert all((library / export["log"]).is_file() for export in result["exports"])
    assert any("no FBX" in message for message in messages)
    assert read(library / "HOLD" / "assetstudio-recovery.json") == result


def test_recovered_candidates_remain_hold(monkeypatch, paths):
    stage, library, source = paths
    fake = source / "available"
    fake.write_text("")
    fake.chmod(0o700)
    monkeypatch.setattr(pipeline, "RECOVERY_MODEL", fake)

    def worker(command, _stage, log, **kwargs):
        log.write_text("Fixture export")
        (Path(command[command.index("--output") + 1]) / "original.fbx").write_bytes(b"fixture")
        return 0

    monkeypatch.setattr(pipeline, "worker", worker)
    result = pipeline.recover_fbx(stage, library, source, "beacons.bundle", None, 30, lambda _: None)

    assert result["status"] == "HOLD"
    assert result["code"] == "validation_required"
    files = [file for export in result["exports"] for file in export["files"]]
    assert len(files) == 2 and all(f.startswith("HOLD/AssetStudio/") for f in files)
    assert all((library / f).read_bytes() == b"fixture" for f in files)


def test_failed_recovery_mode_retains_exit_and_log(monkeypatch, paths):
    stage, library, source = paths
    fake = source / "available"
    fake.write_text("")
    fake.chmod(0o700)
    monkeypatch.setattr(pipeline, "RECOVERY_MODEL", fake)

    def worker(command, _stage, log, **kwargs):
        log.write_text("Fixture timeout" if "animator" in command else "Fixture empty")
        return 124 if "animator" in command else 0

    monkeypatch.setattr(pipeline, "worker", worker)
    messages = []
    result = pipeline.recover_fbx(stage, library, source, "beacons.bundle", None, 30, messages.append)

    assert result["status"] == "HOLD"
    assert result["code"] == "worker_failed"
    assert [export["exit"] for export in result["exports"]] == [0, 124]
    assert (library / result["exports"][1]["log"]).read_text() == "Fixture timeout"
    assert read(library / "HOLD" / "assetstudio-recovery.json") == result
