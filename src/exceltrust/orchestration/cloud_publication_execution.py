"""Explicit, journal-backed values-only cloud publication executor.

The existing local pipeline and read-only cloud preview are unchanged entry
points. No cloud writes are authorized by configuration alone.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from exceltrust.connectors.remote_folders import (
    plan_output_folder_name,
    validate_folder_name,
)
from exceltrust.exceptions import PipelineError
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.cloud_execution import CloudPreviewExecutor
from exceltrust.orchestration.cloud_folder_publication import CloudFolderPublisher
from exceltrust.orchestration.cloud_publisher import CloudPublisher
from exceltrust.orchestration.cloud_run_store import CloudRunStore


class CloudPublicationExecutor(CloudPreviewExecutor):
    """Publish only accepted workbooks, using a single connected session."""

    def _check_publication_configuration(self) -> None:
        self._check_configuration()
        config = self.config
        if (
            config.destination.timestamped_folder is not True
            or config.destination.overwrite is not False
            or config.source.recursive is not False
            or set(config.source.extensions) != {".xlsx"}
            or config.processing.max_workers != 1
            or config.processing.values_only is not True
            or config.orchestration.checkpoints is not True
            or config.orchestration.skip_duplicate_content is not False
            or config.governance.include_cell_values_in_logs is not False
            or config.security.redact_sensitive_logs is not True
        ):
            raise PipelineError("Unsupported cloud publication configuration.")
        required = (
            "checksum", "verify_source_unchanged", "verify_upload",
            "detect_data_loss", "fail_on_validation_error",
        )
        if any(getattr(config.validation, name) is not True for name in required):
            raise PipelineError("Required cloud publication validation is disabled.")
        # Validate the full generated timestamped name, not only its prefix.
        plan_output_folder_name(config.destination.folder_prefix)

    def _plan_names(self, sources) -> dict[tuple[str, ...], str]:
        """Reserve all names before any remote mutation, including collisions."""
        names = {}
        used = set()
        for source in sources:
            identity = self.runtime.source_identity(source)
            stem = Path(source.name).stem
            name = validate_folder_name(
                stem + self.config.destination.filename_suffix + ".xlsx"
            )
            if name.casefold() in used or identity in names:
                raise PipelineError("Cloud output names or source identities collide.")
            names[identity] = name
            used.add(name.casefold())
        return names

    def run(self, *, confirm_publication: bool = False) -> dict:
        """A new run, never a resume. Default invocation cannot mutate remotely."""
        if confirm_publication is not True:
            raise PipelineError("Explicit cloud publication confirmation is required.")
        self._check_publication_configuration()
        configuration_hash = self.config.configuration_hash()
        root = self._workspace_root()
        run_id = uuid4().hex
        results = []
        discovered = 0
        review = False
        output_created = False
        cleanup_failures = 0

        def require_configuration() -> None:
            if self.config.configuration_hash() != configuration_hash:
                raise PipelineError("Cloud configuration changed during publication.")

        with CloudRunStore(root).session() as store:
            # Read-only preflight/discovery can fail safely without leaving a
            # journal. Once a run is allocated, any interruption or close
            # failure leaves it unsealed and blocks new publication.
            with self.runtime.session():
                require_configuration()
                sources = self.runtime.discover()
                discovered = len(sources)
                names = self._plan_names(sources)
                require_configuration()
                journal = store.create(run_id, configuration_hash)
                connector = self.runtime.connector
                folders = CloudFolderPublisher(connector, journal)
                publisher = CloudPublisher(connector, journal=journal)
                values_folder = None

                def publish(source, outcome, result: dict) -> None:
                    nonlocal values_folder, output_created
                    require_configuration()
                    # Refuse over-limit candidates before even creating a folder.
                    if not (
                        type(outcome.destination_size_bytes) is int
                        and 0 < outcome.destination_size_bytes
                        <= self.config.security.max_file_size_mb * 1024 * 1024
                    ):
                        raise PipelineError("Cloud candidate violates output size restrictions.")
                    name = names[self.runtime.source_identity(source)]
                    if values_folder is None:
                        run_folder = folders.create_root(self.config.destination.folder_prefix)
                        output_created = True
                        require_configuration()
                        values_folder = folders.create_subfolder(run_folder, "values")
                    require_configuration()
                    plan = publisher.prepare(source, outcome, values_folder.item_id, name)
                    result["publication_id"] = plan.publication_id
                    result["publication_state"] = "prepared"
                    require_configuration()
                    receipt = publisher.publish(plan, source)
                    # The publisher returns only after its verified receipt
                    # has been committed to the journal.
                    result.update(receipt.to_dict())
                    result["status"] = "published"

                for source in sources:
                    result = None
                    workspace_failure = False
                    try:
                        require_configuration()
                        with TemporaryWorkspace(
                            root=root, run_id=run_id, cleanup=True, retain_on_failure=False,
                        ) as workspace:
                            result = self._process_source(
                                source, workspace, publish_validated=publish,
                            )
                        result["workspace_cleanup"] = "verified"
                    except Exception as exc:
                        workspace_failure = True
                        stage = "workspace_cleanup" if result is not None else "workspace_initialisation"
                        if result is None:
                            result = self._new_result(source)
                        result["prior_status"] = result["status"]
                        result["prior_error_type"] = result["error_type"]
                        # A cleanup failure cannot undo a verified cloud upload.
                        if result["status"] != "published":
                            result["status"] = "failed"
                        result["failure_stage"] = stage
                        result["error_type"] = type(exc).__name__
                        result["workspace_cleanup"] = "not_verified"
                    results.append(result)

                    if workspace_failure:
                        cleanup_failures += 1
                        review = True
                        break
                    if result["failure_stage"] == "publication" or publisher.blocked:
                        # A publication-stage error is never governed by the
                        # normal per-workbook continue/quarantine policy.
                        review = True
                        break
                    if (
                        result["status"] != "published"
                        and self.config.orchestration.failure_policy.value.lower() == "stop"
                    ):
                        break

            # Inspect only after connector closure. Durable records, rather than
            # an in-memory exception label, determine unresolved evidence.
            records = journal.records()
            unresolved = [record for record in records if record.status != "verified"]
            review = review or bool(unresolved)
            record_by_id = {record.intent.operation_id: record for record in records}
            for result in results:
                record = record_by_id.get(result.get("publication_id"))
                if record is not None:
                    result["publication_state"] = record.status

            require_configuration()
            if not review:
                store.complete(journal)

        published = sum(result["status"] == "published" for result in results)
        rejected = sum(result["status"] == "rejected" for result in results)
        failed = sum(result["status"] == "failed" for result in results)
        unprocessed = discovered - len(results)
        passed = discovered > 0 and published == discovered and not review
        # Names, item IDs, credentials and paths stay out of this summary.
        return {
            "run_id": run_id,
            "configuration_hash": configuration_hash,
            "source_type": self.config.source.type.value,
            "execution_mode": "cloud_publication",
            "publication_enabled": True,
            "passed": passed,
            "run_status": (
                "reconciliation_required" if review
                else "completed" if passed
                else "completed_with_errors" if discovered else "no_files"
            ),
            "discovered_files": discovered,
            "processed_files": len(results),
            "published_files": published,
            "rejected_files": rejected,
            "failed_files": failed,
            "unprocessed_files": unprocessed,
            "cleanup_failures": cleanup_failures,
            "output_root_verified": output_created,
            "reconciliation_required": review,
            "journal_completed": not review,
            "unresolved_mutations": len(unresolved),
            "journal_records": [record.to_dict() for record in records],
            "results": results,
        }
