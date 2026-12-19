"""ExcelTrust local validation-gated pipeline."""

import json
import os
import tempfile

from datetime import datetime, timezone
from fnmatch import fnmatch
from pathlib import Path
from uuid import uuid4

from exceltrust.config import PipelineConfig
from exceltrust.orchestration.workbook_processor import (
    WorkbookProcessor,
)
from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.cloud_execution import (
    CloudPreviewExecutor,
)
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.audit import AuditTrail
from exceltrust.reporting.manager import ReportingManager
from exceltrust.governance.security import (
    safe_join,
    validate_filename,
)
from exceltrust.governance.publication import (
    AtomicPublisher,
    PublicationResult,
)
from exceltrust.models import (
    SourceType,
    Severity,
)
from exceltrust.orchestration.connector_runtime import (
    ConnectorRuntime,
)

from exceltrust.models import FileMetadata
from exceltrust.validation.integrity import (
    assert_file_integrity,
)

from exceltrust.validation.formulas import FormulaValidator
from exceltrust.validation.data_loss import DataLossValidator
from exceltrust.validation.gate import ValidationGate

from exceltrust.transformations.values_only import (
    ValuesOnlyTransformer,
)

from exceltrust.orchestration.checkpoint import (
    CheckpointStore,
)

from exceltrust.orchestration.recovery import RecoveryManager

from exceltrust.orchestration.monitoring import (
    PerformanceMonitor,
)


