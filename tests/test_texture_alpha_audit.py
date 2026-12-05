"""Regression checks for sampling Unity RGB and alpha independently."""
import json

import pytest

from gametoblend.analyzer import analyze
from gametoblend.unity import extract
from gametoblend.unitypackage import prepare
from tests.fixture import make_fixture
from tests.test_unitypackage import pack


@pytest.mark.parametrize("cutout", [False, True])
def test_compiled_base_uses_independent_channels_without_changing_source_export(tmp_path, cutout):
    src = make_fixture(tmp_path / "source", cutout=cutout)
    stage = tmp_path / "staging"
    stage.mkdir()
    _, root, probe = analyze(src)
    result = extract(root, stage, probe["files"], material_preview=cutout)
    entries = {e["name"]: e for e in result["entries"]}
    spec = json.loads((stage / entries["Survey Beacon"]["spec"]).read_text())
    panel = next(m for m in spec["materials"].values() if m["name"] == "Panel Finish")
    binding = panel["base"]
    assert binding["image"].endswith("-sampled_color")
    decoded = spec["images"][binding["image"]]
    assert decoded["alpha_mode"] == "CHANNEL_PACKED"
    original = entries["Beacon Panels"]
    assert original["file_meta"]["alpha_mode"] == "STRAIGHT"
    assert original["file_meta"]["sha256"] == decoded["sha256"]
    assert original["staged_file"] == decoded["path"]
    if cutout:
        assert panel["opacity"]["texture_alpha"]
    else:
        assert panel["opacity"] is None


def test_editor_package_base_and_emission_use_independent_channels(tmp_path):
    archive = pack(tmp_path / "Fixture.unitypackage", include_list=False)
    stage = tmp_path / "staging"
    stage.mkdir()
    entries, _ = prepare(tmp_path, stage, archive.name, preview=True)
    library, = stage.rglob("materials.json")
    definition, = json.loads(library.read_text())["Lit Panel"]
    assert "spec" in definition
    for binding in (definition["spec"]["base"], definition["spec"]["emission"]["texture"]):
        image = definition["images"][binding["image"]]
        assert image["alpha_mode"] == "CHANNEL_PACKED"
        assert any(e.get("status") == "FILE" and e.get("file_meta", {}).get("sha256") == image["sha256"]
                   for e in entries)
