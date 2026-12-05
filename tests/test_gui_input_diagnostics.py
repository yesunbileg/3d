import queue
from types import SimpleNamespace

from gametoblend.gui import Window


def test_scene_only_index_shows_input_diagnostic_in_gui(tmp_path):
    rows, status, scheduled = [], [], []
    events = queue.Queue()
    events.put(("complete", (tmp_path, {
        "entries": [],
        "summary": {"READY": 0, "FILE": 0, "PREVIEW": 0, "HOLD": 0},
        "input_diagnostics": [{
            "source": "test-scene.bundle", "code": "unsupported_unity_streamed_scene",
            "reason": "Streamed Unity scene bundle is unsupported",
        }],
    })))
    fake = SimpleNamespace(
        root=SimpleNamespace(after=lambda *args: scheduled.append(args)), poll=lambda: None,
        events=events, status=SimpleNamespace(set=status.append), entries={},
        start_button=SimpleNamespace(configure=lambda **kwargs: None),
        open_button=SimpleNamespace(configure=lambda **kwargs: None),
        tree=SimpleNamespace(insert=lambda parent, position, values: rows.append(values) or "row"),
    )

    Window.poll(fake)

    assert len(rows) == 1
    assert rows[0][0] == "test-scene.bundle"
    assert "Streamed Unity scene bundle is unsupported" in rows[0][2]
    assert fake.entries["row"]["report"] == "asset_index.json"
    assert "INPUT 1" in status[-1] and "HOLD 0" in status[-1]
    assert len(scheduled) == 1
