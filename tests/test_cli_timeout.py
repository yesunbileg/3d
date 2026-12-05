"""Validate timeout options before index or conversion work starts."""
from pathlib import Path

import pytest

from gametoblend import cli


@pytest.mark.parametrize("command,options,entrypoint", [
    ("index", [], "source_index"),
    ("run", ["--permission-note", "Synthetic fixture"], "run"),
])
@pytest.mark.parametrize("timeout", ["0", "-1"])
def test_nonpositive_timeout_rejected_before_work(command, options, entrypoint, timeout, monkeypatch, capsys):
    def unexpected_work(*args, **kwargs):
        pytest.fail(f"{entrypoint} called before validating --timeout")

    monkeypatch.setattr(cli, entrypoint, unexpected_work)
    assert cli.main([command, "does-not-exist", "--timeout", timeout, *options]) == 1
    assert "--timeout must be at least one second" in capsys.readouterr().err


def test_index_positive_timeout_forwarded(monkeypatch):
    def index(source, only, timeout, **kwargs):
        assert (source, only, timeout) == (Path("synthetic.bundle"), None, 1)
        return {}

    monkeypatch.setattr(cli, "source_index", index)
    assert cli.main(["index", "synthetic.bundle", "--timeout", "1"]) == 0
