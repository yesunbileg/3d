import pytest

from gametoblend.analyzer import analyze
from gametoblend.unity import extract
from tests.fixture import bundle, game_object, make_fixture, serialize, transform


@pytest.mark.parametrize("broken_link", ["root owner", "child"])
def test_filtered_unreadable_hierarchy_is_diagnostic_not_asset(tmp_path, broken_link):
    source = make_fixture(tmp_path / "source")
    obj = {
        1: ("GameObject", game_object("Unrelated Root", 2)),
        2: ("Transform", transform(999) if broken_link == "root owner"
                           else transform(1, children=(999,))),
    }
    broken = source / "unreadable-hierarchy.bundle"
    broken.write_bytes(bundle({"CAB-filter-diagnostics": (serialize(obj), 4)}))
    _, root, probe = analyze(source)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(root, stage, probe["files"], only="Survey Beacon", index_only=True)
    assert any(e["name"] == "Survey Beacon" and e["status"] == "SOURCE_PASS" for e in result["entries"])
    assert not any(e["source"]["file"] == broken.name for e in result["entries"])
    [diagnostic] = result["input_diagnostics"]
    assert diagnostic["source"] == broken.name
    assert diagnostic["code"] == "incomplete_unity_filter_discovery"
    assert diagnostic["evidence"]["path_id"] == "2"
    assert "PathID 999" in diagnostic["reason"]


def test_filtered_wellformed_nonmatch_is_not_a_warning(tmp_path):
    source = make_fixture(tmp_path / "source")
    _, root, probe = analyze(source)
    stage = tmp_path / "stage"
    stage.mkdir()
    result = extract(root, stage, probe["files"], only="nothing-should-match", index_only=True)
    assert result["entries"] == []
    assert not result["input_diagnostics"]
