"""Private run lifecycle for durable cloud publication (POSIX local storage)."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
from typing import Iterator

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal


def _hex(value: str, length: int) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]+", value) is not None and len(value) == length


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _directory(path: Path, *, create: bool = False) -> None:
    if ".." in path.parts or any(item.is_symlink() for item in (path, *path.parents)):
        raise CheckpointError("Invalid publication storage path.")
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            _sync_directory(path.parent)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
    ):
        raise CheckpointError("Publication storage must be a private directory.")


def _ordinary(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_nlink == 1
        and not info.st_mode & 0o077
    )


class CloudRunStore:
    """One writer per private storage root, with no automatic run adoption.

    A run is sealed only after connector closure, verified cleanup and a
    journal with no unresolved records. An unsealed prior run blocks a new
    publication, including a crash that occurs between verified uploads.
    """

    def __init__(self, workspace_root: Path):
        self.workspace_root = Path(workspace_root).absolute()
        self.root = self.workspace_root / "cloud-publications"
        self._active = False
        self._journal = None

    @contextmanager
    def session(self) -> Iterator[CloudRunStore]:
        if self._active or os.name != "posix":
            raise CheckpointError("Cloud publication requires a private POSIX run store.")
        # Import only in this path; local processing and preview remain portable.
        import fcntl

        descriptor = None
        try:
            _directory(self.workspace_root, create=True)
            _directory(self.root, create=True)
            lock = self.root / ".lock"
            descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            info = os.fstat(descriptor)
            entry = lock.lstat()
            if not _ordinary(info) or (info.st_dev, info.st_ino) != (entry.st_dev, entry.st_ino):
                raise CheckpointError("Invalid publication lock.")
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _sync_directory(self.root)
            self._verify_prior_runs()
        except BaseException as exc:
            if descriptor is not None:
                os.close(descriptor)
            if not isinstance(exc, Exception):
                raise
            raise CheckpointError("Publication storage is unavailable or a prior run needs review.") from None
        self._active = True
        self._journal = None
        try:
            yield self
        finally:
            self._active = False
            self._journal = None
            os.close(descriptor)

    @contextmanager
    def inspection(self) -> Iterator[bool]:
        """Lock existing storage for inspection; never create a run or lock.

        SQLite may perform its normal local rollback recovery on open.
        No publication records or completion markers are changed here.
        """
        if self._active or os.name != "posix":
            raise CheckpointError("Cloud inspection requires inactive POSIX storage.")
        import fcntl

        descriptor = None
        exists = False
        try:
            for path in (self.workspace_root, self.root):
                if ".." in path.parts or any(item.is_symlink() for item in (path, *path.parents)):
                    raise CheckpointError("Invalid publication storage path.")
                try:
                    _directory(path)
                except FileNotFoundError:
                    break
            else:
                lock = self.root / ".lock"
                descriptor = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                info = os.fstat(descriptor)
                entry = lock.lstat()
                if not _ordinary(info) or (info.st_dev, info.st_ino) != (entry.st_dev, entry.st_ino):
                    raise CheckpointError("Invalid publication lock.")
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                exists = True
        except BaseException as exc:
            if descriptor is not None:
                os.close(descriptor)
            if not isinstance(exc, Exception):
                raise
            raise CheckpointError("Publication storage is busy, unavailable or unsafe.") from None
        try:
            yield exists
        finally:
            if descriptor is not None:
                os.close(descriptor)

    @staticmethod
    def _completion_payload(journal: CloudPublicationJournal) -> bytes:
        records = journal.completion_records()
        # A structural seal, not authentication of a malicious same-user edit.
        payload = {
            "version": 1,
            "run_id": journal.run_id,
            "configuration_hash": journal.configuration_hash,
            "verified_operations": sorted(record.intent.operation_id for record in records),
        }
        multi = journal.multi_batch_summary()
        if multi is not None:
            from hashlib import sha256
            payload["multi_context_sha256"] = sha256(journal._context_body.encode("utf-8")).hexdigest()
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @classmethod
    def _verify_seal(cls, journal: CloudPublicationJournal) -> None:
        seal = journal.path.parent / "complete.json"
        if not _ordinary(seal.lstat()):
            raise CheckpointError("Invalid cloud run completion marker.")
        expected = cls._completion_payload(journal)
        if seal.stat().st_size != len(expected) or seal.read_bytes() != expected:
            raise CheckpointError("Cloud run completion marker does not match evidence.")

    def _verify_prior_runs(self) -> None:
        for group in self.root.iterdir():
            if group.name == ".lock":
                continue
            if not _hex(group.name, 64):
                raise CheckpointError("Unexpected entry in publication storage.")
            _directory(group)
            for run in group.iterdir():
                if not _hex(run.name, 32):
                    raise CheckpointError("Unexpected cloud run directory.")
                _directory(run)
                journal = CloudPublicationJournal(run / "journal.sqlite", run.name, group.name)
                self._verify_seal(journal)

    def create(self, run_id: str, configuration_hash: str, *,
               multi_manifest: dict | None = None) -> CloudPublicationJournal:
        if not self._active or self._journal is not None:
            raise CheckpointError("No new cloud run may be allocated.")
        if not _hex(run_id, 32) or not _hex(configuration_hash, 64):
            raise CheckpointError("Invalid cloud run identity.")
        group = self.root / configuration_hash
        run = group / run_id
        try:
            _directory(group, create=True)
            run.mkdir(mode=0o700)  # exclusive; no reuse even if a directory is empty
            _sync_directory(group)
            _directory(run)
            self._journal = CloudPublicationJournal(
                run / "journal.sqlite", run_id, configuration_hash, create=True,
                multi_manifest=multi_manifest,
            )
            return self._journal
        except Exception:
            raise CheckpointError("Unable to allocate durable cloud run storage.") from None

    def complete(self, journal: CloudPublicationJournal) -> None:
        if not self._active or journal is not self._journal:
            raise CheckpointError("Cloud run does not belong to this session.")
        try:
            payload = self._completion_payload(journal)
            seal = journal.path.parent / "complete.json"
            descriptor = os.open(
                seal, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
            )
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            _sync_directory(seal.parent)
            self._verify_seal(journal)
        except Exception:
            raise CheckpointError("Cloud run completion cannot be verified.") from None