class ExcelTrustPipeline:

    def __init__(self, config: PipelineConfig):

        self.config = config
        self.workbook_processor = WorkbookProcessor(config)

        self.run_id = str(uuid4())

        self.monitor = PerformanceMonitor()

        self.transformer = ValuesOnlyTransformer()

        self.formula_validator = FormulaValidator()

        self.data_loss_validator = DataLossValidator(
            absolute_tolerance=(
                config.validation.numeric_absolute_tolerance
            ),
            relative_tolerance=(
                config.validation.numeric_relative_tolerance
            ),
        )

        self.gate = ValidationGate()

    def _check_supported_configuration(self):

        config = self.config

        if (
            config.source.type != SourceType.LOCAL
            or config.destination.type != SourceType.LOCAL
        ):

            raise PipelineError(
                "Cloud pipeline integration is not enabled."
            )

        if config.processing.engine.value not in {
            "auto", "openpyxl"
        }:

            raise PipelineError(
                "Unsupported local pipeline engine."
            )

        if config.processing.recalculate_formulas:

            raise PipelineError(
                "Formula recalculation is unavailable "
                "in this local integration."
            )

        if not config.processing.values_only:

            raise PipelineError(
                "Only values-only processing is supported."
            )

        if config.processing.max_workers != 1:

            raise PipelineError(
                "This pipeline requires a single worker."
            )

        if set(config.source.extensions) != {".xlsx"}:

            raise PipelineError(
                "This integration supports .xlsx files only."
           )
    def preview_cloud(self) -> dict:
        """Execute read-only cloud workbook processing."""
        executor = CloudPreviewExecutor(
        self.config,
        processor=self.workbook_processor,
    )
        return executor.run()
    def publish_cloud(self, *, confirm_publication: bool = False) -> dict:
        """Explicitly run journal-backed cloud publication; never implicit."""
        from exceltrust.orchestration.cloud_publication_execution import (
            CloudPublicationExecutor,
        )

        executor = CloudPublicationExecutor(
            self.config,
            processor=self.workbook_processor,
        )
        return executor.run(confirm_publication=confirm_publication)

    def discover_sources(self) -> list[FileMetadata]:
        """Discover sources through the configured storage provider."""
        runtime = ConnectorRuntime(self.config)
        with runtime.session():
            return runtime.discover()
    def discover(self) -> list[Path]:

        root = Path(
            self.config.source.local_path
        ).resolve()

        if not root.is_dir():

            raise PipelineError(
                "Source directory is unavailable."
            )

        candidates = (
            root.rglob("*")
            if self.config.source.recursive
            else root.iterdir()
        )

        files = []

        for path in candidates:

            if path.is_symlink() or not path.is_file():
                continue

            if not path.resolve().is_relative_to(root):
                continue

            if path.suffix.lower() != ".xlsx":
                continue

            if any(
                fnmatch(path.name, pattern)
                for pattern in self.config.source.exclude_patterns
            ):
                continue

            files.append(path)

        return sorted(files)

    def _publish(
        self,
        staged: Path,
        destination: Path,
        expected_checksum: str,
    ) -> PublicationResult:
        return AtomicPublisher().publish(
            source=staged,
            destination=destination,
            expected_checksum=expected_checksum,
        )

    def run(self) -> dict:

        self._check_supported_configuration()

        config = self.config

        started_at = datetime.now(
            timezone.utc
        ).isoformat()

        with self.monitor.measure("discovery"):

            files = self.discover()

        if not files:

            raise PipelineError(
                "No eligible source workbooks found."
            )

        source_root = Path(
            config.source.local_path
        ).resolve()

        destination_root = (
            source_root
            if config.destination.use_source_folder
            else Path(config.destination.local_path).resolve()
        )

        if (
            destination_root == source_root
            and not config.destination.use_source_folder
        ):

            raise PipelineError(
                "Source and destination cannot be identical."
            )

        if (
            config.source.recursive
            and destination_root.is_relative_to(source_root)
        ):

            raise PipelineError(
                "Recursive discovery conflicts with destination."
            )

        timestamp = datetime.now(
            timezone.utc
        ).strftime("%Y%m%d_%H%M%S")

        folder_name = validate_filename(
            f"{config.destination.folder_prefix}_"
            f"{timestamp}_{self.run_id[:8]}"
        )

        run_root = destination_root / folder_name

        run_root.mkdir(
            parents=True,
            exist_ok=False,
        )

        published_root = run_root / "values_only"
        evidence_root = run_root / "governance"

        published_root.mkdir()
        evidence_root.mkdir()

        audit = AuditTrail(
            evidence_root / "audit.jsonl",
            run_id=self.run_id,
            hash_chain=True,
        )

        checkpoint = CheckpointStore(
            evidence_root / "checkpoint.json",
            run_id=self.run_id,
            configuration_hash=config.configuration_hash(),
        )

        results = []

        audit.record(
            event_type="run_started",
            component="pipeline",
            message="Pipeline execution started.",
            details={"discovered_files": len(files)},
        )

        for source in files:

            file_id = str(uuid4())

            result = {
                "file_id": file_id,
                "source_file": source.name,
                "status": "failed",
                "destination_file": None,
                "source_checksum": None,
                "destination_checksum": None,
                "validation_results": [],
                "error_type": None,
            }

            registered = False
            publication_attempted = False
            publication_completed = False
            destination = None
            destination_checksum = None
            result["recovery_required"] = False
            result["publication_state"] = "not_attempted"

            try:

                with self.monitor.measure("source_integrity"):

                    assert_file_integrity(
                        source,
                        config.security,
                    )

                    source_checksum = sha256_file(source)

                result["source_checksum"] = source_checksum

                checkpoint.register(
                    file_id,
                    source_checksum,
                    source_reference=str(source.resolve()),
                )

                registered = True

                checkpoint.transition(
                    file_id,
                    "running",
                )

                audit.record(
                    event_type="file_started",
                    component="pipeline",
                    message="Workbook processing started.",
                    file_id=file_id,
                )

                output_name = validate_filename(
                    f"{source.stem}"
                    f"{config.destination.filename_suffix}"
                    f"_{file_id[:8]}.xlsx"
                )

                with tempfile.TemporaryDirectory(
                    prefix="exceltrust_"
                ) as temporary_directory:

                    staged = safe_join(
                        temporary_directory,
                        output_name,
                    )

                    with self.monitor.measure("transformation"):

                        self.transformer.transform(
                            source=source,
                            destination=staged,
                            preferred_engine=(
                                config.processing.engine.value
                            ),
                            recalculate_formulas=False,
                            allow_cached_values=(
                                config.processing
                                .allow_cached_formula_values
                            ),
                        )

                    with self.monitor.measure("validation"):

                        validated_candidate_checksum = sha256_file(staged)

                        integrity_results = assert_file_integrity(
                            staged,
                            config.security,
                        )

                        formula_results = (
                            self.formula_validator.validate(
                                staged,
                                require_values_only=True,
                                fail_on_excel_errors=True,
                            )
                        )

                        preservation_results = (
                            self.data_loss_validator
                            .compare_workbooks(
                                source,
                                staged,
                            )
                        )

                        validations = (
                            integrity_results
                            + formula_results
                            + preservation_results
                        )

                        required_checks = [
                            "formula_removal",
                            "worksheets_removed",
                            "worksheets_added",
                            "remaining_formulas",
                            "cells_removed",
                            "cells_added",
                            "cell_values_changed",
                        ]

                        decision = self.gate.evaluate(
                            validations,
                            required_checks=required_checks,
                            allow_warnings=False,
                        )

                        result["validation_results"] = [
                            {
                                "check_name": item.check_name,
                                "status": item.status.value,
                                "severity": item.severity.value,
                            }
                            for item in validations
                        ]

                        if not decision.can_publish:

                            checkpoint.transition(
                                file_id,
                                "rejected",
                            )

                            result["status"] = "rejected"

                            result["gate_reasons"] = list(
                                decision.reasons
                            )

                            audit.record(
                                event_type="file_rejected",
                                component="validation",
                                message="Publication blocked.",
                                severity=Severity.WARNING,
                                file_id=file_id,
                            )

                        else:

                            if sha256_file(source) != source_checksum:

                                raise PipelineError(
                                    "Original source changed."
                                )

                            destination_checksum = sha256_file(
                                staged
                            )

                            if destination_checksum != validated_candidate_checksum:
                                raise PipelineError("Staged workbook changed during validation.")

                            checkpoint.transition(
                                file_id,
                                "validated",
                                destination_checksum,
                            )


                    if decision.can_publish:
                        destination = safe_join(
                            published_root,
                            output_name,
                        )

                        checkpoint.prepare_publication(
                            file_id, str(destination.resolve()), destination_checksum
                        )

                        audit.record(
                            event_type="publication_prepared",
                            component="pipeline",
                            message="Validated output prepared for publication.",
                            file_id=file_id,
                            details={
                                "destination_file": output_name,
                                "destination_checksum": destination_checksum,
                            },
                        )

                        with self.monitor.measure("publication"):

                            publication_attempted = True
                            result["publication_state"] = "attempted"
                            publication = self._publish(
                                staged,
                                destination,
                                destination_checksum,
                            )

                        publication_completed = True
                        result["publication_state"] = "published"
                        result["destination_file"] = output_name
                        result["destination_checksum"] = destination_checksum
                        result["directory_synced"] = publication.directory_synced
                        if not publication.directory_synced:
                            raise PipelineError("Publication durability not confirmed.")

                        checkpoint.transition(
                            file_id,
                            "published",
                            destination_checksum,
                        )

                        result.update(
                            {
                                "status": "published",
                                "destination_file": output_name,
                                "destination_checksum": (
                                    destination_checksum
                                ),
                            }
                        )

                        audit.record(
                            event_type="file_published",
                            component="pipeline",
                            message="Validated workbook published.",
                            file_id=file_id,
                        )

            except Exception as exc:
                result["error_type"] = type(exc).__name__
                result["status"] = "failed"

                # Once publication has been attempted, never assume that
                # an exception means the final file was not created.
                if publication_attempted:
                    result["recovery_required"] = True
                    result["publication_state"] = (
                        "published" if publication_completed else "unknown"
                    )
                    result["destination_file"] = output_name
                    result["destination_checksum"] = destination_checksum
                else:
                    try:
                        if not registered:
                            checkpoint.records()  # detect uncertain persistence
                        if registered:
                            current = checkpoint.get(file_id)["status"]
                            if current in {"running", "validated"}:
                                checkpoint.transition(file_id, "failed")
                    except Exception as checkpoint_error:
                        result["recovery_required"] = True
                        result["checkpoint_error_type"] = type(
                            checkpoint_error
                        ).__name__

                try:
                    audit.record(
                        event_type="file_failed",
                        component="pipeline",
                        message="Workbook processing requires review.",
                        severity=Severity.ERROR,
                        file_id=file_id,
                        details={
                            "error_type": result["error_type"],
                            "recovery_required": result["recovery_required"],
                            "publication_state": result["publication_state"],
                        },
                    )
                except Exception as audit_error:
                    result["recovery_required"] = True
                    result["audit_error_type"] = type(audit_error).__name__

            results.append(result)

            # Stop even under CONTINUE when publication or governance
            # state is uncertain. Do not delete or retry the output.
            if result["recovery_required"] or (
                result["status"] != "published"
                and config.orchestration.failure_policy.value == "stop"
            ):
                break

        summary = {
            "run_id": self.run_id,
            "started_at": started_at,
            "completed_at": datetime.now(
                timezone.utc
            ).isoformat(),
            "configuration_hash": config.configuration_hash(),
            "discovered_files": len(files),
            "processed_files": len(results),
            "unprocessed_files": len(files) - len(results),
            "published_files": sum(
                result["status"] == "published"
                for result in results
            ),
            "failed_files": sum(
                result["status"] == "failed"
                for result in results
            ),
            "rejected_files": sum(
                result["status"] == "rejected"
                for result in results
            ),
            "recovery_required_files": sum(
                bool(result["recovery_required"]) for result in results
            ),
            "results": results,
            "performance": self.monitor.summary(),
            "output_directory": str(run_root),
        }

        try:
            audit.record(
                event_type="run_completed",
                component="pipeline",
                message="Pipeline execution completed.",
                details={
                    "published": summary["published_files"],
                    "failed": summary["failed_files"],
                    "rejected": summary["rejected_files"],
                },
            )

            summary["audit"] = audit.summary()
        except Exception as exc:
            summary["audit"] = {"status": "failed", "error_type": type(exc).__name__}
            summary["governance_error"] = True

        with (run_root / "run_summary.json").open(
            "x",
            encoding="utf-8",
        ) as file:

            json.dump(
                summary,
                file,
                indent=2,
                allow_nan=False,
            )

        self.monitor.to_dataframe().to_csv(
            run_root / "performance_metrics.csv",
            index=False,
        )
        reporting_manager = ReportingManager()

        try:

            manifest = reporting_manager.generate(
                summary=summary,
                performance=self.monitor.to_dataframe(),
                output_directory=run_root / "reports",
                formats=tuple(
                    item.value
                    for item in config.reporting.formats
                ),
            )

            summary["reporting"] = {
                "status": "success",
                "total_reports": manifest["total_reports"],
                "directory": str(run_root / "reports"),
            }

        except Exception as exc:

            summary["reporting"] = {
                "status": "failed",
                "error_type": type(exc).__name__,
            }

        if summary.get("governance_error"):
            summary["reporting"]["status"] = "failed"
            summary["reporting"]["error_type"] = "AuditFinalisationError"

        # Write the updated summary to a temporary file
        # before replacing the existing summary.

        summary_path = run_root / "run_summary.json"

        temporary_summary = None

        try:

            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=run_root,
                prefix=".summary_",
                suffix=".tmp",
                delete=False,
            ) as file:

                temporary_summary = Path(file.name)

                json.dump(
                    summary,
                    file,
                    indent=2,
                    allow_nan=False,
                )

                file.flush()
                os.fsync(file.fileno())

            os.replace(
                temporary_summary,
                summary_path,
            )

        finally:

            if temporary_summary is not None:

                temporary_summary.unlink(
                    missing_ok=True
                )

        return summary

    def recover(self, run_directory: str | Path, *, apply: bool = False) -> dict:
        """Inspect or reconcile an existing local run; never republish files.

        Requires exclusive operator access to the run and trusted directories.
        The original summary and reports remain historical evidence.
        """
        self._check_supported_configuration()
        source_root = Path(self.config.source.local_path).resolve()
        destination_root = (
            source_root if self.config.destination.use_source_folder
            else Path(self.config.destination.local_path).resolve()
        )
        run_root = Path(run_directory).absolute()
        if run_root.is_symlink() or not run_root.is_dir():
            raise PipelineError("Invalid recovery run directory.")
        run_root = run_root.resolve()
        if run_root.parent != destination_root:
            raise PipelineError("Run directory is outside configured destination.")
        evidence = run_root / "governance"
        published = run_root / "values_only"
        checkpoint_path = evidence / "checkpoint.json"
        audit_path = evidence / "audit.jsonl"
        for directory in (evidence, published):
            if directory.is_symlink() or not directory.is_dir():
                raise PipelineError("Invalid recovery directory.")
        for path in (checkpoint_path, audit_path):
            if path.is_symlink() or not path.is_file():
                raise PipelineError("Missing or unsafe recovery evidence.")
        with checkpoint_path.open(encoding="utf-8") as stream:
            run_id = json.load(stream)["state"]["run_id"]
        checkpoint = CheckpointStore(
            checkpoint_path, run_id, self.config.configuration_hash()
        )
        audit = AuditTrail(audit_path, run_id=run_id, hash_chain=True)
        manager = RecoveryManager()
        results = []
        for file_id, record in checkpoint.records().items():
            action, reason = "manual_review", "Missing or unsafe recorded references."
            source_ref = record.get("source_reference")
            intent = record.get("publication_intent")
            destination_ref = intent.get("destination_reference") if isinstance(intent, dict) else None
            if isinstance(source_ref, str) and source_ref:
                source = Path(source_ref)
                destination = Path(destination_ref) if isinstance(destination_ref, str) and destination_ref else None
                if (source.is_absolute() and not source.is_symlink()
                    and source.resolve().is_relative_to(source_root)
                    and (destination is None or (
                        destination.is_absolute() and not destination.is_symlink()
                        and destination.resolve().parent == published
                        and destination.suffix.lower() == ".xlsx"
                        and destination.resolve() != source.resolve()
                    ))):
                    decision = manager.assess(record, source, destination)
                    action, reason = decision.action, decision.reason
                    if apply and action == "reconcile":
                        if os.name != "posix":
                            action, reason = "manual_review", "Directory durability unavailable."
                        else:
                            # Sync existing bytes and directory before recording success.
                            with destination.open("rb") as stream:
                                os.fsync(stream.fileno())
                            fd = os.open(published, os.O_RDONLY | os.O_DIRECTORY)
                            try:
                                os.fsync(fd)
                            finally:
                                os.close(fd)
                            decision = manager.assess(record, source, destination)
                            if decision.action != "reconcile":
                                action, reason = decision.action, decision.reason
                            else:
                                audit.record(event_type="recovery_verified", component="recovery",
                                    message="Existing publication verified for reconciliation.", file_id=file_id)
                                checkpoint.record_recovery(file_id, "reconcile", reason)
                                checkpoint.transition(file_id, "published", record["destination_checksum"])
                                action = "reconciled"
            results.append({"file_id": file_id, "action": action, "reason": reason})
        return {"run_id": run_id, "applied": apply, "results": results,
                "manual_review": sum(r["action"] == "manual_review" for r in results),
                "pending_processing": sum(r["action"] == "process" for r in results)}
