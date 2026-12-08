"""File storage of raw emails and attachments, addressed by the sha256 of their bytes.

A file lives at `root/ab/cd/<sha256>`, where `ab` and `cd` are the first two pairs of hex
digits of its hash. Identical files are stored once. A write goes to a temporary file in the
same folder and is renamed into place, so a reader never sees half a file and two concurrent
writes of the same file both succeed with one file on disk. A put returns only after the file,
the folder entries that lead to it and those of any folder it created are synced to disk, so a
stored hash survives a crash. Errors name the hash only, never the content or the folder.
"""

import hashlib
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from mca_intake.errors import NotFoundError, StorageUnavailable, ValidationFailed

SHA256_HEX: Final = re.compile(r"^[0-9a-f]{64}$")
BLOB_NOT_FOUND: Final = "blob not found"
HASH_MISMATCH: Final = "sha256 does not match the content"


@dataclass(frozen=True, slots=True)
class BlobStore:
    """Files in a folder on disk, each named by the sha256 of its bytes."""

    root: Path

    def path(self, sha256: str) -> Path:
        """Where the file with this hash lives: `root/ab/cd/<sha256>`.

        Raises:
            ValidationFailed: `sha256` is not 64 lowercase hex digits.
        """
        if not SHA256_HEX.fullmatch(sha256):
            raise ValidationFailed("sha256 must be 64 lowercase hex digits")
        return self.root / sha256[:2] / sha256[2:4] / sha256

    def put(self, sha256: str, data: bytes) -> bool:
        """Store `data` under its hash; True when written, False when it was already stored.

        Raises:
            ValidationFailed: the sha256 of `data` is not `sha256`.
            StorageUnavailable: the disk could not be written.
        """
        target = self.path(sha256)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise ValidationFailed(HASH_MISMATCH)
        try:
            written = not target.exists()
            created = _missing_folders(target.parent) if written else []
            if written:
                _write_atomically(target, data)
            # Also on a repeat put: an earlier put may have renamed the file into place and
            # failed before its folder entries reached the disk.
            self._sync_folders(target, created)
        except OSError as err:
            raise StorageUnavailable(f"cannot write blob {sha256}: {type(err).__name__}") from err
        return written

    def exists(self, sha256: str) -> bool:
        """Whether a file with this hash is stored.

        Raises:
            ValidationFailed: `sha256` is not 64 lowercase hex digits.
            StorageUnavailable: the disk could not be read.
        """
        target = self.path(sha256)
        try:
            mode = target.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError as err:
            raise StorageUnavailable(f"cannot check blob {sha256}: {type(err).__name__}") from err
        return stat.S_ISREG(mode)

    def read(self, sha256: str) -> bytes:
        """The bytes stored under `sha256`.

        Raises:
            NotFoundError: no file has this hash.
            StorageUnavailable: the disk could not be read.
        """
        target = self.path(sha256)
        try:
            return target.read_bytes()
        except FileNotFoundError as err:
            raise NotFoundError(BLOB_NOT_FOUND) from err
        except OSError as err:
            raise StorageUnavailable(f"cannot read blob {sha256}: {type(err).__name__}") from err

    def _sync_folders(self, target: Path, created: list[Path]) -> None:
        """Sync the folders from the root down to `target` and the parent of each created folder."""
        folders = {target.parent, target.parent.parent, self.root}
        folders.update(folder.parent for folder in created)
        for folder in sorted(folders, key=lambda folder: len(folder.parts), reverse=True):
            _sync_folder(folder)


def _missing_folders(folder: Path) -> list[Path]:
    """`folder` and its ancestors that do not exist yet, deepest first."""
    missing: list[Path] = []
    while not folder.exists() and folder.parent != folder:
        missing.append(folder)
        folder = folder.parent
    return missing


def _sync_folder(folder: Path) -> None:
    """Flush the entries of `folder` to disk."""
    handle = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _write_atomically(target: Path, data: bytes) -> None:
    """Write `data` to a temporary file next to `target`, then rename it into place."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temp.replace(target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
