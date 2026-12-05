from pathlib import Path

import pytest

from gametoblend.common import file_hash, read
from gametoblend.pipeline import install_outputs


def fixture(tmp_path):
    source = tmp_path / "stage" / "clip.wav"
    source.parent.mkdir()
    source.write_bytes(b"original media")
    final = tmp_path / "library"
    for folder in ("Audio", "HOLD"):
        (final / folder).mkdir(parents=True)
    entry = {
        "id": "123456789abc0", "name": "Clip", "category": "Audio", "status": "FILE",
        "file_meta": {"sha256": file_hash(source)}, "staged_file": source.name,
    }
    return source, final, entry


@pytest.mark.parametrize("preexisting", [False, True])
@pytest.mark.parametrize("interrupted", [False, True])
def test_failed_file_copy_leaves_no_partial_media(tmp_path, monkeypatch, preexisting, interrupted):
    source, final, entry = fixture(tmp_path)
    destination = final / "Audio" / "Clip [123456789abc].wav"
    if preexisting:
        destination.write_bytes(b"previous complete media")

    def copy_failure(src, target):
        assert src == source
        Path(target).write_bytes(b"partial")
        if interrupted:
            raise OSError("simulated media copy failure")

    monkeypatch.setattr("gametoblend.pipeline.shutil.copyfile", copy_failure)
    install_outputs([entry], final, source.parent)

    expected = "simulated media copy failure" if interrupted else "SHA-256"
    assert entry["status"] == "HOLD"
    assert expected in " ".join(entry["reasons"])
    assert "file" not in entry and "sha256" not in entry
    assert read(final / entry["report"]) == entry
    assert list(destination.parent.iterdir()) == ([destination] if preexisting else [])
    if preexisting:
        assert destination.read_bytes() == b"previous complete media"


def test_file_copy_publishes_verified_bytes_and_deduplicates(tmp_path):
    source, final, entry = fixture(tmp_path)
    duplicate = entry | {"id": "123456789abc1", "name": "Alias"}
    install_outputs([entry, duplicate], final, source.parent)
    assert entry["status"] == duplicate["status"] == "FILE"
    published = final / entry["file"]
    assert published.read_bytes() == source.read_bytes()
    assert entry["sha256"] == duplicate["sha256"] == file_hash(published)
    assert duplicate["file"] == entry["file"] and duplicate["duplicate_of"] == entry["id"]
    assert list(published.parent.iterdir()) == [published]
