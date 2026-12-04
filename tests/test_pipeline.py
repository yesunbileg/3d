import json
from pathlib import Path

import pytest

from gametoblend.analyzer import analyze
from gametoblend.common import file_hash
from gametoblend.learning import Experience, METHODS
from gametoblend.pipeline import RECOVERY_MODEL, run
from tests.fixture import make_fixture


NOTE = "Original procedural regression assets created by tests/fixture.py"


@pytest.mark.parametrize("recipe", list(METHODS))
def test_unity_round_trip(tmp_path, recipe):
    source = make_fixture(tmp_path / "Unity Beacon")
    bundle = source / "beacons.bundle"
    original_hash = file_hash(bundle)
    db = tmp_path / "memory" / "Experience.sqlite"
    library, index = run(
        source, tmp_path / "out", db, NOTE, recipe=recipe,
        recovery=recipe == "pack-images-v1" and RECOVERY_MODEL.is_file(), timeout=180,
    )
    assert file_hash(bundle) == original_hash
    assert index["summary"] == {"READY": 2, "FILE": 3, "HOLD": 1}
    assert index["profile"]["unity_versions"] == ["2021.3.0f1"]
    assert (library / "blender_assets.cats.txt").is_file()
    assert json.loads((library / "asset_index.json").read_text()) == index
    records = {row["name"]: row for row in index["entries"]}
    for name in ("Survey Beacon", "Calibration Beacon"):
        asset = records[name]
        assert asset["recipe"] == recipe
        assert asset["status"] == "READY"
        assert "packed_images" in asset["qa"]
        assert (library / asset["preview"]).is_file()
        assert file_hash(library / asset["file"]) == asset["sha256"]
        assert len({tuple(ref["container_chain"]) for ref in asset["dependencies"].values()}) == 2
        assert any(edge["link"] == "_MainTex" for edge in asset["edges"])
    rig = records["Calibration Beacon"]
    assert {"bind_pose", "action_playback", "skin_weights", "action_binding", "curve_interpolation"} <= set(rig["qa"])
    assert any(edge["link"] == "legacy_clip" for edge in rig["edges"])
    assert "Unity PathID 999" in records["Incomplete Beacon"]["reasons"][0]
    assert (library / records["Incomplete Beacon"]["report"]).is_file()
    assert records["Signal Tone Alias"]["duplicate_of"] == records["Signal Tone"]["id"]
    assert records["Signal Tone"]["file"] == records["Signal Tone Alias"]["file"]
    assert (library / records["Signal Tone"]["file"]).read_bytes().startswith(b"RIFF")
    if "recovery" in index:
        assert index["recovery"]["status"] == "HOLD"
        assert any(Path(file).suffix == ".fbx" for export in index["recovery"]["exports"] for file in export["files"])
    assert Experience(db).inspect()["outcomes"] == [{"method": recipe, "outcome": "PASS", "count": 2}]


def test_unknown_and_selected_file(tmp_path):
    src = make_fixture(tmp_path / "input")
    unsupported = src / "unrelated.txt"
    unsupported.write_text("Not a Unity file")
    assert analyze(unsupported)[2]["engine"] == "unknown"
    path, index = run(unsupported, tmp_path / "out", tmp_path / "history.db", NOTE)
    assert index["summary"] == {"READY": 0, "FILE": 0, "HOLD": 1}
    assert not list(path.rglob("*.blend"))
    selected = analyze(src / "beacons.bundle")[2]
    assert selected["engine"] == "unity"
    assert selected["selected_file"] == "beacons.bundle"


def test_qualified_methods_reuse_training(tmp_path):
    db = Experience(tmp_path / "history.sqlite")
    baseline, candidate = "pack-images-v1", "pack-all-v1"
    spec, toolchain, revision = "unity-2021-opaque", "test-toolchain", "v1"
    assert db.compatible(spec, toolchain, revision) == [baseline]
    db.qualify(toolchain, revision, {candidate: {"fixture": "test"}})
    assert db.compatible(spec, toolchain, revision) == [baseline, candidate]
    db.record(
        "check", {"engine": "unity", "profile": {}}, tmp_path,
        [("check", "asset-id", spec, baseline, "FAIL", "test pack failure"),
         ("check", "asset-id", spec, candidate, "PASS", "test validated fallback")],
    )
    reopened = Experience(db.path)
    assert reopened.compatible(spec, toolchain, revision) == [candidate, baseline]
    assert reopened.compatible(spec, toolchain, "v2") == [baseline]
    assert reopened.compatible(spec, "other-toolchain", revision) == [baseline]
    assert reopened.compatible("other-fixture", toolchain, revision) == [baseline, candidate]


def test_input_permission_and_output_location(tmp_path):
    source = make_fixture(tmp_path / "input")
    with pytest.raises(ValueError, match="permission"):
        run(source, tmp_path / "out", tmp_path / "history.db", " ")
    with pytest.raises(ValueError, match="outside the input"):
        run(source, source / "library", tmp_path / "history.db", NOTE)


def test_source_index_preserves_clip_links_without_exports(tmp_path):
    from gametoblend.indexing import source_index

    source = make_fixture(tmp_path / "input")
    index = source_index(source)
    entries = {entry["name"]: entry for entry in index["entries"]}
    calibration = entries["Calibration Beacon"]
    clip = entries["Lift Signal"]
    assert calibration["status"] == "SOURCE_PASS"
    assert calibration["clip_ids"] == [clip["id"]]
    assert calibration["next_tool"] == "Blender"
    assert entries["Incomplete Beacon"]["diagnostics"][0]["code"] == "source_dependency"
    assert all("file" not in entry and "spec" not in entry and "staged_file" not in entry for entry in index["entries"])


def test_custom_material_preview_has_explicit_status(tmp_path):
    source = make_fixture(tmp_path / "input", shader_name="Fixture/Custom Opaque")
    args = (source, tmp_path / "out", tmp_path / "history.db", NOTE)
    _, strict = run(*args, only="Survey Beacon")
    assert strict["summary"]["HOLD"] == 1
    library, preview = run(*args, only="Survey Beacon", material_preview=True)
    assert preview["summary"]["READY"] == 0
    assert preview["summary"]["PREVIEW"] == 1
    entry = preview["entries"][0]
    assert entry["status"] == "PREVIEW"
    assert entry["material_approximations"][0]["base_texture_slot"] == "_MainTex"
    assert "packed_images" in entry["qa"]
    assert file_hash(library / entry["file"]) == entry["sha256"]
    _, missing = run(*args, only="Incomplete Beacon", material_preview=True)
    assert missing["summary"]["HOLD"] == 1



def test_compiled_unity_packed_metallic_preview(tmp_path):
    source = make_fixture(tmp_path / "input", packed_pbr=True)
    library, preview = run(source, tmp_path / "out", tmp_path / "history.db", NOTE,
                           only="Survey Beacon", material_preview=True)
    entry, = preview["entries"]
    assert entry["status"] == "PREVIEW", entry.get("reasons")
    assert {"metallic_red_channel", "smoothness_alpha_channel"} <= set(entry["qa"])
    mapping, = entry["material_approximations"]
    assert mapping["roughness"]["texture_slot"] == "_MetallicGlossMap"
    assert mapping["roughness"]["scale"] == pytest.approx(0.35)
    assert file_hash(library / entry["file"]) == entry["sha256"]
