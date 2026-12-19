"""Private, checksum-pinned approval records for multi-worksheet publication.

These records are local operator workflow evidence, not signatures or an
authentication/authorization system. The trusted digest must be retained
independently. Publication always repeats all normal validation and staging.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import stat
import tempfile
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from exceltrust.exceptions import PipelineError
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import (
    directory_identity, reject_symbolic_links, verify_private_directory,
)

Digest = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]
RunId = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{32}$")]
MAX_RECORD_BYTES = 262_144
MAX_AGE_HOURS = 24


def _refuse(message):
    raise PipelineError(message)


def _canonical(data):
    return (json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False,
                       allow_nan=False) + "\n").encode("utf-8")


def _digest(data):
    return sha256(_canonical(data)).hexdigest()


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def _utc(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must be UTC.")
    if value != _stamp(parsed):
        raise ValueError("Timestamp must use canonical UTC format.")
    return parsed


class EvidenceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    def fingerprint(self):
        return _digest(self.model_dump(mode="json"))


class WorksheetReview(EvidenceModel):
    worksheet_id: StrictStr = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    rows: StrictInt = Field(ge=1, le=1_048_575)
    columns: StrictInt = Field(ge=4, le=16_384)
    rule_gate: Literal["accepted", "review_required", "not_configured"]
    rule_check_count: StrictInt = Field(ge=0)
    artifact_count: StrictInt = Field(ge=6, le=7)

    @model_validator(mode="after")
    def check_rules(self):
        if (self.rule_gate == "not_configured") != (self.rule_check_count == 0):
            raise ValueError("Inconsistent rule evidence.")
        return self


class AssessmentEvidence(EvidenceModel):
    version: Literal["1.0"] = "1.0"
    kind: Literal["exceltrust_staging_assessment"] = "exceltrust_staging_assessment"
    assessment_run_id: RunId
    assessed_at: StrictStr
    source_type: Literal["local", "sharepoint", "onedrive"]
    configuration_hash: Digest
    plan_hash: Digest
    source_set_hash: Digest
    destination_binding_hash: Digest
    staging_hash: Digest
    validated_files: StrictInt = Field(ge=1, le=1000)
    worksheets: tuple[WorksheetReview, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def check_evidence(self):
        _utc(self.assessed_at)
        if len({s.worksheet_id for s in self.worksheets}) != len(self.worksheets):
            raise ValueError("Duplicate worksheet evidence.")
        return self

    @property
    def has_rule_warnings(self):
        return any(sheet.rule_gate == "review_required" for sheet in self.worksheets)


class PublicationApproval(EvidenceModel):
    version: Literal["1.0"] = "1.0"
    kind: Literal["exceltrust_publication_approval"] = "exceltrust_publication_approval"
    approval_id: RunId
    evidence: AssessmentEvidence
    evidence_sha256: Digest
    approved_at: StrictStr
    expires_at: StrictStr
    rule_warnings_accepted: StrictBool

    @model_validator(mode="after")
    def check_approval(self):
        if not hmac.compare_digest(self.evidence_sha256, self.evidence.fingerprint()):
            raise ValueError("Assessment evidence checksum mismatch.")
        assessed = _utc(self.evidence.assessed_at)
        approved = _utc(self.approved_at)
        expires = _utc(self.expires_at)
        if not assessed <= approved < expires <= assessed + timedelta(hours=MAX_AGE_HOURS):
            raise ValueError("Invalid assessment approval lifetime.")
        if self.evidence.has_rule_warnings and not self.rule_warnings_accepted:
            raise ValueError("Rule warning review was not confirmed.")
        return self

    def require_current(self, config_hash, plan_hash, *, source_type=None):
        now = _now()
        if not _utc(self.approved_at) <= now < _utc(self.expires_at):
            _refuse("Assessment approval is not currently valid.")
        if (config_hash != self.evidence.configuration_hash
                or plan_hash != self.evidence.plan_hash
                or (source_type is not None and source_type != self.evidence.source_type)):
            _refuse("Approved configuration or batch plan changed.")

    def require_inputs(self, *, source_set_hash, destination_binding_hash, staged, source_count):
        if (source_set_hash != self.evidence.source_set_hash
                or destination_binding_hash != self.evidence.destination_binding_hash
                or source_count != self.evidence.validated_files
                or staging_fingerprint(staged) != self.evidence.staging_hash
                or worksheet_reviews(staged) != self.evidence.worksheets):
            _refuse("Fresh source, destination or staging evidence differs from approval.")

    def reference(self):
        return {"approval_id": self.approval_id,
                "approval_sha256": self.fingerprint(),
                "assessment_run_id": self.evidence.assessment_run_id,
                "assessment_sha256": self.evidence_sha256}


def checked_approval(approval, config_hash, plan_hash, source_type):
    if approval is None:
        return None
    if not isinstance(approval, PublicationApproval):
        _refuse("A verified publication approval is required.")
    try:
        approval = PublicationApproval.model_validate(approval.model_dump(mode="python"))
    except Exception:
        _refuse("Invalid publication approval.")
    approval.require_current(config_hash, plan_hash, source_type=source_type)
    return approval


def local_source_fingerprint(originals):
    # File identity and bytes; no source label or checksum in the exported record.
    records = [{"name": path.name, "sha256": digest, "size": size, "identity": list(identity)}
               for path, (digest, size, identity) in originals.items()]
    return _digest(sorted(records, key=lambda row: row["name"]))


def cloud_source_fingerprint(accepted):
    records = [asdict(item.evidence) for item in accepted]
    return _digest(sorted(records, key=lambda row: (row["drive_id"], row["item_id"])))


def local_destination_fingerprint(target, identity):
    return _digest({"provider": "local", "path": str(Path(target).absolute()),
                    "identity": list(identity)})


def cloud_destination_fingerprint(connector):
    drive = connector.output_drive_id
    item = connector.output_parent_id
    if not all(isinstance(value, str) and value.strip() for value in (drive, item)):
        _refuse("Resolved cloud destination identity is missing.")
    return _digest({"drive": drive, "anchor": item})


def worksheet_reviews(staged):
    return tuple(WorksheetReview(
        worksheet_id=sheet.worksheet_id, rows=sheet.rows, columns=sheet.columns,
        rule_gate=sheet.rule_gate, rule_check_count=len(sheet.rule_checks),
        artifact_count=len(sheet.artifacts),
    ) for sheet in staged.worksheets)


def staging_fingerprint(staged):
    # XLSX archives contain nondeterministic metadata. Bind verified layout,
    # schema, contributing source bytes, rule results, dimensions and artifact
    # roles instead of requiring identical archive bytes across separate runs.
    return _digest({"plan": staged.plan_hash, "worksheets": [{
        "worksheet_id": sheet.worksheet_id, "rows": sheet.rows, "columns": sheet.columns,
        "sources": [{"name": item.source_file, "sheet": item.source_sheet,
                     "source_checksum": item.source_checksum, "source_size": item.source_size_bytes,
                     "header_row": item.header_row, "input_rows": item.input_rows,
                     "input_headers": list(item.input_headers),
                     "table_layout": item.table_layout.model_dump(mode="json")
                     if item.table_layout is not None else None,
                     "checks": item.checks} for item in sheet.sources],
        "rule_gate": sheet.rule_gate, "rule_checks": sheet.rule_checks,
        "artifact_roles": [artifact.role for artifact in sheet.artifacts],
    } for sheet in staged.worksheets]})


def make_evidence(*, run_id, config, plan, source_hash, destination_hash, staged, source_count):
    return AssessmentEvidence(
        assessment_run_id=run_id, assessed_at=_stamp(_now()),
        source_type=config.source.type.value, configuration_hash=config.configuration_hash(),
        plan_hash=plan.fingerprint(), source_set_hash=source_hash,
        destination_binding_hash=destination_hash, staging_hash=staging_fingerprint(staged),
        validated_files=source_count, worksheets=worksheet_reviews(staged),
    )


def approve_evidence(evidence, *, expected_sha256, confirm=False,
                     accept_rule_warnings=False, validity_hours=2):
    from uuid import uuid4
    if (confirm is not True or type(accept_rule_warnings) is not bool
            or type(validity_hours) is not int or not 1 <= validity_hours <= MAX_AGE_HOURS):
        _refuse("Explicit approval and a valid lifetime are required.")
    if not isinstance(evidence, AssessmentEvidence):
        _refuse("Successful staging assessment evidence is required.")
    try:
        evidence = AssessmentEvidence.model_validate(evidence.model_dump(mode="python"))
        if not isinstance(expected_sha256, str) or not hmac.compare_digest(
            expected_sha256, evidence.fingerprint()
        ):
            _refuse("Assessment evidence checksum differs from trusted digest.")
        now = _now()
        assessed = _utc(evidence.assessed_at)
        if not assessed <= now < assessed + timedelta(hours=MAX_AGE_HOURS):
            _refuse("Assessment evidence is stale or future-dated.")
        if evidence.has_rule_warnings and not accept_rule_warnings:
            _refuse("Business rule warnings require explicit review.")
        expires = min(now + timedelta(hours=validity_hours), assessed + timedelta(hours=MAX_AGE_HOURS))
        return PublicationApproval(approval_id=uuid4().hex, evidence=evidence,
                                   evidence_sha256=evidence.fingerprint(), approved_at=_stamp(now),
                                   expires_at=_stamp(expires), rule_warnings_accepted=accept_rule_warnings)
    except PipelineError:
        raise
    except Exception:
        _refuse("Invalid assessment evidence.")


def _record_path(value):
    path = Path(value).absolute()
    if path.suffix.lower() != ".json" or ".." in path.parts:
        _refuse("Private JSON record path required.")
    reject_symbolic_links(path)
    verify_private_directory(path.parent)
    return path


def require_separate_evidence_path(config, value):
    """Do not write evidence into source, output or temporary workspace roots."""
    path = _record_path(value)
    roots = [Path(config.orchestration.working_directory).absolute()]
    if config.source.type.value == "local":
        source = Path(config.source.local_path).absolute()
        target = source if config.destination.use_source_folder else Path(config.destination.local_path).absolute()
        roots.extend((source, target))
    if any(path == root or path.is_relative_to(root) for root in roots):
        _refuse("Evidence must be stored outside source, destination and temporary workspace roots.")
    return path


def write_record(record, value):
    """Atomic no-overwrite write of a bounded canonical private JSON record."""
    if not isinstance(record, (AssessmentEvidence, PublicationApproval)):
        _refuse("Unsupported evidence record.")
    try:
        record = type(record).model_validate(record.model_dump(mode="python"))
        path = _record_path(value)
        if path.exists():
            _refuse("Evidence record already exists.")
        identity = directory_identity(path.parent)
        raw = _canonical(record.model_dump(mode="json"))
        if len(raw) > MAX_RECORD_BYTES:
            _refuse("Evidence record exceeds size limit.")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".evidence_", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise
        try:
            if directory_identity(path.parent) != identity:
                _refuse("Evidence directory identity changed.")
            AtomicPublisher().publish(temporary, path, sha256(raw).hexdigest())
            if directory_identity(path.parent) != identity:
                _refuse("Evidence directory identity changed.")
            _read_record(path, record.fingerprint(), type(record))
        finally:
            temporary.unlink(missing_ok=True)
        return record.fingerprint()
    except PipelineError:
        raise
    except Exception:
        _refuse("Unable to write private evidence record.")


def _read_record(value, expected_sha256, model):
    def unique_pairs(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key.")
            result[key] = item
        return result

    def invalid_constant(_):
        raise ValueError("Nonfinite JSON value.")

    try:
        path = _record_path(value)
        parent = directory_identity(path.parent)
        before = path.lstat()

        def signature(info):
            return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                    info.st_size, info.st_mtime_ns, info.st_ctime_ns)

        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or not 0 < before.st_size <= MAX_RECORD_BYTES
                or (os.name == "posix" and (before.st_uid != os.getuid() or before.st_mode & 0o077))):
            raise ValueError("Unsafe evidence file.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if signature(opened) != signature(before):
                raise ValueError("Evidence file identity changed.")
            raw = stream.read(MAX_RECORD_BYTES + 1)
            if signature(os.fstat(stream.fileno())) != signature(before):
                raise ValueError("Evidence file changed.")
        if (signature(path.lstat()) != signature(before) or directory_identity(path.parent) != parent
                or len(raw) != before.st_size or len(raw) > MAX_RECORD_BYTES):
            raise ValueError("Evidence record changed.")
        if not isinstance(expected_sha256, str) or not hmac.compare_digest(
            sha256(raw).hexdigest(), expected_sha256
        ):
            raise ValueError("Evidence checksum mismatch.")
        result = model.model_validate(json.loads(raw.decode("utf-8"),
                                                 object_pairs_hook=unique_pairs,
                                                 parse_constant=invalid_constant))
        if raw != _canonical(result.model_dump(mode="json")):
            raise ValueError("Noncanonical evidence record.")
        return result
    except Exception:
        _refuse("Unable to verify private evidence record against trusted digest.")


def load_evidence(value, expected_sha256):
    return _read_record(value, expected_sha256, AssessmentEvidence)


def load_approval(value, expected_sha256):
    return _read_record(value, expected_sha256, PublicationApproval)
