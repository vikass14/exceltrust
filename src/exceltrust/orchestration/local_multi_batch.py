"""Validation-gated local batch execution with a final completion manifest.

This is not a multi-file atomic transaction or a remote recovery protocol.
An output directory without its verified final manifest is incomplete.
"""
from __future__ import annotations

from datetime import datetime, timezone
from fnmatch import fnmatchcase
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import stat
import tempfile
from uuid import uuid4

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import PipelineError
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import (
    TemporaryWorkspace, directory_identity, reject_symbolic_links, verify_private_directory,
)
from exceltrust.governance.security import validate_filename
from exceltrust.models import SourceType
from exceltrust.orchestration.assessment_evidence import (
    checked_approval, local_destination_fingerprint, local_source_fingerprint, PublicationApproval,
)
from exceltrust.orchestration.batch_merge import MergeInput
from exceltrust.orchestration.cloud_publisher import _check_file
from exceltrust.orchestration.local_batch_verification import MAX_MANIFEST_BYTES, read_pinned_manifest
from exceltrust.orchestration.multi_worksheet import MultiWorksheetStager, verify_inputs
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan
from exceltrust.orchestration.storage_capacity import StorageCapacityManager
from exceltrust.orchestration.workbook_processor import WorkbookProcessor


def _directory(path: Path) -> tuple[int, int]:
    if ".." in path.parts:
        raise PipelineError("Parent traversal is prohibited.")
    reject_symbolic_links(path)
    return directory_identity(path)


def _source_evidence(path: Path, capacity: StorageCapacityManager):
    reject_symbolic_links(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise PipelineError("Source must be an independent regular file.")
    capacity.validate_source_size(before.st_size)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size) != (
            before.st_dev, before.st_ino, before.st_size
        ) or not stat.S_ISREG(opened.st_mode):
            raise PipelineError("Source changed before snapshot.")
        checksum = file_digest(stream, "sha256").hexdigest()
    identity = _check_file(path, checksum, before.st_size)
    if identity != (before.st_dev, before.st_ino):
        raise PipelineError("Source identity changed.")
    return checksum, before.st_size, identity


