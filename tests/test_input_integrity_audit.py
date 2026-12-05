import json
import os

import pytest

from gametoblend.cli import main


def invoke(source, out, db, *extra):
    return main(["run", str(source), "--output", str(out), "--db", str(db),
                 "--permission-note", "Synthetic input-integrity test", *map(str, extra)])


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_history_cannot_overwrite_selected_file(tmp_path, capsys, alias):
    source = tmp_path / "source.bundle"
    source.touch()
    db = tmp_path / "history.db"
    if alias == "direct":
        db = source
    elif alias == "symlink":
        db.symlink_to(source)
    else:
        os.link(source, db)
    out = tmp_path / "out"

    assert invoke(source, out, db) == 1
    assert "input file" in capsys.readouterr().err
    assert source.read_bytes() == b""
    assert not out.exists()


@pytest.mark.parametrize("target", ["output", "database"])
@pytest.mark.parametrize("input_kind", ["primary", "companion"])
def test_reject_nested_destinations_before_writing(tmp_path, capsys, target, input_kind):
    inputs = tmp_path / "input"
    inputs.mkdir()
    source = inputs
    extra = []
    if input_kind == "companion":
        source = tmp_path / "fixture.unitypackage"
        source.write_bytes(b"\x1f\x8b")
        extra = ["--source-files", inputs]
    blocked = inputs / "new" / "destination"
    out = blocked if target == "output" else tmp_path / "out"
    db = blocked if target == "database" else tmp_path / "history.db"

    assert invoke(source, out, db, *extra) == 1
    assert "outside the input" in capsys.readouterr().err
    assert not list(inputs.iterdir())
    assert not out.exists()
    assert not db.exists()


def test_selected_native_bundle_protects_discovered_sibling_dependency(tmp_path, capsys):
    source = tmp_path / "test.bundle"
    source.write_bytes(b"UnityFS\0")
    dependency = tmp_path / "shared.resource"
    dependency.touch()
    db = tmp_path / "history.db"
    os.link(dependency, db)
    out = tmp_path / "out"

    assert invoke(source, out, db) == 1
    assert "linked to an input file" in capsys.readouterr().err
    assert dependency.read_bytes() == b""
    assert not out.exists()


@pytest.mark.parametrize("input_kind", ["primary", "companion"])
def test_history_cannot_hardlink_unrecognized_file_in_input_tree(tmp_path, capsys, input_kind):
    inputs = tmp_path / "input"
    inputs.mkdir()
    protected = inputs / "unrecognized.txt"
    protected.touch()
    source = inputs
    extra = []
    if input_kind == "companion":
        source = tmp_path / "fixture.unitypackage"
        source.write_bytes(b"\x1f\x8b")
        extra = ["--source-files", inputs]
    db = tmp_path / "history.db"
    os.link(protected, db)
    out = tmp_path / "out"

    assert invoke(source, out, db, *extra) == 1
    assert "linked to an input file" in capsys.readouterr().err
    assert protected.read_bytes() == b""
    assert not out.exists()


def test_game_folder_symlink_is_rejected_before_creating_database(tmp_path, capsys):
    source = tmp_path / "source.txt"
    source.touch()
    out = tmp_path / "out"
    out.mkdir()
    target = tmp_path / "not-created"
    (out / "source").symlink_to(target, target_is_directory=True)
    db = tmp_path / "db" / "history.db"

    assert invoke(source, out, db) == 1
    assert "outside the output" in capsys.readouterr().err
    assert not target.exists()
    assert not db.parent.exists()


def test_single_selected_file_allows_separate_sibling_destinations(tmp_path, capsys):
    source = tmp_path / "source.txt"
    source.write_text("synthetic")
    out = tmp_path / "out"
    db = tmp_path / "history.db"

    assert invoke(source, out, db) == 2  # Unsupported file still receives a HOLD report.
    assert not capsys.readouterr().err
    assert source.read_text() == "synthetic"
    assert db.is_file()
    assert list(out.rglob("asset_index.json"))


@pytest.mark.parametrize(("summary", "errors", "code"), [
    ({}, [{"reason": "Synthetic decoder failure"}], 2),
    ({"HOLD": 1}, [{"reason": "Synthetic decoder failure"}], 2),
    ({"SOURCE_PASS": 1}, [{"reason": "Synthetic unrelated input error"}], 0),
    ({"INDEXED": 1}, [{"reason": "Synthetic unrelated input error"}], 0),
    ({}, [], 0),
])
def test_index_exit_status_keeps_structured_diagnostics(tmp_path, monkeypatch, capsys,
                                                       summary, errors, code):
    from gametoblend import cli

    report = {"summary": summary, "errors": errors, "entries": []}
    monkeypatch.setattr(cli, "source_index", lambda *_args, **_kwargs: report)

    assert main(["index", str(tmp_path)]) == code
    result = capsys.readouterr()
    assert not result.err
    assert json.loads(result.out) == report
