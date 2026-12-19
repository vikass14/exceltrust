"""Read-only cloud workbook processing and validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from uuid import uuid4

from exceltrust.config import PipelineConfig

from exceltrust.connectors.factory import (
    create_connector,
)

from exceltrust.exceptions import (
    PipelineError,
    FileIntegrityError,
)

from exceltrust.models import (
    SourceType,
    FileMetadata,
)

from exceltrust.governance.checksum import (
    sha256_file,
)

from exceltrust.governance.retention import (
    TemporaryWorkspace,
)

from exceltrust.orchestration.connector_runtime import (
    ConnectorRuntime,
)

from exceltrust.orchestration.workbook_processor import (
    WorkbookProcessor,
)


from exceltrust.orchestration.storage_capacity import (
    StorageCapacityManager,
)


# ============================================================
# EXECUTION RESULT
# ============================================================

@dataclass
class CloudPreviewSummary:

    run_id: str

    configuration_hash: str

    source_type: str

    discovered_files: int = 0

    validated_files: int = 0

    rejected_files: int = 0

    failed_files: int = 0

    results: list[dict] = field(
        default_factory=list
    )

    @property
    def unprocessed_files(self) -> int:

        return (
            self.discovered_files
            - self.validated_files
            - self.rejected_files
            - self.failed_files
        )

    @property
    def passed(self) -> bool:

        return (
            self.discovered_files > 0
            and self.validated_files
            == self.discovered_files
            and self.rejected_files == 0
            and self.failed_files == 0
        )

    def to_dict(self) -> dict:

        return {
            "run_id": self.run_id,
            "configuration_hash": (
                self.configuration_hash
            ),
            "source_type": self.source_type,
            "execution_mode": "cloud_preview",
            "passed": self.passed,
            "discovered_files": self.discovered_files,
            "validated_files": self.validated_files,
            "rejected_files": self.rejected_files,
            "failed_files": self.failed_files,
            "unprocessed_files": (
                self.unprocessed_files
            ),
            "published_files": 0,
            "publication_enabled": False,
            "results": self.results,
        }


# ============================================================
# CLOUD EXECUTION
# ============================================================

class CloudPreviewExecutor:
    """Process remote workbooks without publishing outputs."""

    def __init__(
        self,
        config: PipelineConfig,
        connector_factory: Callable = create_connector,
        processor: WorkbookProcessor | None = None,
    ):

        self.config = config
        self.capacity = StorageCapacityManager(security=config.security)

        self.runtime = ConnectorRuntime(
            config,
            connector_factory=connector_factory,
        )

        self.processor = (
            processor
            if processor is not None
            else WorkbookProcessor(config)
        )

    def _check_configuration(self) -> None:

        if self.config.source.type not in {
            SourceType.SHAREPOINT,
            SourceType.ONEDRIVE,
        }:

            raise PipelineError(
                "Cloud preview requires a cloud source."
            )

        if (
            self.config.source.type
            != self.config.destination.type
        ):

            raise PipelineError(
                "Mixed storage providers are unsupported."
            )

        if not self.config.security.cleanup_temporary_files:

            raise PipelineError(
                "Cloud preview requires temporary cleanup."
            )

        if self.config.security.retain_failed_files:

            raise PipelineError(
                "Cloud preview cannot retain failed workbooks."
            )

    def _workspace_root(self) -> Path:

        root = Path(
            self.config.orchestration.working_directory
        ).absolute()

        for path in (
            root,
            *root.parents,
        ):

            if path.is_symlink():

                raise PipelineError(
                    "Symbolic-link workspace paths "
                    "are prohibited."
                )

        return root

    @staticmethod
    def _new_result(source: FileMetadata) -> dict:
        processing_id = uuid4().hex
        return {
            "processing_id": processing_id,
            "status": "failed",
            "source_checksum": None,
            "destination_checksum": None,
            "source_size_bytes": source.size_bytes,
            "destination_size_bytes": None,
            "validation_checks": [],
            "publication_state": "not_attempted",
            "error_type": None,
            "capacity_assessments": [],
            "workspace_cleanup": "not_verified",
            "failure_stage": None,
        }

    def _process_source(
        self,
        source: FileMetadata,
        workspace: TemporaryWorkspace,
        *,
        publish_validated: Callable | None = None,
    ) -> dict:

        result = self._new_result(source)
        processing_id = result["processing_id"]

        stage = "workspace_access"
        try:
            snapshot = workspace.file_path(
                "downloads",
                f"{processing_id}.xlsx",
            )

            candidate = workspace.file_path(
                "processed",
                f"{processing_id}_values_only.xlsx",
            )


            # --------------------------------------------
            # 1. Check source and staging capacity
            # --------------------------------------------

            stage = "before_download"
            assessment = self.capacity.assess_before_download(
                workspace.directory("downloads"), source.size_bytes
            )
            result["capacity_assessments"].append(assessment.to_dict())
            assessment.require()
            stage = "source_verification"

            self.runtime.verify_source(source)

            # --------------------------------------------
            # 2. Download into temporary storage
            # --------------------------------------------

            stage = "download"
            self.runtime.connector.download(
                source,
                snapshot,
            )

            if (
                snapshot.is_symlink()
                or not snapshot.is_file()
            ):

                raise FileIntegrityError(
                    "Downloaded snapshot is unavailable."
                )

            if (
                snapshot.stat().st_size
                != source.size_bytes
            ):

                raise FileIntegrityError(
                    "Downloaded snapshot size mismatch."
                )

            checksum = sha256_file(snapshot)

            if (
                not source.sha256
                or source.sha256 != checksum
            ):

                raise FileIntegrityError(
                    "Downloaded snapshot checksum mismatch."
                )

            result["source_checksum"] = checksum

            self.runtime.verify_source(source)

            # --------------------------------------------
            # 3. Transform and validate
            # --------------------------------------------

            stage = "before_processing"
            assessment = self.capacity.assess_before_processing(
                workspace.directory("processed"), snapshot
            )
            result["capacity_assessments"].append(assessment.to_dict())
            assessment.require()
            stage = "processing"
            outcome = self.processor.process(
                source=snapshot,
                destination=candidate,
                expected_source_checksum=checksum,
            )

            result["destination_checksum"] = (
                outcome.destination_checksum
            )

            result["destination_size_bytes"] = (
                outcome.destination_size_bytes
            )

            # Retain check names and statuses only.
            # Detailed observed values may be sensitive.

            result["validation_checks"] = [
                {
                    "check_name": check.check_name,
                    "status": check.status.value,
                    "severity": check.severity.value,
                }
                for check in outcome.validation_results
            ]

            if not outcome.can_publish:

                result["status"] = "rejected"

                return result

            # --------------------------------------------
            # 4. Verify candidate and original source
            # --------------------------------------------

            stage = "final_verification"
            self.processor.verify_candidate(
                outcome
            )

            self.runtime.verify_source(source)

            result["status"] = "validated"

            # A preview never supplies a publication callback. The new
            # explicit executor uses the same validation path and publishes
            # while the isolated candidate still exists.
            if publish_validated is not None:
                stage = "publication"
                publish_validated(source, outcome, result)

            return result

        except Exception as exc:

            # Avoid exposing raw Graph responses,
            # workbook contents, URLs or credentials.

            result["status"] = "failed"
            result["failure_stage"] = stage

            result["error_type"] = (
                type(exc).__name__
            )

            return result

    def run(self) -> dict:

        self._check_configuration()

        root = self._workspace_root()

        run_id = uuid4().hex

        summary = CloudPreviewSummary(
            run_id=run_id,
            configuration_hash=(
                self.config.configuration_hash()
            ),
            source_type=(
                self.config.source.type.value
            ),
        )

        # Connect once for the entire preview run.

        with self.runtime.session():

            sources = self.runtime.discover()

            summary.discovered_files = len(
                sources
            )

            for source in sources:

                # Isolate each workbook and clean it
                # before processing the next workbook.

                result = None
                workspace_failure = False
                try:
                    with TemporaryWorkspace(
                        root=root,
                        run_id=run_id,
                        cleanup=True,
                        retain_on_failure=False,
                    ) as workspace:
                        result = self._process_source(source, workspace)
                    result["workspace_cleanup"] = "verified"
                except Exception as exc:
                    workspace_failure = True
                    stage = "workspace_cleanup" if result is not None else "workspace_initialisation"
                    if result is None:
                        result = self._new_result(source)
                    result["prior_status"] = result["status"]
                    result["prior_error_type"] = result["error_type"]
                    result["status"] = "failed"
                    result["failure_stage"] = stage
                    result["error_type"] = type(exc).__name__
                    result["workspace_cleanup"] = "not_verified"

                summary.results.append(result)

                status = result["status"]

                if status == "validated":

                    summary.validated_files += 1

                elif status == "rejected":

                    summary.rejected_files += 1

                else:

                    summary.failed_files += 1

                if workspace_failure:
                    break

                if (
                    status != "validated"
                    and self.config.orchestration
                    .failure_policy.value.lower() == "stop"
                ):

                    break

        return summary.to_dict()