class LocalMultiBatchExecutor:
    """No network access, no source mutation, and no overwrite."""

    def __init__(self, config: PipelineConfig):
        self.config = PipelineConfig.model_validate(config.model_dump(mode="python"))
        self.capacity = StorageCapacityManager(security=self.config.security)
        self.processor = WorkbookProcessor(self.config)

    def _roots(self):
        c = self.config
        if (
            c.source.type != SourceType.LOCAL or c.destination.type != SourceType.LOCAL
            or c.source.recursive or set(c.source.extensions) != {".xlsx"}
            or c.processing.max_workers != 1 or c.destination.overwrite
            or not c.destination.timestamped_folder
            or not c.security.cleanup_temporary_files or c.security.retain_failed_files
            or not c.security.disable_macros or not c.security.disable_external_links
            or not c.security.redact_sensitive_logs or c.governance.include_cell_values_in_logs
            or c.orchestration.skip_duplicate_content
            or not all(getattr(c.validation, key) for key in (
                "checksum", "verify_source_unchanged", "verify_upload", "verify_sheet_count",
                "verify_sheet_names", "verify_cell_values", "verify_formula_removal",
                "detect_data_loss", "fail_on_excel_errors", "fail_on_validation_error",
            ))
        ):
            raise PipelineError("Unsupported or unsafe local multi-batch configuration.")
        self.processor._check_configuration()
        source = Path(c.source.local_path).absolute()
        destination = source if c.destination.use_source_folder else Path(c.destination.local_path).absolute()
        work = Path(c.orchestration.working_directory).absolute()
        reject_symbolic_links(work)
        if any(work == root or work.is_relative_to(root) or root.is_relative_to(work)
               for root in (source, destination)):
            raise PipelineError("Workspace must be separate from source and output roots.")
        return source, destination, work

    def run(self, plan: MultiWorksheetPlan, *, confirm_publication: bool = False,
            approval: PublicationApproval | None = None) -> dict:
        if confirm_publication is not True:
            raise PipelineError("Local publication must be explicitly confirmed.")
        plan = MultiWorksheetPlan.model_validate(plan.model_dump(mode="python"))
        source, target, work = self._roots()
        source_id, target_id = _directory(source), _directory(target)
        config = self.config
        approval = checked_approval(approval, config.configuration_hash(), plan.fingerprint(),
                                    config.source.type.value)
        approval_verified = False
        run_id = uuid4().hex
        output = None
        phase = "discovery"
        summary = {
            "execution_mode": "local_multi_batch", "run_id": run_id,
            "configuration_hash": config.configuration_hash(), "plan_hash": plan.fingerprint(),
            "passed": False, "run_status": "failed", "output_directory": None,
            "discovered_files": 0, "validated_files": 0, "worksheet_count": 0,
            "published_values_files": 0, "published_derived_files": 0,
            "workspace_cleanup_verified": False, "manifest_sha256": None,
            "failure_stage": None, "error_type": None,
        }
        originals = {}
        files = []
        folders = {}

        def candidates():
            if _directory(source) != source_id:
                raise PipelineError("Source directory identity changed.")
            return tuple(sorted((
                p for p in source.iterdir()
                if p.suffix.lower() == ".xlsx" and not any(
                    fnmatchcase(p.name.casefold(), pattern.casefold())
                    for pattern in config.source.exclude_patterns
                )
            ), key=lambda p: p.name))

        def verify_originals():
            if tuple(originals) != candidates():
                raise PipelineError("Eligible source set changed.")
            for path, (digest, size, identity) in originals.items():
                if _check_file(path, digest, size) != identity:
                    raise PipelineError("Original source identity changed.")

        def check_folders():
            if _directory(target) != target_id:
                raise PipelineError("Destination directory changed.")
            for folder, identity in folders.items():
                if _directory(folder) != identity:
                    raise PipelineError("Output folder identity changed.")
                verify_private_directory(folder)

        def make_folder(folder):
            check_folders()
            folder.mkdir(mode=0o700, exist_ok=False)
            verify_private_directory(folder)
            folders[folder] = _directory(folder)

        def publish(path, dest, digest, size, role, worksheet_id=None, source_file=None):
            check_folders()
            _check_file(path, digest, size)
            AtomicPublisher().publish(path, dest, digest)
            _check_file(dest, digest, size)
            entry = {"role": role, "path": dest.relative_to(output).as_posix(),
                     "sha256": digest, "size_bytes": size}
            if worksheet_id:
                entry["worksheet_id"] = worksheet_id
            if source_file:
                entry["source_file"] = source_file
            files.append(entry)

        try:
            discovered = candidates()
            summary["discovered_files"] = len(discovered)
            plan.select(tuple(p.name for p in discovered))
            value_names = {}
            source_bytes = 0
            for path in discovered:
                name = validate_filename(path.stem + config.destination.filename_suffix + ".xlsx")
                if len(os.fsencode(name)) > 255 or name.casefold() in value_names.values():
                    raise PipelineError("Invalid or duplicate values-only output name.")
                value_names[path] = name.casefold()
                evidence = _source_evidence(path, self.capacity)
                source_bytes += evidence[1]
                if source_bytes > plan.max_total_source_bytes:
                    raise PipelineError("Combined source budget exceeded.")
                originals[path] = evidence

            phase = "processing"
            with TemporaryWorkspace(work, run_id) as workspace:
                inputs = []
                values_bytes = 0
                for index, (path, (digest, size, identity)) in enumerate(originals.items(), 1):
                    if _check_file(path, digest, size) != identity:
                        raise PipelineError("Source changed.")
                    self.capacity.assess_before_download(workspace.path, size).require()
                    snapshot = workspace.file_path("downloads", f"source_{index:04d}.xlsx")
                    processed = workspace.file_path("processed", snapshot.name)
                    AtomicPublisher().publish(path, snapshot, digest)
                    _check_file(snapshot, digest, size)
                    self.capacity.assess_before_processing(workspace.path, snapshot).require()
                    outcome = self.processor.process(snapshot, processed, expected_source_checksum=digest)
                    if not outcome.can_publish:
                        raise PipelineError("Workbook validation refused publication.")
                    values_bytes += outcome.destination_size_bytes
                    if values_bytes >= plan.max_total_output_bytes:
                        raise PipelineError("Values-only output budget exceeded.")
                    inputs.append(MergeInput(path.name, outcome))
                    summary["validated_files"] += 1
                phase = "worksheet_staging"
                staged = MultiWorksheetStager(self.capacity).stage(workspace, inputs, plan)
                summary["worksheet_count"] = len(staged.worksheets)
                verify_inputs(workspace, inputs)
                verify_originals()
                expected_bytes = sum(i.outcome.destination_size_bytes for i in inputs) + sum(
                    a.size_bytes for sheet in staged.worksheets for a in sheet.artifacts
                )
                if self.capacity.available_bytes(target) < expected_bytes + self.capacity.policy.reserve_bytes:
                    raise PipelineError("Insufficient destination disk headroom.")
                if approval is not None:
                    phase = "approval_verification"
                    approval.require_current(config.configuration_hash(), plan.fingerprint(),
                                             source_type=config.source.type.value)
                    check_folders()
                    approval.require_inputs(source_set_hash=local_source_fingerprint(originals),
                                            destination_binding_hash=local_destination_fingerprint(target, target_id),
                                            staged=staged, source_count=len(inputs))
                    verify_originals()
                    approval.require_current(config.configuration_hash(), plan.fingerprint(),
                                             source_type=config.source.type.value)
                    approval_verified = True
                phase = "publication"
                prefix = config.destination.folder_prefix
                stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
                output = target / validate_filename(f"{prefix}_{stamp}_{run_id[:8]}")
                make_folder(output)
                summary["output_directory"] = str(output)
                make_folder(output / "values")
                make_folder(output / "worksheets")
                for item in inputs:
                    outcome = item.outcome
                    path = output / "values" / (
                        Path(item.source_file).stem + config.destination.filename_suffix + ".xlsx"
                    )
                    publish(outcome.destination, path, outcome.destination_checksum,
                            outcome.destination_size_bytes, "values", source_file=item.source_file)
                    summary["published_values_files"] += 1
                worksheet_records = []
                for sheet in staged.worksheets:
                    folder = output / "worksheets" / validate_filename(sheet.worksheet_id)
                    make_folder(folder)
                    for artifact in sheet.artifacts:
                        publish(artifact.path, folder / artifact.path.name, artifact.sha256,
                                artifact.size_bytes, artifact.role, worksheet_id=sheet.worksheet_id)
                        summary["published_derived_files"] += 1
                    worksheet_records.append({
                        "worksheet_id": sheet.worksheet_id, "rows": sheet.rows, "columns": sheet.columns,
                        "sources": [{"source_file": e.source_file, "sheet": e.source_sheet,
                                     "header_row": e.header_row, "rows": e.input_rows,
                                     "source_sha256": e.source_checksum,
                                     **({"table_layout": e.table_layout.model_dump(mode="json")}
                                        if e.table_layout is not None else {})} for e in sheet.sources],
                        "rule_gate": sheet.rule_gate,
                        "rule_checks": [{"name": n, "status": s, "severity": v}
                                        for n, s, v in sheet.rule_checks],
                    })
                phase = "workspace_cleanup"
            summary["workspace_cleanup_verified"] = True

            phase = "completion"
            verify_originals()
            check_folders()
            for entry in files:
                _check_file(output / entry["path"], entry["sha256"], entry["size_bytes"])
            manifest = {
                "version": "1.0", "status": "complete", "run_id": run_id,
                "configuration_hash": config.configuration_hash(), "plan_hash": staged.plan_hash,
                "workspace_cleanup_verified": True, "worksheets": worksheet_records,
                "artifacts": files,
            }
            if approval_verified:
                manifest["approval"] = approval.reference()
            payload = json.dumps(manifest, indent=2, allow_nan=False).encode("utf-8")
            if len(payload) > MAX_MANIFEST_BYTES or expected_bytes + len(payload) > plan.max_total_output_bytes:
                raise PipelineError("Manifest would exceed the output budget.")
            with tempfile.NamedTemporaryFile(dir=output, prefix=".manifest_", delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                check_folders()
                manifest_sha256 = sha256(payload).hexdigest()
                AtomicPublisher().publish(temporary, output / "BatchManifest.json", manifest_sha256)
                read_pinned_manifest(output / "BatchManifest.json", manifest_sha256)
            finally:
                temporary.unlink(missing_ok=True)
            summary.update(passed=True, run_status="completed", manifest_sha256=manifest_sha256)
        except Exception as exc:
            summary.update(failure_stage=phase, error_type=type(exc).__name__)
            if summary["output_directory"] is not None:
                summary["run_status"] = "manual_review"
        if approval is not None:
            summary["approval_verified"] = approval_verified
            summary["approval"] = approval.reference() if approval_verified else None
        return summary
