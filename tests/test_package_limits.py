from io import BytesIO
import tarfile

import pytest

from gametoblend.common import Hold
from gametoblend import unitypackage


GUID = "a" * 32


def package(path, members):
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members:
            item = tarfile.TarInfo(name)
            item.size = len(data)
            archive.addfile(item, BytesIO(data))
    return path


def test_package_binary_member_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_MEMBER_BYTES", 16, raising=False)
    path = package(tmp_path / "single.unitypackage", [(f"{GUID}/asset", b"x" * 17)])
    with pytest.raises(Hold, match="16-byte member payload limit"):
        unitypackage.PackArchive(path)


def test_package_total_limit_counts_unselected_payloads(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_ARCHIVE_BYTES", 16, raising=False)
    path = package(tmp_path / "total.unitypackage", [
        (f"{GUID}/asset", b"x" * 8),
        (f"{GUID}/preview.png", b"x" * 9),
    ])
    with pytest.raises(Hold, match="16-byte archive payload limit"):
        unitypackage.PackArchive(path)


def test_package_text_read_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_BUFFERED_TEXT_BYTES", 16, raising=False)
    path = package(tmp_path / "text.unitypackage", [
        (f"{GUID}/asset", b"x" * 8),
        (f"{GUID}/asset.meta", b"x" * 9),
    ])
    archive = unitypackage.PackArchive(path)
    with pytest.raises(Hold, match="16-byte buffered text limit"):
        archive.read_assets({GUID}, {GUID}, {})


def test_package_accepts_inclusive_limits_and_keeps_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_MEMBER_BYTES", 16, raising=False)
    monkeypatch.setattr(unitypackage, "MAX_ARCHIVE_BYTES", 24, raising=False)
    monkeypatch.setattr(unitypackage, "MAX_BUFFERED_TEXT_BYTES", 8, raising=False)
    data = bytes(range(16))
    meta = b"meta1234"
    path = package(tmp_path / "allowed.unitypackage", [
        (f"{GUID}/asset", data), (f"{GUID}/asset.meta", meta),
    ])
    output = tmp_path / "exact.fbx"
    archive = unitypackage.PackArchive(path)
    assert archive.read_assets({GUID}, set(), {GUID: output}) == {GUID: {"asset.meta": meta}}
    assert output.read_bytes() == data


def test_package_rechecks_payload_limit_before_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_MEMBER_BYTES", 16, raising=False)
    field = f"{GUID}/asset"
    path = package(tmp_path / "changed.unitypackage", [(field, b"x" * 16)])
    archive = unitypackage.PackArchive(path)
    package(path, [(field, b"x" * 17)])
    output = tmp_path / "must-not-copy.fbx"
    with pytest.raises(Hold, match="16-byte member payload limit"):
        archive.read_assets({GUID}, set(), {GUID: output})
    assert not output.exists()


def test_package_limits_number_of_empty_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_TAR_HEADERS", 2, raising=False)
    path = package(tmp_path / "empty.unitypackage", [(str(i), b"") for i in range(3)])
    with pytest.raises(Hold, match="2-header limit"):
        unitypackage.PackArchive(path)


@pytest.mark.parametrize("archive_format", [tarfile.PAX_FORMAT, tarfile.GNU_FORMAT])
def test_package_limits_long_name_metadata(tmp_path, monkeypatch, archive_format):
    monkeypatch.setattr(unitypackage, "MAX_TAR_METADATA_BYTES", 128, raising=False)
    path = tmp_path / "long-name.unitypackage"
    with tarfile.open(path, "w:gz", format=archive_format) as archive:
        item = tarfile.TarInfo("directory/" + "filename" * 20)
        archive.addfile(item, BytesIO())
    with pytest.raises(Hold, match="128-byte tar metadata limit"):
        unitypackage.PackArchive(path)


@pytest.mark.parametrize("archive_format", [tarfile.PAX_FORMAT, tarfile.GNU_FORMAT])
def test_package_accepts_ordinary_long_name_metadata(tmp_path, archive_format):
    path = tmp_path / "long-name-ok.unitypackage"
    with tarfile.open(path, "w:gz", format=archive_format) as archive:
        archive.addfile(tarfile.TarInfo("directory/" + "filename" * 20), BytesIO())
        asset = tarfile.TarInfo(f"{GUID}/asset")
        asset.size = 1
        archive.addfile(asset, BytesIO(b"x"))
    assert unitypackage.PackArchive(path).has_payload == {GUID}


def test_package_limits_total_tar_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(unitypackage, "MAX_TAR_TOTAL_METADATA_BYTES", 256, raising=False)
    path = tmp_path / "names.unitypackage"
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for i in range(2):
            archive.addfile(tarfile.TarInfo(f"directory{i}/" + "filename" * 20), BytesIO())
    with pytest.raises(Hold, match="256-byte total tar metadata limit"):
        unitypackage.PackArchive(path)
