"""Stage a complete validated batch before authorizing any cloud mutation."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from exceltrust.exceptions import CheckpointError, PipelineError, RemoteVerificationError
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, MergeInput
from exceltrust.orchestration.batch_reports import BatchReportsProcessor
from exceltrust.orchestration.cloud_batch_plan import CloudBatchPlan
from exceltrust.orchestration.cloud_folder_publication import CloudFolderPublisher
from exceltrust.orchestration.cloud_journal import (
    CloudMutationIntent, CloudMutationReceipt, JournalSource, DERIVED_TARGETS as ARTIFACT_FOLDERS,
)
from exceltrust.orchestration.cloud_publication_execution import CloudPublicationExecutor
from exceltrust.orchestration.cloud_publisher import CloudPublisher, _check_file, _source_evidence, _provider
from exceltrust.orchestration.cloud_run_store import CloudRunStore
from exceltrust.orchestration.duplicate_report import DuplicateReportProcessor
from exceltrust.orchestration.long_report import LongFormatProcessor
from exceltrust.orchestration.schema_report import SchemaReportProcessor
from exceltrust.orchestration.workbook_evidence import WorkbookProcessingOutcome

@dataclass(frozen=True)
class AcceptedSource:
    metadata: object = field(repr=False)
    outcome: WorkbookProcessingOutcome = field(repr=False)
    evidence: JournalSource = field(repr=False)

    @classmethod
    def capture(cls, source, outcome):
        evidence = _source_evidence(source)
        if (
            not isinstance(outcome, WorkbookProcessingOutcome)
            or outcome.can_publish is not True
            or outcome.source_checksum != evidence.sha256
            or outcome.source_size_bytes != evidence.size_bytes
        ):
            raise PipelineError("Incomplete accepted source evidence.")
        return cls(source, outcome, JournalSource(
            evidence.provider, evidence.drive_id, evidence.item_id,
            evidence.etag, evidence.name, evidence.sha256, evidence.size_bytes,
        ))

    def verify(self, connector, workspace):
        observed = _source_evidence(self.metadata)
        expected = self.evidence
        if (
            (observed.provider, observed.drive_id, observed.item_id, observed.etag,
             observed.name, observed.sha256, observed.size_bytes)
            != (expected.provider, expected.drive_id, expected.item_id, expected.etag,
                expected.name, expected.sha256, expected.size_bytes)
        ):
            raise PipelineError("Accepted source metadata changed.")
        outcome = self.outcome
        snapshot = workspace.file_path("downloads", Path(outcome.source).name)
        candidate = workspace.file_path("processed", Path(outcome.destination).name)
        if snapshot != Path(outcome.source).absolute() or candidate != Path(outcome.destination).absolute():
            raise PipelineError("Accepted paths are outside their workspace.")
        if _check_file(snapshot, expected.sha256, expected.size_bytes) == _check_file(
            candidate, outcome.destination_checksum, outcome.destination_size_bytes
        ):
            raise PipelineError("Source and candidate identities coincide.")
        if connector.verify_source(self.metadata) is not True:
            raise PipelineError("An original source changed.")
        if _source_evidence(self.metadata) != observed:
            raise PipelineError("Original source evidence changed during verification.")


@dataclass(frozen=True)
class DerivedArtifact:
    role: str
    path: Path = field(repr=False)
    sha256: str
    size_bytes: int

    def verify(self, workspace):
        filename = ARTIFACT_FOLDERS[self.role][1]
        if self.path.absolute() != workspace.file_path("staging", filename):
            raise PipelineError("Derived artifact path is invalid.")
        _check_file(self.path, self.sha256, self.size_bytes)


class CloudBatchPublicationExecutor(CloudPublicationExecutor):
    """One selected sheet, one private batch, no remote writes on staging failure."""

    def _stage_artifacts(self, workspace, accepted, plan):
        max_cells = plan.max_cells_per_stage
        inputs = tuple(MergeInput(item.evidence.name, item.outcome) for item in accepted)

        def reserve(outputs=1):
            # Conservative disk headroom for one additional maximum-sized
            # output plus the configured reserve. Earlier outputs remain staged.
            required = self.capacity.policy.reserve_bytes + outputs * int(
                self.config.security.max_file_size_mb * 1024**2
            )
            if self.capacity.available_bytes(workspace.directory("staging")) < required:
                raise PipelineError("Insufficient batch staging headroom.")

        reserve()
        merged = BatchMergeProcessor(max_cells=max_cells).merge(
            workspace, inputs, sheet_name=plan.sheet_name, header_row=plan.header_row,
            harmonisation=plan.harmonisation.to_plan() if plan.harmonisation else None,
        )
        reserve()
        duplicates = DuplicateReportProcessor(max_cells=max_cells).report(
            workspace, merged, key_columns=plan.duplicate_key_columns or None,
        )
        reserve()
        long = LongFormatProcessor(max_cells=max_cells).reshape(
            workspace, merged, id_columns=plan.long_id_columns, value_columns=plan.long_value_columns,
        )
        reserve()
        schema = SchemaReportProcessor(max_cells=max_cells).report(workspace, merged)
        reserve(4)
        reports = BatchReportsProcessor(max_cells=max_cells).report(
            workspace, merged, inputs, duplicates=duplicates, long=long, schema=schema,
            notes_sheets=plan.notes_sheets, require_notes=plan.require_notes,
        )
        return tuple(DerivedArtifact(role, artifact.path, artifact.sha256, artifact.size_bytes)
                     for role, artifact in (
                         ("merged", merged), ("duplicates", duplicates), ("long", long),
                         ("schema", schema), ("mapping", reports.mapping),
                         ("notes", reports.notes), ("processing", reports.processing),
                     ))

    def _publish_derived(self, journal, connector, artifact, folder, accepted, plan_hash, verify):
        folder_name, filename = ARTIFACT_FOLDERS[artifact.role]
        if folder.name != folder_name or connector.verify_output_folder(folder.item_id) != folder:
            raise PipelineError("Derived output folder changed.")
        intent = CloudMutationIntent(
            uuid4().hex, "derived_file", folder.drive_id, folder.item_id, filename,
            expected_checksum=artifact.sha256, expected_size=artifact.size_bytes,
            folder_parent_id=folder.parent_id, folder_name=folder.name,
            sources=tuple(item.evidence for item in accepted),
            batch_plan_hash=plan_hash, artifact_role=artifact.role,
        )
        journal.register(intent)
        verify()
        journal.begin(intent)
        try:
            result = connector.upload(artifact.path, folder.item_id, filename,
                                      expected_checksum=artifact.sha256)
            if (
                _provider(result) != accepted[0].evidence.provider
                or result.drive_id != folder.drive_id or result.name != filename
                or result.sha256 != artifact.sha256 or result.size_bytes != artifact.size_bytes
                or type(result.size_bytes) is not int
            ):
                raise RemoteVerificationError("Derived artifact receipt mismatch.")
            receipt = CloudMutationReceipt(
                intent.operation_id, result.drive_id, folder.item_id, result.name,
                result.remote_item_id, result.etag, result.sha256, result.size_bytes,
                intent.lineage_checksum,
            )
            verify()
            if connector.verify_output_folder(folder.item_id) != folder:
                raise RemoteVerificationError("Derived destination changed.")
            journal.confirm(receipt)
        except BaseException as failure:
            try:
                journal.mark_uncertain(intent.operation_id)
            except CheckpointError:
                # A durable attempting or verified record remains authoritative.
                raise failure from None
            raise

    def run(self, plan: CloudBatchPlan, *, confirm_publication: bool = False) -> dict:
        if confirm_publication is not True:
            raise PipelineError("Explicit cloud batch publication confirmation is required.")
        if not isinstance(plan, CloudBatchPlan):
            raise PipelineError("A validated cloud batch plan is required.")
        # Revalidate even if a caller used model_construct/model_copy without validation.
        plan = CloudBatchPlan.model_validate(plan.model_dump(mode="python"))
        self._check_publication_configuration()
        configuration_hash = self.config.configuration_hash()
        plan_hash = plan.fingerprint()
        run_id = uuid4().hex
        root = self._workspace_root()
        results = []
        accepted = []
        artifacts = ()
        discovered = 0
        journal = None
        records = ()
        allocation_started = False
        completed = False
        cleanup_verified = False
        failure_stage = "run_store"
        error_type = None

        def require_binding():
            if self.config.configuration_hash() != configuration_hash or plan.fingerprint() != plan_hash:
                raise PipelineError("Cloud batch configuration changed.")

        @contextmanager
        def managed_workspace():
            nonlocal cleanup_verified, failure_stage
            failure = None
            prior_stage = None
            with TemporaryWorkspace(root=root, run_id=run_id, cleanup=True,
                                    retain_on_failure=False) as workspace:
                try:
                    yield workspace
                except Exception as exc:
                    # Cleanup remains mandatory; report verified removal only
                    # if __exit__ itself completes successfully.
                    failure = exc
                    prior_stage = failure_stage
                failure_stage = "workspace_cleanup"
            cleanup_verified = True
            if failure is not None:
                failure_stage = prior_stage
                raise failure

        try:
            with CloudRunStore(root).session() as store:
                failure_stage = "discovery"
                with self.runtime.session():
                    require_binding()
                    sources = self.runtime.discover()
                    discovered = len(sources)
                    if (not sources or discovered > plan.max_sources
                            or sum(source.size_bytes for source in sources) > plan.max_total_source_bytes):
                        raise PipelineError("Batch source count or size is outside configured limits.")
                    names = self._plan_names(sources)
                    if len({source.name.casefold() for source in sources}) != discovered:
                        raise PipelineError("Batch source labels collide.")
                    failure_stage = "staging"
                    with managed_workspace() as workspace:
                        connector = self.runtime.connector

                        def accept(source, outcome, result):
                            accepted.append(AcceptedSource.capture(source, outcome))

                        for source in sources:
                            require_binding()
                            result = self._process_source(source, workspace, publish_validated=accept)
                            results.append(result)
                            if result["status"] != "validated":
                                raise PipelineError("The complete input batch must pass validation.")
                        if len(accepted) != discovered:
                            raise PipelineError("Batch acceptance evidence is incomplete.")
                        artifacts = self._stage_artifacts(workspace, tuple(accepted), plan)
                        if tuple(artifact.role for artifact in artifacts) != tuple(ARTIFACT_FOLDERS):
                            raise PipelineError("Incomplete artifact set.")
                        max_bytes = self.config.security.max_file_size_mb * 1024**2

                        def verify_batch():
                            require_binding()
                            for item in accepted:
                                if not 0 < item.outcome.destination_size_bytes <= max_bytes:
                                    raise PipelineError("Values-only candidate exceeds output limit.")
                                item.verify(connector, workspace)
                            for artifact in artifacts:
                                if not 0 < artifact.size_bytes <= max_bytes:
                                    raise PipelineError("Derived artifact exceeds output limit.")
                                artifact.verify(workspace)

                        verify_batch()
                        failure_stage = "publication"
                        allocation_started = True
                        journal = store.create(run_id, configuration_hash)
                        folders = CloudFolderPublisher(connector, journal)
                        publisher = CloudPublisher(connector, journal=journal)
                        run_folder = folders.create_root(self.config.destination.folder_prefix)
                        children = {}
                        for name in dict.fromkeys(["values", *(v[0] for v in ARTIFACT_FOLDERS.values())]):
                            verify_batch()
                            children[name] = folders.create_subfolder(run_folder, name)
                        for item, result in zip(accepted, results, strict=True):
                            verify_batch()
                            publication = publisher.prepare(
                                item.metadata, item.outcome, children["values"].item_id,
                                names[self.runtime.source_identity(item.metadata)],
                            )
                            result["publication_id"] = publication.publication_id
                            receipt = publisher.publish(publication, item.metadata)
                            result.update(receipt.to_dict())
                            result["status"] = "published"
                        for artifact in artifacts:
                            verify_batch()
                            self._publish_derived(
                                journal, connector, artifact, children[ARTIFACT_FOLDERS[artifact.role][0]],
                                tuple(accepted), plan_hash, verify_batch,
                            )
                        verify_batch()
                        for folder in (run_folder, *children.values()):
                            if connector.verify_output_folder(folder.item_id) != folder:
                                raise PipelineError("Published folder hierarchy changed.")
                        failure_stage = "workspace_cleanup"
                    cleanup_verified = True
                    failure_stage = "connector_close"
                failure_stage = "journal_completion"
                require_binding()
                records = journal.records()
                expected = discovered + len(ARTIFACT_FOLDERS) + 1 + len(children)
                if len(records) != expected or any(record.status != "verified" for record in records):
                    raise CheckpointError("Incomplete batch publication evidence.")
                store.complete(journal)
                completed = True
                failure_stage = None
        except Exception as exc:
            completed = False
            error_type = type(exc).__name__
            if journal is not None:
                try:
                    records = journal.records()
                except CheckpointError:
                    records = ()
        # A verified receipt is not rolled back by a later failure. Never
        # advertise full success without cleanup, close and durable completion.
        review = not completed and (
            allocation_started or (failure_stage == "run_store" and error_type == "CheckpointError")
        )
        return {
            "execution_mode": "cloud_batch_publication",
            "run_id": run_id,
            "configuration_hash": configuration_hash,
            "batch_plan_hash": plan_hash,
            "passed": completed,
            "run_status": "completed" if completed else (
                "reconciliation_required" if review else "prepublication_failed"
            ),
            "discovered_files": discovered,
            "validated_files": len(accepted),
            "published_values_files": sum(r.intent.kind == "file" and r.status == "verified" for r in records),
            "published_derived_files": sum(
                r.intent.kind == "derived_file" and r.status == "verified" for r in records
            ),
            "expected_derived_files": len(ARTIFACT_FOLDERS),
            "workspace_cleanup_verified": cleanup_verified,
            "journal_completed": completed,
            "reconciliation_required": review,
            "failure_stage": failure_stage,
            "error_type": error_type,
            "journal_records": [record.to_dict() for record in records],
            "results": results,
        }
