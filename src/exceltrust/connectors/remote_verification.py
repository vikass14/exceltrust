"""Independent, read-only verification of a remotely published file."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import file_digest
import os
from pathlib import Path
import shutil
import stat
from tempfile import TemporaryDirectory, gettempdir
from typing import Callable

from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.exceptions import RemoteVerificationError


DEFAULT_RESERVE_BYTES = 64 * 1024 * 1024


def _id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in {".", ".."}
        and all(c.isprintable() and not c.isspace() and c not in "/\\?#%" for c in value)
    )


def _text(value: object) -> bool:
    return (
        isinstance(value, str) and bool(value)
        and value == value.strip() and all(c.isprintable() for c in value)
    )


def _checksum(value: object) -> bool:
    return (
        isinstance(value, str) and len(value) == 64
        and all(c in "0123456789abcdef" for c in value)
    )


def _signature(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    )


def check_verification_capacity(
    size_bytes: int,
    *,
    max_bytes: int,
    reserve_bytes: int = DEFAULT_RESERVE_BYTES,
    temporary_root: str | Path | None = None,
) -> None:
    """Assess storage before any upload mutation, without creating a file."""
    if (
        type(size_bytes) is not int or type(max_bytes) is not int
        or not 0 < size_bytes <= max_bytes
        or type(reserve_bytes) is not int or reserve_bytes < 0
    ):
        raise RemoteVerificationError("Invalid verification storage requirement.")
    try:
        root = Path(temporary_root if temporary_root is not None else gettempdir()).resolve(strict=True)
        if not root.is_dir() or shutil.disk_usage(root).free < size_bytes + reserve_bytes:
            raise RemoteVerificationError("Insufficient or unavailable verification storage.")
    except OSError:
        raise RemoteVerificationError("Verification storage could not be assessed.") from None


@dataclass(frozen=True)
class RemoteFileExpectation:
    """Expected identity from the completed upload, bound to original bytes."""

    folder: RemoteFolderIdentity = field(repr=False)
    item_id: str = field(repr=False)
    filename: str = field(repr=False)
    etag: str = field(repr=False)
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class RemoteVerificationEvidence:
    """Verified version, content fingerprint and cleanup outcome."""

    expected: RemoteFileExpectation = field(repr=False)
    sha256: str
    size_bytes: int
    cleanup_verified: bool

    def to_dict(self) -> dict:
        return {
            "remote_verification": "verified",
            "destination_checksum": self.sha256,
            "destination_size_bytes": self.size_bytes,
            "verification_cleanup": "verified" if self.cleanup_verified else "not_verified",
        }


class RemotePublicationVerifier:
    """Validate remote metadata, isolated read-back bytes, and metadata again.

    No mutation, repair, retry, adoption or deletion of remote files is performed.
    The supplied download operation must enforce its own authenticated transfer
    and byte limit. Free-space checks are advisory, not an allocation reservation.
    """

    def __init__(
        self,
        *,
        read_item: Callable[[str, str], dict],
        download: Callable[[Path], None],
        verify_folder: Callable[[str], RemoteFolderIdentity],
        max_bytes: int,
        reserve_bytes: int = DEFAULT_RESERVE_BYTES,
        temporary_root: str | Path | None = None,
    ):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        if type(reserve_bytes) is not int or reserve_bytes < 0:
            raise ValueError("reserve_bytes must be a nonnegative integer")
        self._read_item = read_item
        self._download = download
        self._verify_folder = verify_folder
        self.max_bytes = max_bytes
        self.reserve_bytes = reserve_bytes
        self._root = Path(temporary_root if temporary_root is not None else gettempdir())

    def _check_size(self, size_bytes: int) -> None:
        if type(size_bytes) is not int or not 0 < size_bytes <= self.max_bytes:
            raise RemoteVerificationError("Verification size is outside permitted limits.")

    def _check_capacity(self, directory: Path, size_bytes: int) -> None:
        self._check_size(size_bytes)
        try:
            if shutil.disk_usage(directory).free < size_bytes + self.reserve_bytes:
                raise RemoteVerificationError("Insufficient space for remote verification.")
        except OSError:
            raise RemoteVerificationError("Verification storage could not be assessed.") from None

    def ensure_capacity(self, size_bytes: int) -> None:
        """Read-only pre-upload storage check."""
        check_verification_capacity(
            size_bytes, max_bytes=self.max_bytes,
            reserve_bytes=self.reserve_bytes, temporary_root=self._root,
        )

    def _validate_expectation(self, expected: RemoteFileExpectation) -> None:
        self._check_size(expected.size_bytes)
        folder = expected.folder
        if (
            not isinstance(folder, RemoteFolderIdentity)
            or not all(_id(v) for v in (folder.drive_id, folder.item_id, folder.parent_id, expected.item_id))
            or expected.item_id in {folder.item_id, folder.parent_id}
            or not _text(expected.filename)
            or expected.filename in {".", ".."}
            or "/" in expected.filename or "\\" in expected.filename
            or not _text(expected.etag)
            or not _checksum(expected.sha256)
        ):
            raise RemoteVerificationError("Invalid expected remote publication identity.")

    def _check_folder(self, expected: RemoteFileExpectation) -> None:
        if self._verify_folder(expected.folder.item_id) != expected.folder:
            raise RemoteVerificationError("Destination folder identity changed.")

    def _check_metadata(self, expected: RemoteFileExpectation) -> None:
        item = self._read_item(expected.folder.drive_id, expected.item_id)
        if not isinstance(item, dict):
            raise RemoteVerificationError("Remote publication metadata is invalid.")
        parent = item.get("parentReference")
        if (
            item.get("id") != expected.item_id
            or item.get("name") != expected.filename
            or item.get("eTag") != expected.etag
            or type(item.get("size")) is not int
            or item.get("size") != expected.size_bytes
            or not isinstance(item.get("file"), dict)
            or any(key in item for key in ("remoteItem", "folder", "deleted", "package", "root"))
            or not isinstance(parent, dict)
            or parent.get("id") != expected.folder.item_id
            or parent.get("driveId") != expected.folder.drive_id
        ):
            raise RemoteVerificationError("Remote publication metadata differs from expectation.")

    @staticmethod
    def _directory_identity(directory: Path) -> tuple[int, int]:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise RemoteVerificationError("Verification workspace is not an ordinary directory.")
        if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise RemoteVerificationError("Verification workspace permissions are unsafe.")
        return info.st_dev, info.st_ino

    @staticmethod
    def _readback_checksum(path: Path, expected_size: int) -> str:
        before = path.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_size != expected_size
        ):
            raise RemoteVerificationError("Verification file identity or size is invalid.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                if _signature(os.fstat(descriptor)) != _signature(before):
                    raise RemoteVerificationError("Verification bytes changed before hashing.")
                actual = file_digest(stream, "sha256").hexdigest()
                if _signature(os.fstat(descriptor)) != _signature(before):
                    raise RemoteVerificationError("Verification bytes changed while hashing.")
        finally:
            os.close(descriptor)
        if _signature(path.lstat()) != _signature(before):
            raise RemoteVerificationError("Verification file changed after hashing.")
        return actual

    def verify(self, expected: RemoteFileExpectation) -> RemoteVerificationEvidence:
        """Return evidence only after all checks and confirmed local cleanup."""
        try:
            self._validate_expectation(expected)
            self._check_folder(expected)
            self._check_metadata(expected)
            root = self._root.resolve(strict=True)
            with TemporaryDirectory(prefix="exceltrust-verify-", dir=root) as directory:
                workspace = Path(directory)
                identity = self._directory_identity(workspace)
                self._check_capacity(workspace, expected.size_bytes)
                # Never use a remote-supplied name as a local path.
                verification_path = workspace / "readback.bin"
                self._download(verification_path)
                if self._directory_identity(workspace) != identity:
                    raise RemoteVerificationError("Verification workspace was replaced.")
                actual = self._readback_checksum(verification_path, expected.size_bytes)
                if actual != expected.sha256:
                    raise RemoteVerificationError("Remote content checksum differs from expectation.")
                self._check_metadata(expected)
                self._check_folder(expected)
                if self._directory_identity(workspace) != identity:
                    raise RemoteVerificationError("Verification workspace was replaced.")
            if workspace.exists() or workspace.is_symlink():
                raise RemoteVerificationError("Verification workspace cleanup was not confirmed.")
            return RemoteVerificationEvidence(expected, actual, expected.size_bytes, True)
        except Exception:
            # Fail closed and do not log any Graph payload, path or credential.
            raise RemoteVerificationError(
                "Remote publication integrity verification failed; inspect destination."
            ) from None
