"""Implementer's unit tests of the file storage: put, read, atomic writes, errors."""

import hashlib
from pathlib import Path

import pytest

from mca_intake.errors import StorageUnavailable, ValidationFailed
from mca_intake.services import blobs
from mca_intake.services.blobs import BlobStore

DATA = b"%PDF-1.7 synthetic statement"
SHA = hashlib.sha256(DATA).hexdigest()


def files_under(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


@pytest.mark.parametrize("bad", ["ABC", "g" * 64, SHA.upper(), "../" + SHA[3:]])
def test_a_hash_that_is_not_64_lowercase_hex_digits_is_refused(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValidationFailed):
        BlobStore(tmp_path).read(bad)


def test_a_disk_error_on_write_is_transient_and_leaves_no_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Path, target: Path) -> Path:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", fail)
    store = BlobStore(tmp_path)

    with pytest.raises(StorageUnavailable) as raised:
        store.put(SHA, DATA)

    assert SHA in str(raised.value)
    assert str(tmp_path) not in str(raised.value)
    assert files_under(tmp_path) == []


def record_synced_folders(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    synced: list[Path] = []
    monkeypatch.setattr(blobs, "_sync_folder", synced.append)
    return synced


def test_a_new_put_syncs_the_folders_down_to_the_file_and_every_created_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "a" / "blobs"
    store = BlobStore(root)
    synced = record_synced_folders(monkeypatch)

    store.put(SHA, DATA)

    target = store.path(SHA)
    assert set(synced) == {target.parent, target.parent.parent, root, root.parent, tmp_path}


def test_a_failed_folder_sync_is_transient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(folder: Path) -> None:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(blobs, "_sync_folder", fail)

    with pytest.raises(StorageUnavailable):
        BlobStore(tmp_path).put(SHA, DATA)


def test_a_disk_error_on_read_is_transient(tmp_path: Path) -> None:
    store = BlobStore(tmp_path)
    store.path(SHA).mkdir(parents=True)

    with pytest.raises(StorageUnavailable):
        store.read(SHA)


def test_exists_is_true_only_for_a_stored_file(tmp_path: Path) -> None:
    store = BlobStore(tmp_path)
    assert store.exists(SHA) is False

    store.put(SHA, DATA)

    assert store.exists(SHA) is True


def test_exists_is_false_when_a_file_blocks_the_folder_path(tmp_path: Path) -> None:
    root = tmp_path / "file"
    root.write_bytes(b"not a folder")

    assert BlobStore(root).exists(SHA) is False


def test_exists_refuses_a_hash_that_is_not_hex(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailed):
        BlobStore(tmp_path).exists("AB" * 32)


def test_a_disk_error_on_exists_is_transient_and_names_the_hash_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: Path, **_: object) -> None:
        raise PermissionError(13, "denied", str(self))

    monkeypatch.setattr(Path, "stat", fail)

    with pytest.raises(StorageUnavailable) as raised:
        BlobStore(tmp_path).exists(SHA)

    assert str(raised.value) == f"cannot check blob {SHA}: PermissionError"
