from io import BytesIO
from pathlib import Path
import tarfile

import pytest

from gametoblend.common import read
from gametoblend.unitypackage import prepare
from tests.test_unitypackage import CASING, MODEL, ORDER, PANEL, make_fbx, pack
from gametoblend.pipeline import run


@pytest.mark.parametrize("index_only", [True, False])
def test_embedded_and_distinct_external_fbx_both_survive(tmp_path, index_only):
    archive = pack(tmp_path / "Pack.unitypackage", assets={MODEL: ("Assets/TrialScanner.fbx", b"embedded")})
    companions = tmp_path / "SourceFiles"
    companions.mkdir()
    (companions / "Accessory.fbx").write_bytes(b"external")
    stage = tmp_path / "stage"
    stage.mkdir()
    entries, inventory = prepare(tmp_path, stage, archive.name, external=companions, index_only=index_only, preview=True)
    models = {row["name"]: row for row in entries if row["source"]["class"] == "FBX"}
    assert set(models) == {"TrialScanner", "Accessory"}
    assert inventory["FBX"] == inventory["ExternalFBX"] == 1
    assert models["TrialScanner"]["source"]["guid"] == MODEL
    assert models["Accessory"]["source"]["version"] == "External SourceFiles"
    assert {row["status"] for row in models.values()} == {"INDEXED" if index_only else "BUILD"}
    if not index_only:
        for label, payload in [("TrialScanner", b"embedded"), ("Accessory", b"external")]:
            spec = read(stage / models[label]["spec"])
            assert (stage / spec["fbx"]).read_bytes() == payload


@pytest.mark.parametrize("index_only", [True, False])
@pytest.mark.parametrize("identical", [True, False])
def test_cross_source_same_name_dedupes_only_for_exact_bytes(tmp_path, index_only, identical):
    # No MaterialList: the same-name collision is itself material to reporting.
    archive = pack(tmp_path / "Pack.unitypackage", include_list=False,
                   assets={MODEL: ("Assets/TrialScanner.fbx", b"embedded")})
    companions = tmp_path / "SourceFiles"
    companions.mkdir()
    (companions / "trialscanner.FBX").write_bytes(b"embedded" if identical else b"external")
    stage = tmp_path / "stage"
    stage.mkdir()
    entries, _ = prepare(tmp_path, stage, archive.name, external=companions, index_only=index_only, preview=True)
    models = [row for row in entries if row["source"]["class"] == "FBX"]
    if identical:
        [primary] = models
        assert primary["source"]["guid"] == MODEL
        assert primary["status"] == ("INDEXED" if index_only else "BUILD")
        [alias] = primary["source_aliases"]
        assert alias["asset_path"] == "trialscanner.FBX"
        assert alias["sha256"] == primary["source"]["sha256"]
    else:
        assert len(models) == 2
        assert all(row["status"] == "HOLD" and "different bytes" in row["reasons"][0] for row in models)


def test_package_with_unrelated_external_fbx_publishes_both_models(tmp_path):
    original = make_fbx(tmp_path / "generated", ("Placeholder A", "Placeholder B"))
    archive = pack(tmp_path / "Pack.unitypackage", original)
    companions = tmp_path / "SourceFiles"
    companions.mkdir()
    (companions / "Accessory.fbx").write_bytes(original.read_bytes())
    (companions / "MaterialList.txt").write_text(ORDER.replace("TrialScanner", "Accessory"), encoding="utf-8")
    _, index = run(archive, tmp_path / "out", tmp_path / "history.db", "Synthetic FBX only",
                   source_files=companions, material_preview=True, timeout=120)
    models = {row["name"]: row for row in index["entries"] if row["source"]["class"] == "FBX"}
    assert set(models) == {"TrialScanner", "Accessory"}
    assert all(row["status"] == "PREVIEW" and Path(row["file"]).suffix == ".blend" for row in models.values())
    for row in models.values():
        actual = row["material_bindings"]["ScannerSurface"]
        assert actual["method"] == "MaterialList exact mesh"
        assert [row["dependencies"][uid]["guid"] for uid in actual["slots"]] == [PANEL, CASING]
    assert models["TrialScanner"]["material_list"]["source"] == "Assets/Fixture/MaterialList.txt"
    assert models["Accessory"]["material_list"]["source"] == "MaterialList.txt"


@pytest.mark.parametrize("index_only", [True, False])
def test_missing_embedded_payload_does_not_hide_same_named_companion(tmp_path, index_only):
    archive = pack(tmp_path / "Pack.unitypackage", assets={MODEL: ("Assets/TrialScanner.fbx", b"omit")})
    temp = BytesIO()
    with tarfile.open(archive) as source, tarfile.open(fileobj=temp, mode="w:gz") as output:
        for member in source:
            if member.name != f"{MODEL}/asset":
                output.addfile(member, source.extractfile(member))
    archive.write_bytes(temp.getvalue())
    companions = tmp_path / "SourceFiles"
    companions.mkdir()
    (companions / "TrialScanner.fbx").write_bytes(b"the only supplied document")
    stage = tmp_path / "stage"
    stage.mkdir()
    entries, _ = prepare(tmp_path, stage, archive.name, external=companions, index_only=index_only, preview=True)
    rows = {entry["source"]["version"]: entry for entry in entries if entry["source"]["class"] == "FBX"}
    assert rows["Unity editor package"]["status"] == "HOLD"
    assert "no model payload" in rows["Unity editor package"]["reasons"][0]
    assert rows["External SourceFiles"]["status"] == ("INDEXED" if index_only else "BUILD")
    assert "source_aliases" not in rows["External SourceFiles"]
