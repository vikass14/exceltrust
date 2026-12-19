"""Validation-bound, session-local cloud publication abstraction.

Not connected to the pipeline or CLI. The caller must own an isolated
workspace and a connected, serial-use Graph connector.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import file_digest
import os
from pathlib import Path
import stat
from threading import Lock
from typing import TYPE_CHECKING, Protocol
from uuid import uuid4

from exceltrust.connectors.remote_folders import (
    RemoteFolderIdentity,
    validate_folder_name,
)
from exceltrust.orchestration.cloud_journal import (
    CloudMutationIntent,
    CloudMutationReceipt,
    CloudPublicationJournal,
)
from exceltrust.exceptions import (
    CheckpointError,
    PipelineError,
    RemoteFolderCreationUncertainError,
    RemotePublicationUncertainError,
    RemoteVerificationError,
)

if TYPE_CHECKING:
    from exceltrust.models import FileMetadata
    from exceltrust.orchestration.workbook_processor import WorkbookProcessingOutcome


class CloudPublicationConnector(Protocol):
    """Required operations of a connected, verification-capable connector."""

    def verify_source(self, source: FileMetadata) -> bool: ...

    def verify_output_folder(self, folder_id: str) -> RemoteFolderIdentity: ...

    def upload(
        self,
        local_path: str | Path,
        folder_id: str,
        filename: str | None = None,
        *,
        expected_checksum: str | None = None,
    ) -> FileMetadata: ...


@dataclass(frozen=True)
class _SourceEvidence:
    provider: str
    drive_id: str = field(repr=False)
    item_id: str = field(repr=False)
    etag: str = field(repr=False)
    name: str = field(repr=False)
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class CloudPublicationPlan:
    """Immutable, in-memory authorization for one validated workbook."""

    publication_id: str
    source: _SourceEvidence = field(repr=False)
    source_snapshot: Path = field(repr=False)
    candidate: Path = field(repr=False)
    filename: str = field(repr=False)
    folder: RemoteFolderIdentity = field(repr=False)
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class CloudPublicationReceipt:
    """Verified connector result; remote identifiers are retained privately."""

    publication_id: str
    filename: str = field(repr=False)
    drive_id: str = field(repr=False)
    folder_id: str = field(repr=False)
    remote_item_id: str = field(repr=False)
    etag: str = field(repr=False)
    sha256: str
    size_bytes: int
    source_checksum: str

    def to_dict(self) -> dict:
        """Minimal reporting evidence, with no paths, IDs, names or URLs."""
        return {
            "publication_id": self.publication_id,
            "publication_state": "verified",
            "source_checksum": self.source_checksum,
            "destination_checksum": self.sha256,
            "destination_size_bytes": self.size_bytes,
        }


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _nonempty(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _valid_checksum(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _provider(metadata: FileMetadata) -> str:
    value = metadata.source_type
    return getattr(value, "value", value)


def _source_evidence(metadata: FileMetadata) -> _SourceEvidence:
    provider = _provider(metadata)
    if (
        provider not in {"sharepoint", "onedrive"}
        or not all(
            _nonempty(value)
            for value in (metadata.drive_id, metadata.remote_item_id, metadata.etag, metadata.name)
        )
        or not _valid_checksum(metadata.sha256)
        or not _positive_int(metadata.size_bytes)
    ):
        raise PipelineError("Cloud source publication evidence is incomplete.")
    return _SourceEvidence(
        provider, metadata.drive_id, metadata.remote_item_id, metadata.etag,
        metadata.name, metadata.sha256, metadata.size_bytes,
    )


def _path_signature(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    )


def _check_file(path: Path, checksum: str, size: int) -> tuple[int, int]:
    """Verify local file bytes and reject simple link/replacement hazards."""
    if not _valid_checksum(checksum) or not _positive_int(size):
        raise PipelineError("Invalid local fingerprint.")
    if ".." in path.parts or path.suffix.lower() != ".xlsx":
        raise PipelineError("Invalid local workbook path.")
    try:
        if any(parent.is_symlink() for parent in path.parents):
            raise PipelineError("Symbolic-link workbook directories are prohibited.")
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_size != size:
            raise PipelineError("Local workbook identity or size is invalid.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                if _path_signature(os.fstat(descriptor)) != _path_signature(before):
                    raise PipelineError("Local workbook changed before verification.")
                actual = file_digest(stream, "sha256").hexdigest()
                if _path_signature(os.fstat(descriptor)) != _path_signature(before):
                    raise PipelineError("Local workbook changed during verification.")
        finally:
            os.close(descriptor)
        if (
            actual != checksum
            or _path_signature(path.lstat()) != _path_signature(before)
            or any(parent.is_symlink() for parent in path.parents)
        ):
            raise PipelineError("Local workbook checksum or identity changed.")
        return before.st_dev, before.st_ino
    except OSError:
        raise PipelineError("Local workbook could not be verified.") from None


class CloudPublisher:
    """Prepare and publish one-use plans using a verified cloud connector.

    prepare() performs only local reads and remote verification reads.
    publish() is deliberately not integrated with an executor yet.
    A possibly executed upload blocks further publication in this instance.
    """

    def __init__(
        self,
        connector: CloudPublicationConnector,
        *,
        journal: CloudPublicationJournal | None = None,
    ):
        self._connector = connector
        # Optional only to preserve isolated, pre-integration unit callers.
        # A cloud executor must always supply a durable journal.
        self._journal = journal
        self._plans: dict[str, CloudPublicationPlan] = {}
        self._reserved: set[tuple[str, str, str]] = set()
        self._attempted: set[str] = set()
        self._blocked = False
        self._lock = Lock()

    @property
    def blocked(self) -> bool:
        return self._blocked

    def _require_available(self) -> None:
        if self._blocked:
            raise RemotePublicationUncertainError(
                "A prior publication requires reconciliation before further writes."
            )

    def _folder(self, folder_id: str) -> RemoteFolderIdentity:
        record = self._connector.verify_output_folder(folder_id)
        if (
            not isinstance(record, RemoteFolderIdentity)
            or record.item_id != folder_id
            or not all(_nonempty(v) for v in (record.drive_id, record.parent_id, record.name))
        ):
            raise PipelineError("Output folder verification returned invalid evidence.")
        return record

    def _check_plan(self, plan: CloudPublicationPlan, source: FileMetadata) -> None:
        if _source_evidence(source) != plan.source:
            raise PipelineError("Cloud source evidence changed.")
        original = _check_file(
            plan.source_snapshot, plan.source.sha256, plan.source.size_bytes,
        )
        candidate = _check_file(plan.candidate, plan.sha256, plan.size_bytes)
        if original == candidate:
            raise PipelineError("Source snapshot and candidate must be distinct files.")
        if self._folder(plan.folder.item_id) != plan.folder:
            raise PipelineError("Output folder evidence changed.")
        if self._connector.verify_source(source) is not True:
            raise PipelineError("Cloud source version could not be verified.")
        if _source_evidence(source) != plan.source:
            raise PipelineError("Cloud source evidence changed during verification.")

    def prepare(
        self,
        source: FileMetadata,
        outcome: WorkbookProcessingOutcome,
        folder_id: str,
        filename: str,
    ) -> CloudPublicationPlan:
        """Bind an accepted workbook to a verified destination without uploading."""
        with self._lock:
            self._require_available()
            try:
                if outcome.can_publish is not True:
                    raise PipelineError("Rejected workbook cannot be published.")
                name = validate_folder_name(filename)
                if Path(name).suffix.lower() != ".xlsx":
                    raise PipelineError("Only .xlsx outputs can be published.")
                evidence = _source_evidence(source)
                if (
                    outcome.source_checksum != evidence.sha256
                    or outcome.source_size_bytes != evidence.size_bytes
                ):
                    raise PipelineError("Processing outcome does not match the cloud source.")
                folder = self._folder(folder_id)
                if folder.drive_id == evidence.drive_id and folder.item_id == evidence.item_id:
                    raise PipelineError("Source identity cannot be a publication destination.")
                key = (folder.drive_id, folder.item_id, name.casefold())
                if key in self._reserved:
                    raise PipelineError("Publication target is already reserved in this session.")
                plan = CloudPublicationPlan(
                    publication_id=uuid4().hex,
                    source=evidence,
                    source_snapshot=Path(outcome.source).absolute(),
                    candidate=Path(outcome.destination).absolute(),
                    filename=name,
                    folder=folder,
                    sha256=outcome.destination_checksum,
                    size_bytes=outcome.destination_size_bytes,
                )
                self._check_plan(plan, source)
                if self._journal is not None:
                    self._journal.register(CloudMutationIntent.for_plan(plan))
                self._reserved.add(key)
                self._plans[plan.publication_id] = plan
                return plan
            except Exception:
                raise PipelineError("Cloud publication preparation failed.") from None

    @staticmethod
    def _receipt(plan: CloudPublicationPlan, result: FileMetadata) -> CloudPublicationReceipt:
        if (
            _provider(result) != plan.source.provider
            or result.drive_id != plan.folder.drive_id
            or not _nonempty(result.remote_item_id)
            or result.remote_item_id == plan.folder.item_id
            or (
                result.drive_id == plan.source.drive_id
                and result.remote_item_id == plan.source.item_id
            )
            or not _nonempty(result.etag)
            or result.name != plan.filename
            or not _positive_int(result.size_bytes)
            or result.size_bytes != plan.size_bytes
            or result.sha256 != plan.sha256
        ):
            raise RemoteVerificationError("Connector returned inconsistent publication evidence.")
        return CloudPublicationReceipt(
            publication_id=plan.publication_id, filename=plan.filename,
            drive_id=result.drive_id, folder_id=plan.folder.item_id,
            remote_item_id=result.remote_item_id, etag=result.etag,
            sha256=result.sha256, size_bytes=result.size_bytes,
            source_checksum=plan.source.sha256,
        )

    def publish(
        self,
        plan: CloudPublicationPlan,
        source: FileMetadata,
    ) -> CloudPublicationReceipt:
        """Publish a session-owned plan once; never retry uncertain mutations."""
        with self._lock:
            self._require_available()
            if (
                not isinstance(plan, CloudPublicationPlan)
                or self._plans.get(plan.publication_id) is not plan
                or plan.publication_id in self._attempted
            ):
                raise PipelineError("Publication plan is invalid or already attempted.")

            try:
                self._check_plan(plan, source)
            except Exception:
                raise PipelineError("Pre-publication verification failed.") from None

            if self._journal is not None:
                try:
                    self._journal.begin(CloudMutationIntent.for_plan(plan))
                except BaseException:
                    # No remote write is attempted when the durable claim
                    # fails or its persistence outcome is uncertain.
                    self._blocked = True
                    raise
            self._attempted.add(plan.publication_id)
            confirmed = False
            try:
                result = self._connector.upload(
                    plan.candidate, plan.folder.item_id, plan.filename,
                    expected_checksum=plan.sha256,
                )
                confirmed = True
                receipt = self._receipt(plan, result)
                # Upload verifies remote content. Recheck source, local
                # evidence and output folder before returning a receipt.
                self._check_plan(plan, source)
                if self._journal is not None:
                    self._journal.confirm(CloudMutationReceipt.for_file(receipt))
                return receipt
            except BaseException as exc:
                self._blocked = True
                if self._journal is not None:
                    try:
                        self._journal.mark_uncertain(plan.publication_id)
                    except CheckpointError:
                        # The durable attempting or verified record remains
                        # authoritative; never retry the remote operation.
                        pass
                if not isinstance(exc, Exception):
                    raise
                if confirmed or isinstance(exc, RemoteVerificationError):
                    raise RemoteVerificationError(
                        "Cloud publication could not be fully verified; reconcile the destination."
                    ) from None
                if isinstance(exc, RemoteFolderCreationUncertainError):
                    raise RemoteFolderCreationUncertainError(
                        "A remote folder operation requires reconciliation."
                    ) from None
                raise RemotePublicationUncertainError(
                    "Cloud publication outcome is unresolved; reconcile before retrying."
                ) from None
