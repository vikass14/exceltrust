"""Durable, fail-closed cloud mutation journal for a single run.

SQLite serializes writers. No remote mutations occur in this module.
The journal must be stored in a private, persistent local directory.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import sqlite3
import stat
from typing import TYPE_CHECKING, Iterator

from exceltrust.connectors.remote_folders import RemoteFolderIdentity, validate_folder_name
from exceltrust.exceptions import CheckpointError

if TYPE_CHECKING:
    from exceltrust.orchestration.cloud_publisher import CloudPublicationPlan, CloudPublicationReceipt


_VERSION = "1"
_STATES = frozenset({"prepared", "attempting", "verified", "uncertain"})

DERIVED_TARGETS = {
    "merged": ("merged_outputs", "merged.xlsx"),
    "duplicates": ("duplicates_outputs", "duplicates.xlsx"),
    "long": ("long_outputs", "long.xlsx"),
    "schema": ("schema_outputs", "schema.xlsx"),
    "mapping": ("reports", "MappingReport.xlsx"),
    "notes": ("reports", "NotesSummary.xlsx"),
    "processing": ("reports", "ProcessingSummary.xlsx"),
}


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=True)


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def _valid_id(value: object) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= 1024
        and value not in {".", ".."}
        and all(c.isprintable() and not c.isspace() and c not in "/\\?#%" for c in value)
    )


def _text(value: object) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= 1024
        and value == value.strip() and all(c.isprintable() for c in value)
    )


def _checksum(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _size(value: object) -> bool:
    return type(value) is int and value > 0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class JournalSource:
    provider: str
    drive_id: str = field(repr=False)
    item_id: str = field(repr=False)
    etag: str = field(repr=False)
    name: str = field(repr=False)
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class CloudMutationIntent:
    operation_id: str
    kind: str
    drive_id: str = field(repr=False)
    parent_id: str = field(repr=False)
    name: str = field(repr=False)
    source: JournalSource | None = field(default=None, repr=False)
    expected_checksum: str | None = None
    expected_size: int | None = None
    folder_parent_id: str | None = field(default=None, repr=False)
    folder_name: str | None = field(default=None, repr=False)
    folder_role: str | None = None
    # Only derived artifacts carry a complete ordered set of sources.
    sources: tuple[JournalSource, ...] = field(default=(), repr=False)
    batch_plan_hash: str | None = None
    artifact_role: str | None = None
    worksheet_id: str | None = None

    @property
    def contributing_sources(self) -> tuple[JournalSource, ...]:
        return self.sources if self.kind == "derived_file" else (self.source,)

    @property
    def lineage_checksum(self) -> str:
        if self.kind == "derived_file":
            return _digest(_json({
                "sources": [asdict(source) for source in self.sources],
                "batch_plan_hash": self.batch_plan_hash,
                "artifact_role": self.artifact_role,
                **({"worksheet_id": self.worksheet_id} if self.worksheet_id is not None else {}),
            }))
        return self.source.sha256

    @classmethod
    def for_plan(cls, plan: CloudPublicationPlan) -> CloudMutationIntent:
        source = plan.source
        return cls(
            plan.publication_id, "file", plan.folder.drive_id, plan.folder.item_id,
            plan.filename,
            JournalSource(
                source.provider, source.drive_id, source.item_id, source.etag,
                source.name, source.sha256, source.size_bytes,
            ),
            plan.sha256, plan.size_bytes, plan.folder.parent_id, plan.folder.name,
        )

    @property
    def target_key(self) -> str:
        return _digest(_json([self.drive_id, self.parent_id, self.name.casefold()]))


@dataclass(frozen=True)
class CloudMutationReceipt:
    operation_id: str
    drive_id: str = field(repr=False)
    parent_id: str = field(repr=False)
    name: str = field(repr=False)
    item_id: str = field(repr=False)
    etag: str | None = field(default=None, repr=False)
    sha256: str | None = None
    size_bytes: int | None = None
    source_checksum: str | None = None

    @classmethod
    def for_file(cls, receipt: CloudPublicationReceipt) -> CloudMutationReceipt:
        return cls(
            receipt.publication_id, receipt.drive_id, receipt.folder_id,
            receipt.filename, receipt.remote_item_id, receipt.etag,
            receipt.sha256, receipt.size_bytes, receipt.source_checksum,
        )

    @classmethod
    def for_folder(cls, operation_id: str, folder: RemoteFolderIdentity) -> CloudMutationReceipt:
        return cls(operation_id, folder.drive_id, folder.parent_id, folder.name, folder.item_id)


@dataclass(frozen=True)
class CloudJournalRecord:
    intent: CloudMutationIntent
    status: str
    updated_at: str
    receipt: CloudMutationReceipt | None = None

    def to_dict(self) -> dict:
        """Redacted status report; remote names and identifiers stay private."""
        return {
            "operation_id": self.intent.operation_id,
            "kind": self.intent.kind,
            "status": self.status,
            "updated_at": self.updated_at,
            "expected_checksum": self.intent.expected_checksum,
            "expected_size_bytes": self.intent.expected_size,
            **({
                "artifact_role": self.intent.artifact_role,
                **({"worksheet_id": self.intent.worksheet_id}
                   if self.intent.worksheet_id is not None else {}),
                "source_count": len(self.intent.sources),
                "batch_plan_hash": self.intent.batch_plan_hash,
                "lineage_checksum": self.intent.lineage_checksum,
            } if self.intent.kind == "derived_file" else {}),
        }


def _validate_intent(intent: CloudMutationIntent) -> None:
    if (
        not isinstance(intent, CloudMutationIntent)
        or intent.kind not in {"file", "folder", "derived_file"}
        or not all(_valid_id(v) for v in (intent.operation_id, intent.drive_id, intent.parent_id))
    ):
        raise CheckpointError("Invalid cloud mutation identity.")
    try:
        validate_folder_name(intent.name)
    except Exception:
        raise CheckpointError("Invalid cloud mutation target name.") from None
    if intent.kind != "derived_file" and (
        intent.sources != () or intent.batch_plan_hash is not None or intent.artifact_role is not None
        or intent.worksheet_id is not None
    ):
        raise CheckpointError("Unexpected batch evidence on legacy mutation.")
    if intent.kind == "folder":
        if (
            intent.folder_role not in {"root", "child"}
            or any(v is not None for v in (intent.source, intent.expected_checksum, intent.expected_size))
        ):
            raise CheckpointError("Unexpected folder mutation evidence.")
        if intent.folder_role == "root":
            if intent.folder_parent_id is not None or intent.folder_name is not None:
                raise CheckpointError("Root folder intent has unexpected parent evidence.")
        elif (
            not _valid_id(intent.folder_parent_id) or not _text(intent.folder_name)
            or intent.folder_parent_id == intent.parent_id
        ):
            raise CheckpointError("Child folder intent lacks verified parent evidence.")
        return
    if intent.kind == "derived_file":
        if (
            intent.source is not None
            or type(intent.sources) is not tuple or not intent.sources
            or not _checksum(intent.batch_plan_hash)
            or intent.artifact_role not in DERIVED_TARGETS
            or (
                intent.worksheet_id is None
                and (intent.folder_name, intent.name) != DERIVED_TARGETS[intent.artifact_role]
            )
            or (
                intent.worksheet_id is not None
                and (
                    not isinstance(intent.worksheet_id, str)
                    or re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", intent.worksheet_id) is None
                    or intent.folder_name != intent.worksheet_id
                    or intent.name != f"{intent.worksheet_id}__{DERIVED_TARGETS[intent.artifact_role][1]}"
                )
            )
        ):
            raise CheckpointError("Incomplete derived publication lineage.")
    sources = intent.contributing_sources
    if (
        intent.folder_role is not None
        or not _valid_id(intent.folder_parent_id)
        or not _checksum(intent.expected_checksum) or not _size(intent.expected_size)
        or not _text(intent.folder_name)
        or Path(intent.name).suffix.lower() != ".xlsx"
        or intent.parent_id == intent.folder_parent_id
    ):
        raise CheckpointError("Incomplete file publication evidence.")
    identities = set()
    providers = set()
    for source in sources:
        if (
            not isinstance(source, JournalSource)
            or source.provider not in {"onedrive", "sharepoint"}
            or not all(_valid_id(v) for v in (source.drive_id, source.item_id))
            or not _text(source.etag) or not _text(source.name)
            or "/" in source.name or chr(92) in source.name
            or not _checksum(source.sha256) or not _size(source.size_bytes)
            or (source.drive_id == intent.drive_id and source.item_id == intent.parent_id)
        ):
            raise CheckpointError("Incomplete original source evidence.")
        identity = (source.drive_id, source.item_id)
        if identity in identities:
            raise CheckpointError("Duplicate contributing source.")
        identities.add(identity)
        providers.add(source.provider)
    if len(providers) != 1:
        raise CheckpointError("Mixed source providers are unsupported.")
    try:
        validate_folder_name(intent.folder_name)
    except Exception:
        raise CheckpointError("Invalid publication folder evidence.") from None


def _validate_receipt(intent: CloudMutationIntent, receipt: CloudMutationReceipt) -> None:
    if (
        not isinstance(receipt, CloudMutationReceipt)
        or receipt.operation_id != intent.operation_id
        or receipt.drive_id != intent.drive_id
        or receipt.parent_id != intent.parent_id
        or receipt.name != intent.name
        or not _valid_id(receipt.item_id)
        or receipt.item_id in {intent.parent_id, intent.folder_parent_id}
    ):
        raise CheckpointError("Mutation receipt does not match its durable intent.")
    if intent.kind == "folder":
        if any(v is not None for v in (receipt.etag, receipt.sha256, receipt.size_bytes, receipt.source_checksum)):
            raise CheckpointError("Unexpected folder receipt evidence.")
        return
    if (
        not _text(receipt.etag)
        or receipt.sha256 != intent.expected_checksum
        or not _size(receipt.size_bytes) or receipt.size_bytes != intent.expected_size
        or receipt.source_checksum != intent.lineage_checksum
        or any(
            receipt.drive_id == source.drive_id and receipt.item_id == source.item_id
            for source in intent.contributing_sources
        )
    ):
        raise CheckpointError("File receipt differs from validated publication evidence.")


class CloudPublicationJournal:
    """Explicit create/open, private SQLite storage, one run and configuration.

    The caller must retain the database and its rollback journal across crashes.
    Do not create another journal to reopen a prior run. Checksums detect
    accidental corruption, not tampering by another process with write access.
    """

    def __init__(
        self, path: str | Path, run_id: str, configuration_hash: str, *, create: bool = False,
        multi_manifest: dict | None = None,
    ):
        if not _valid_id(run_id) or not _checksum(configuration_hash):
            raise CheckpointError("Invalid journal run binding.")
        self.path = Path(path).absolute()
        self.run_id = run_id
        self.configuration_hash = configuration_hash
        self._context_body = None
        self._multi_manifest = None
        try:
            if multi_manifest is not None:
                if not create:
                    raise CheckpointError("A manifest can only bind a new run.")
                from exceltrust.orchestration.cloud_multi_manifest import expected_targets
                # Copy via canonical JSON so callers cannot mutate authorization.
                self._multi_manifest = json.loads(_json(multi_manifest))
                expected_targets(self._multi_manifest)
            if create:
                self._context_body = self._expected_context()
            self._check_parent()
            if create:
                # Exclusive reservation; never overwrite a prior journal.
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(self.path, flags, 0o600)
                os.close(descriptor)
                self._initialize()
                descriptor = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            self._check_file()
            with self._transaction(write=False) as db:
                self._read_records(db)
        except Exception:
            raise CheckpointError("Cloud journal could not be created or verified.") from None

    def _check_parent(self) -> None:
        if os.name != "posix":
            raise CheckpointError("Private durable cloud journal requires POSIX storage.")
        if ".." in self.path.parts or any(p.is_symlink() for p in self.path.parents):
            raise CheckpointError("Invalid cloud journal path.")
        info = self.path.parent.lstat()
        if (
            not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise CheckpointError("Cloud journal directory must be private.")

    def _check_file(self) -> None:
        self._check_parent()
        info = self.path.lstat()
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o077
        ):
            raise CheckpointError("Cloud journal file must be private and ordinary.")
        # SQLite may recover a valid rollback journal after interruption.
        # Reject unexpected links or shared-access sidecars before opening.
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = Path(str(self.path) + suffix)
            try:
                entry = sidecar.lstat()
            except FileNotFoundError:
                continue
            if (
                not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1
                or entry.st_uid != os.geteuid() or entry.st_mode & 0o077
                or suffix != "-journal"
            ):
                raise CheckpointError("Invalid cloud journal sidecar.")

    def _connect(self):
        self._check_file()
        db = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=5)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA trusted_schema=OFF")
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
                raise CheckpointError("Unsupported cloud journal mode.")
            return db
        except BaseException:
            db.close()
            raise

    def _expected_context(self) -> str:
        context = {"version": _VERSION, "run_id": self.run_id,
                   "configuration_hash": self.configuration_hash}
        if self._multi_manifest is not None:
            context.update(version="2", multi_manifest=self._multi_manifest)
        return _json(context)

    def _bind_context(self, stored) -> None:
        if stored is None or _digest(stored[0]) != stored[1]:
            raise CheckpointError("Cloud journal context checksum mismatch.")
        body = stored[0]
        if self._context_body is not None and body != self._context_body:
            raise CheckpointError("Cloud journal context changed.")
        context = json.loads(body)
        version = context.get("version")
        if version == "2":
            from exceltrust.orchestration.cloud_multi_manifest import expected_targets
            manifest = context.get("multi_manifest")
            expected_targets(manifest)
            self._multi_manifest = manifest
        elif version == _VERSION:
            self._multi_manifest = None
        else:
            raise CheckpointError("Unsupported cloud journal version.")
        if body != self._expected_context():
            raise CheckpointError("Cloud journal run or configuration changed.")
        self._context_body = body


    def _initialize(self) -> None:
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE context (id INTEGER PRIMARY KEY CHECK(id = 1), body TEXT NOT NULL, digest TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE operations (operation_id TEXT PRIMARY KEY, target_key TEXT NOT NULL UNIQUE, "
                "body TEXT NOT NULL, digest TEXT NOT NULL)"
            )
            context = self._expected_context()
            db.execute("INSERT INTO context VALUES (1, ?, ?)", (context, _digest(context)))
            db.commit()
        finally:
            db.close()

    @contextmanager
    def _transaction(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        db = None
        try:
            db = self._connect()
            # All writers lock before examining state. Readers get a consistent snapshot.
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            context = db.execute("SELECT body, digest FROM context WHERE id=1").fetchone()
            self._bind_context(context)
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise CheckpointError("Cloud journal integrity check failed.")
            yield db
            db.commit()
        except Exception:
            if db is not None:
                try:
                    db.rollback()
                except sqlite3.Error:
                    pass
            raise CheckpointError("Cloud journal operation failed; reconcile before any retry.") from None
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _decode(operation_id: str, target_key: str, body: str, digest: str) -> CloudJournalRecord:
        if _digest(body) != digest:
            raise CheckpointError("Cloud journal record checksum mismatch.")
        payload = json.loads(body)
        if set(payload) != {"intent", "status", "updated_at", "receipt"}:
            raise CheckpointError("Invalid cloud journal record.")
        data = payload["intent"]
        if data["source"] is not None:
            data["source"] = JournalSource(**data["source"])
        if "sources" in data:
            if not isinstance(data["sources"], list):
                raise CheckpointError("Invalid batch source evidence.")
            data["sources"] = tuple(JournalSource(**source) for source in data["sources"])
        intent = CloudMutationIntent(**data)
        _validate_intent(intent)
        receipt = CloudMutationReceipt(**payload["receipt"]) if payload["receipt"] is not None else None
        status = payload["status"]
        if (
            operation_id != intent.operation_id or target_key != intent.target_key
            or status not in _STATES or (status == "verified") != (receipt is not None)
            or datetime.fromisoformat(payload["updated_at"]).tzinfo is None
        ):
            raise CheckpointError("Cloud journal record state is invalid.")
        if receipt is not None:
            _validate_receipt(intent, receipt)
        return CloudJournalRecord(intent, status, payload["updated_at"], receipt)

    def _read_records(self, db: sqlite3.Connection) -> dict[str, CloudJournalRecord]:
        rows = db.execute("SELECT operation_id, target_key, body, digest FROM operations").fetchall()
        records = {row[0]: self._decode(*row) for row in rows}
        roots = 0
        receipts = {}
        for record in records.values():
            if record.intent.folder_role == "root":
                roots += 1
            if record.receipt is not None:
                key = (record.receipt.drive_id, record.receipt.item_id)
                if key in receipts:
                    raise CheckpointError("Remote identity reused in the cloud journal.")
                receipts[key] = record
        if roots > 1:
            raise CheckpointError("Multiple run roots in cloud journal.")
        for record in records.values():
            intent = record.intent
            if intent.folder_role == "root":
                continue
            parent = receipts.get((intent.drive_id, intent.parent_id))
            if (
                parent is None or parent.intent.kind != "folder"
                or parent.receipt.parent_id != intent.folder_parent_id
                or parent.receipt.name != intent.folder_name
            ):
                raise CheckpointError("Cloud journal parent evidence is invalid.")
        self._validate_run_records(tuple(records.values()))
        return records

    def _validate_run_records(self, records, *, complete=False) -> None:
        if self._multi_manifest is not None:
            from exceltrust.orchestration.cloud_multi_manifest import validate_records
            validate_records(self._multi_manifest, records, complete=complete)
        else:
            if any(record.intent.worksheet_id is not None for record in records):
                raise CheckpointError("Worksheet-specific intent lacks its durable manifest.")
            self._validate_batch_records(records)

    def completion_records(self) -> tuple[CloudJournalRecord, ...]:
        """A multi-sheet run must contain every planned operation, not just verified attempts."""
        with self._transaction(write=False) as db:
            records = tuple(self._read_records(db).values())
            self._validate_run_records(records, complete=True)
            if any(record.status != "verified" for record in records):
                raise CheckpointError("Unresolved publication evidence prevents completion.")
            return records

    def multi_batch_summary(self) -> dict | None:
        with self._transaction(write=False) as db:
            records = tuple(self._read_records(db).values())
            if self._multi_manifest is None:
                return None
            from exceltrust.orchestration.cloud_multi_manifest import summary
            return summary(self._multi_manifest, records)

    @staticmethod
    def _validate_batch_records(records) -> None:
        derived = [r for r in records if r.intent.kind == "derived_file"]
        if not derived:
            return
        values = [r for r in records if r.intent.kind == "file"]
        first = derived[0].intent
        original_sources = [r.intent.source for r in values]
        if (
            len(original_sources) != len(first.sources)
            or any(r.status != "verified" for r in values)
            or set(original_sources) != set(first.sources)
        ):
            raise CheckpointError("Derived lineage does not cover every verified values-only file.")
        roles = set()
        for record in derived:
            intent = record.intent
            if (
                intent.sources != first.sources or intent.batch_plan_hash != first.batch_plan_hash
                or intent.artifact_role in roles
            ):
                raise CheckpointError("Conflicting derived batch evidence.")
            roles.add(intent.artifact_role)

    @staticmethod
    def _body(record: CloudJournalRecord) -> tuple[str, str]:
        data = asdict(record)
        # Preserve the previous on-disk representation for legacy operations.
        if record.intent.kind != "derived_file":
            for key in ("sources", "batch_plan_hash", "artifact_role"):
                del data["intent"][key]
        if record.intent.worksheet_id is None:
            del data["intent"]["worksheet_id"]
        body = _json(data)
        return body, _digest(body)

    @staticmethod
    def _require_clear(records: dict[str, CloudJournalRecord]) -> None:
        if any(record.status in {"attempting", "uncertain"} for record in records.values()):
            raise CheckpointError("A prior cloud mutation requires reconciliation.")

    def records(self) -> tuple[CloudJournalRecord, ...]:
        with self._transaction(write=False) as db:
            return tuple(self._read_records(db).values())

    def register(self, intent: CloudMutationIntent) -> None:
        """Persist a target reservation; no mutation is authorized yet."""
        _validate_intent(intent)
        with self._transaction(write=True) as db:
            records = self._read_records(db)
            self._require_clear(records)
            existing = records.get(intent.operation_id)
            if existing is not None:
                if existing.intent == intent and existing.status == "prepared":
                    return
                raise CheckpointError("Cloud intent identifier is already registered.")
            if intent.kind == "folder" and intent.folder_role == "root":
                if any(r.intent.kind == "folder" and r.intent.folder_role == "root" for r in records.values()):
                    raise CheckpointError("A run root is already recorded in this journal.")
            else:
                if not any(
                    r.status == "verified" and r.intent.kind == "folder" and r.receipt is not None
                    and r.receipt.drive_id == intent.drive_id
                    and r.receipt.item_id == intent.parent_id
                    and r.receipt.parent_id == intent.folder_parent_id
                    and r.receipt.name == intent.folder_name
                    for r in records.values()
                ):
                    raise CheckpointError("Target folder lacks a verified durable receipt.")
            record = CloudJournalRecord(intent, "prepared", _now())
            self._validate_run_records((*records.values(), record))
            db.execute(
                "INSERT INTO operations VALUES (?, ?, ?, ?)",
                (intent.operation_id, intent.target_key, *self._body(record)),
            )

    def begin(self, intent: CloudMutationIntent) -> None:
        """Durably claim exactly one prepared intent BEFORE a remote mutation."""
        _validate_intent(intent)
        with self._transaction(write=True) as db:
            records = self._read_records(db)
            self._require_clear(records)
            record = records.get(intent.operation_id)
            if record is None or record.intent != intent or record.status != "prepared":
                raise CheckpointError("Cloud mutation is not a matching prepared intent.")
            self._update(db, CloudJournalRecord(intent, "attempting", _now()))

    def confirm(self, receipt: CloudMutationReceipt) -> None:
        """Record fully verified evidence only for a claimed operation."""
        with self._transaction(write=True) as db:
            records = self._read_records(db)
            record = records.get(receipt.operation_id)
            if record is None or record.status != "attempting":
                raise CheckpointError("Cloud operation cannot be confirmed.")
            _validate_receipt(record.intent, receipt)
            if any(
                r.receipt is not None
                and (r.receipt.drive_id, r.receipt.item_id) == (receipt.drive_id, receipt.item_id)
                for r in records.values()
            ):
                raise CheckpointError("Remote identity is already recorded.")
            confirmed = CloudJournalRecord(record.intent, "verified", _now(), receipt)
            self._validate_run_records(tuple(
                confirmed if key == receipt.operation_id else value for key, value in records.items()
            ))
            self._update(db, confirmed)

    def mark_uncertain(self, operation_id: str) -> None:
        """Never downgrade verified evidence or reauthorize an attempt."""
        with self._transaction(write=True) as db:
            record = self._read_records(db).get(operation_id)
            if record is None or record.status not in {"attempting", "uncertain"}:
                raise CheckpointError("Cloud operation cannot be marked uncertain.")
            if record.status == "attempting":
                self._update(db, CloudJournalRecord(record.intent, "uncertain", _now()))

    def _update(self, db: sqlite3.Connection, record: CloudJournalRecord) -> None:
        db.execute(
            "UPDATE operations SET body=?, digest=? WHERE operation_id=?",
            (*self._body(record), record.intent.operation_id),
        )
