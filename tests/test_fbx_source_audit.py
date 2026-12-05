import pytest

from gametoblend.common import file_hash, read
from gametoblend.unitypackage import prepare
from tests.test_unitypackage import MODEL, pack


def prepare_models(tmp_path, archive, source_files, **options):
    staging = tmp_path / "staging"
    staging.mkdir()
    entries, inventory = prepare(
        archive.parent, staging, archive.name, external=source_files, **options
    )
    return (
        [entry for entry in entries if entry["source"]["class"] == "FBX"],
        inventory,
        staging,
    )


def test_embedded_and_companion_fbx_are_preserved_and_staged(tmp_path):
    archive = pack(
        tmp_path / "Trial.unitypackage",
        include_list=False,
        assets={
            MODEL: ("Assets/Embedded.fbx", b"embedded fixture bytes"),
            "2" * 32: ("Assets/Another.fbx", b"another embedded fixture"),
        },
    )
    companion = tmp_path / "SourceFiles"
    companion.mkdir()
    external = companion / "Companion.FBX"
    external.write_bytes(b"external fixture bytes")

    models, inventory, staging = prepare_models(tmp_path, archive, companion, preview=True)

    assert [entry["name"] for entry in models] == ["Another", "Embedded", "Companion"]
    assert inventory["FBX"] == 2
    assert inventory["ExternalFBX"] == 1
    assert len({entry["id"] for entry in models}) == 3
    expected = {
        "Another": b"another embedded fixture",
        "Embedded": b"embedded fixture bytes",
        "Companion": b"external fixture bytes",
    }
    for entry in models:
        assert entry["status"] == "BUILD"
        staged = staging / read(staging / entry["spec"])["fbx"]
        assert staged.read_bytes() == expected[entry["name"]]
        assert entry["source"]["sha256"] == file_hash(staged)
    assert models[1]["source"]["guid"] == MODEL
    assert models[2]["source"]["version"] == "External SourceFiles"


def test_filter_can_select_embedded_with_unrelated_companion_present(tmp_path):
    archive = pack(
        tmp_path / "Trial.unitypackage",
        include_list=False,
        assets={MODEL: ("Assets/Embedded.fbx", b"embedded fixture bytes")},
    )
    companion = tmp_path / "SourceFiles"
    companion.mkdir()
    (companion / "Companion.fbx").write_bytes(b"external fixture bytes")

    models, _, _ = prepare_models(tmp_path, archive, companion, only="Embedded", index_only=True)

    assert [(entry["name"], entry["status"]) for entry in models] == [("Embedded", "INDEXED")]


@pytest.mark.parametrize("filter_name", [None, "Assets/Fixture/Nested"])
def test_material_list_collision_between_embedded_and_companion_is_not_guessed(
    tmp_path, filter_name
):
    archive = pack(
        tmp_path / "Trial.unitypackage",
        assets={MODEL: ("Assets/Fixture/Nested/TrialScanner.fbx", b"embedded")},
    )
    companion = tmp_path / "SourceFiles"
    companion.mkdir()
    (companion / "TrialScanner.fbx").write_bytes(b"external")

    models, _, _ = prepare_models(tmp_path, archive, companion, only=filter_name, index_only=True)

    assert len(models) == (1 if filter_name else 2)
    for model in models:
        assert model["status"] == "HOLD"
        assert "matches multiple FBX" in model["reasons"][0]


def test_same_path_without_material_list_keeps_separate_provenance(tmp_path):
    archive = pack(
        tmp_path / "Trial.unitypackage",
        include_list=False,
        assets={MODEL: ("Models/Common.fbx", b"embedded")},
    )
    companion = tmp_path / "SourceFiles"
    (companion / "Models").mkdir(parents=True)
    (companion / "Models" / "Common.fbx").write_bytes(b"external")

    models, _, _ = prepare_models(tmp_path, archive, companion, index_only=True)

    assert len(models) == 2
    assert len({entry["id"] for entry in models}) == 2
    assert all(entry["status"] == "INDEXED" for entry in models)
    assert models[0]["source"]["guid"] == MODEL
    assert models[1]["source"]["version"] == "External SourceFiles"
