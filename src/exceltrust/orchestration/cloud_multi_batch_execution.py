"""Cloud execution of the reusable multi-worksheet plan.

All workbook candidates and derived artifacts are staged before any remote
mutation. The complete publication tree is durable before folder creation;
a partial run cannot be sealed as complete.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from exceltrust.connectors.remote_folders import plan_output_folder_name
from exceltrust.exceptions import CheckpointError, PipelineError, RemoteVerificationError
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.assessment_evidence import (
    checked_approval, cloud_destination_fingerprint, cloud_source_fingerprint, PublicationApproval,
)
from exceltrust.orchestration.batch_merge import MergeInput
from exceltrust.orchestration.cloud_batch_execution import AcceptedSource
from exceltrust.orchestration.cloud_folder_publication import CloudFolderPublisher
from exceltrust.orchestration.cloud_journal import CloudMutationIntent, CloudMutationReceipt, DERIVED_TARGETS
from exceltrust.orchestration.cloud_multi_manifest import expected_targets
from exceltrust.orchestration.cloud_publication_execution import CloudPublicationExecutor
from exceltrust.orchestration.cloud_publisher import CloudPublisher, _provider
from exceltrust.orchestration.cloud_run_store import CloudRunStore
from exceltrust.orchestration.multi_worksheet import MultiWorksheetStager, verify_inputs
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan


def build_manifest(plan, staged, accepted, names, runtime, connector, root_name):
    """Bind exact source layouts, accepted rule status and every staged checksum."""
    if staged.plan_hash != plan.fingerprint():
        raise PipelineError("Staging plan fingerprint differs from the requested plan.")
    if tuple(sheet.worksheet_id for sheet in staged.worksheets) != tuple(
        sheet.worksheet_id for sheet in plan.worksheets
    ):
        raise PipelineError("Staged worksheet set differs from the plan.")
    by_name = {item.evidence.name: item for item in accepted}
    selected = plan.select(tuple(by_name))
    values = [{
        "source": asdict(item.evidence),
        "filename": names[runtime.source_identity(item.metadata)],
        "sha256": item.outcome.destination_checksum,
        "size_bytes": item.outcome.destination_size_bytes,
    } for item in accepted]
    worksheets = []
    for specification, sheet in zip(plan.worksheets, staged.worksheets, strict=True):
        if tuple(e.source_file for e in sheet.sources) != selected[specification.worksheet_id]:
            raise PipelineError("Staged contributor set differs from the plan.")
        layouts = []
        for evidence in sheet.sources:
            item = by_name[evidence.source_file]
            layout = specification.source_layouts.get(evidence.source_file, specification)
            if (
                evidence.source_sheet != layout.sheet_name or evidence.header_row != layout.header_row
                or evidence.table_layout != layout.table_layout
                or evidence.source_checksum != item.evidence.sha256
                or evidence.source_size_bytes != item.evidence.size_bytes
                or evidence.candidate_checksum != item.outcome.destination_checksum
                or evidence.candidate_size_bytes != item.outcome.destination_size_bytes
                or evidence.candidate_name != Path(item.outcome.destination).name
            ):
                raise PipelineError("Staged source or layout evidence changed.")
            layouts.append({
                "source_file": evidence.source_file, "source_sheet": evidence.source_sheet,
                "header_row": evidence.header_row, "rows": evidence.input_rows,
                **({"table_layout": evidence.table_layout.model_dump(mode="json")}
                   if evidence.table_layout is not None else {}),
            })
        roles = tuple(role for role in DERIVED_TARGETS if role != "long" or specification.long_id_columns)
        if tuple(a.role for a in sheet.artifacts) != roles:
            raise PipelineError("Staged artifact roles differ from the plan.")
        rules = specification.validation_rules
        if rules is None:
            if sheet.rule_gate != "not_configured" or sheet.rule_checks:
                raise PipelineError("Unexpected business rule evidence.")
        elif (
            tuple(check[0] for check in sheet.rule_checks) != tuple(rule.name for rule in rules.rules)
            or sheet.rule_gate not in {"accepted", "review_required"}
            or (sheet.rule_gate == "review_required" and not specification.allow_rule_warnings)
        ):
            raise PipelineError("Incomplete business rule evidence.")
        for artifact in sheet.artifacts:
            filename = (
                f"{sheet.worksheet_id}__{DERIVED_TARGETS[artifact.role][1]}"
            )
            # All report filenames follow the role-specific local staging convention.
            if artifact.path.name != filename:
                raise PipelineError("Staged artifact filename does not match its role.")
        worksheets.append({
            "worksheet_id": sheet.worksheet_id, "sources": layouts,
            "rows": sheet.rows, "columns": sheet.columns, "rule_gate": sheet.rule_gate,
            "rule_checks": [list(check) for check in sheet.rule_checks],
            "artifacts": [{"role": a.role, "sha256": a.sha256, "size_bytes": a.size_bytes}
                          for a in sheet.artifacts],
        })
    manifest = {
        "version": 1, "batch_plan_hash": staged.plan_hash,
        "drive_id": connector.output_drive_id, "anchor_id": connector.output_parent_id,
        "root_name": root_name, "values": values, "worksheets": worksheets,
    }
    expected_targets(manifest)
    return manifest


class CloudMultiBatchPublicationExecutor(CloudPublicationExecutor):
    """One new timestamped run, serial writes, no automatic restart or adoption."""

    def _publish_artifact(self, journal, connector, artifact, folder, worksheet_id,
                          contributors, plan_hash, verify):
        filename = f"{worksheet_id}__{DERIVED_TARGETS[artifact.role][1]}"
        if folder.name != worksheet_id or connector.verify_output_folder(folder.item_id) != folder:
            raise PipelineError("Worksheet destination folder changed.")
        intent = CloudMutationIntent(
            uuid4().hex, "derived_file", folder.drive_id, folder.item_id, filename,
            expected_checksum=artifact.sha256, expected_size=artifact.size_bytes,
            folder_parent_id=folder.parent_id, folder_name=folder.name,
            sources=tuple(contributors), batch_plan_hash=plan_hash,
            artifact_role=artifact.role, worksheet_id=worksheet_id,
        )
        journal.register(intent)
        verify()
        journal.begin(intent)
        try:
            result = connector.upload(artifact.path, folder.item_id, filename,
                                      expected_checksum=artifact.sha256)
            if (
                _provider(result) != contributors[0].provider
                or result.drive_id != folder.drive_id or result.name != filename
                or result.sha256 != artifact.sha256
                or type(result.size_bytes) is not int or result.size_bytes != artifact.size_bytes
            ):
                raise RemoteVerificationError("Worksheet artifact receipt mismatch.")
            receipt = CloudMutationReceipt(
                intent.operation_id, result.drive_id, folder.item_id, result.name,
                result.remote_item_id, result.etag, result.sha256, result.size_bytes,
                intent.lineage_checksum,
            )
            verify()
            if connector.verify_output_folder(folder.item_id) != folder:
                raise RemoteVerificationError("Worksheet destination changed.")
            journal.confirm(receipt)
        except BaseException:
            try:
                journal.mark_uncertain(intent.operation_id)
            except CheckpointError:
                pass  # a durable attempting record is already a blocker
            raise

    def run(self, plan: MultiWorksheetPlan, *, confirm_publication: bool = False,
            approval: PublicationApproval | None = None) -> dict:
        if confirm_publication is not True:
            raise PipelineError("Explicit cloud multi-batch publication confirmation is required.")
        if not isinstance(plan, MultiWorksheetPlan):
            raise PipelineError("A multi-worksheet plan is required.")
        plan = MultiWorksheetPlan.model_validate(plan.model_dump(mode="python"))
        self._check_publication_configuration()
        configuration_hash = self.config.configuration_hash()
        plan_hash = plan.fingerprint()
        approval = checked_approval(approval, configuration_hash, plan_hash, self.config.source.type.value)
        approval_verified = False
        run_id = uuid4().hex
        root = self._workspace_root()
        expected_artifacts = sum(6 + bool(sheet.long_id_columns) for sheet in plan.worksheets)
        accepted = []
        discovered = 0
        records = ()
        journal = None
        manifest_summary = None
        allocation_started = False
        completed = False
        cleanup_verified = False
        failure_stage = "run_store"
        error_type = None

        def require_binding():
            if self.config.configuration_hash() != configuration_hash or plan.fingerprint() != plan_hash:
                raise PipelineError("Cloud multi-batch configuration changed.")

        try:
            with CloudRunStore(root).session() as store:
                failure_stage = "discovery"
                with self.runtime.session():
                    require_binding()
                    sources = self.runtime.discover()
                    discovered = len(sources)
                    plan.select(tuple(source.name for source in sources))
                    if sum(source.size_bytes for source in sources) > plan.max_total_source_bytes:
                        raise PipelineError("Combined cloud source budget exceeded.")
                    names = self._plan_names(sources)
                    failure_stage = "staging"
                    main_failure = None
                    with TemporaryWorkspace(root=root, run_id=run_id, cleanup=True,
                                            retain_on_failure=False) as workspace:
                        try:
                            connector = self.runtime.connector
                            values_bytes = 0
                            max_bytes = self.config.security.max_file_size_mb * 1024**2

                            def accept(source, outcome, result):
                                accepted.append(AcceptedSource.capture(source, outcome))

                            for source in sources:
                                require_binding()
                                result = self._process_source(source, workspace, publish_validated=accept)
                                if result["status"] != "validated" or len(accepted) == 0:
                                    raise PipelineError("Every source must pass workbook validation.")
                                candidate_size = accepted[-1].outcome.destination_size_bytes
                                values_bytes += candidate_size
                                if not 0 < candidate_size <= max_bytes or values_bytes >= plan.max_total_output_bytes:
                                    raise PipelineError("Values-only output exceeds configured limits.")
                            if len(accepted) != discovered:
                                raise PipelineError("Incomplete source acceptance evidence.")
                            inputs = tuple(MergeInput(item.evidence.name, item.outcome) for item in accepted)
                            staged = MultiWorksheetStager(self.capacity).stage(workspace, inputs, plan)
                            root_name = plan_output_folder_name(self.config.destination.folder_prefix)
                            manifest = build_manifest(plan, staged, accepted, names,
                                                      self.runtime, connector, root_name)
                            by_name = {item.evidence.name: item.evidence for item in accepted}

                            def verify_batch():
                                require_binding()
                                if (connector.output_drive_id != manifest["drive_id"]
                                        or connector.output_parent_id != manifest["anchor_id"]):
                                    raise PipelineError("Remote destination binding changed.")
                                verify_inputs(workspace, inputs)
                                for item in accepted:
                                    item.verify(connector, workspace)
                                for sheet in staged.worksheets:
                                    for artifact in sheet.artifacts:
                                        if not 0 < artifact.size_bytes <= max_bytes:
                                            raise PipelineError("Derived workbook exceeds output limit.")
                                        artifact.verify(workspace)

                            verify_batch()
                            if approval is not None:
                                failure_stage = "approval_verification"
                                approval.require_current(self.config.configuration_hash(), plan.fingerprint(),
                                                         source_type=self.config.source.type.value)
                                # Rediscover immediately before authorising writes, not just
                                # rechecking each original item in isolation.
                                current = {(source.drive_id, source.remote_item_id, source.name,
                                            source.etag, source.size_bytes)
                                           for source in self.runtime.discover()}
                                expected = {(item.evidence.drive_id, item.evidence.item_id,
                                             item.evidence.name, item.evidence.etag, item.evidence.size_bytes)
                                            for item in accepted}
                                if current != expected:
                                    raise PipelineError("Approved remote source set changed.")
                                approval.require_inputs(source_set_hash=cloud_source_fingerprint(accepted),
                                                        destination_binding_hash=cloud_destination_fingerprint(connector),
                                                        staged=staged, source_count=len(accepted))
                                manifest["approval"] = approval.reference()
                                expected_targets(manifest)
                                verify_batch()
                                approval.require_current(self.config.configuration_hash(), plan.fingerprint(),
                                                         source_type=self.config.source.type.value)
                                approval_verified = True
                            failure_stage = "publication"
                            allocation_started = True
                            journal = store.create(run_id, configuration_hash, multi_manifest=manifest)
                            verify_batch()
                            folders = CloudFolderPublisher(connector, journal)
                            publisher = CloudPublisher(connector, journal=journal)
                            run_folder = folders.create_root(planned_name=root_name)
                            verify_batch()
                            values_folder = folders.create_subfolder(run_folder, "values")
                            verify_batch()
                            worksheets_folder = folders.create_subfolder(run_folder, "worksheets")
                            sheet_folders = {}
                            for sheet in staged.worksheets:
                                verify_batch()
                                sheet_folders[sheet.worksheet_id] = folders.create_subfolder(
                                    worksheets_folder, sheet.worksheet_id,
                                )
                            for item in accepted:
                                verify_batch()
                                publication = publisher.prepare(
                                    item.metadata, item.outcome, values_folder.item_id,
                                    names[self.runtime.source_identity(item.metadata)],
                                )
                                publisher.publish(publication, item.metadata)
                            for sheet in staged.worksheets:
                                contributors = tuple(by_name[entry.source_file] for entry in sheet.sources)
                                for artifact in sheet.artifacts:
                                    verify_batch()
                                    self._publish_artifact(
                                        journal, connector, artifact, sheet_folders[sheet.worksheet_id],
                                        sheet.worksheet_id, contributors, plan_hash, verify_batch,
                                    )
                            verify_batch()
                            for folder in (run_folder, values_folder, worksheets_folder, *sheet_folders.values()):
                                if connector.verify_output_folder(folder.item_id) != folder:
                                    raise PipelineError("Published folder hierarchy changed.")
                        except Exception as exc:
                            # Distinguish failed processing/publication from cleanup failure.
                            main_failure = (failure_stage, exc)
                        failure_stage = "workspace_cleanup"
                    cleanup_verified = True
                    if main_failure is not None:
                        failure_stage, exc = main_failure
                        raise exc
                    failure_stage = "connector_close"
                failure_stage = "journal_completion"
                require_binding()
                records = journal.completion_records()
                manifest_summary = journal.multi_batch_summary()
                store.complete(journal)
                completed = True
                failure_stage = None
        except Exception as exc:
            completed = False
            error_type = type(exc).__name__
            if journal is not None:
                try:
                    records = journal.records()
                    manifest_summary = journal.multi_batch_summary()
                except CheckpointError:
                    records = ()
                    manifest_summary = None

        review = not completed and (
            allocation_started or (failure_stage == "run_store" and error_type == "CheckpointError")
        )
        return {
            "execution_mode": "cloud_multi_batch_publication",
            "run_id": run_id, "configuration_hash": configuration_hash, "batch_plan_hash": plan_hash,
            "passed": completed,
            "run_status": "completed" if completed else (
                "reconciliation_required" if review else "prepublication_failed"
            ),
            "discovered_files": discovered, "validated_files": len(accepted),
            "worksheet_count": len(plan.worksheets),
            "published_values_files": sum(r.intent.kind == "file" and r.status == "verified" for r in records),
            "published_derived_files": sum(r.intent.kind == "derived_file" and r.status == "verified" for r in records),
            "expected_derived_files": expected_artifacts,
            "workspace_cleanup_verified": cleanup_verified, "journal_completed": completed,
            "reconciliation_required": review, "failure_stage": failure_stage, "error_type": error_type,
            "multi_batch": manifest_summary,
            **({"approval_verified": approval_verified,
                "approval": approval.reference() if approval_verified else None}
               if approval is not None else {}),
        }
