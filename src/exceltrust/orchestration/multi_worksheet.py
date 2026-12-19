"""Offline multi-worksheet staging; no remote mutation or publication."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from exceltrust.exceptions import PipelineError
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, BatchSourceEvidence, MergeInput
from exceltrust.orchestration.batch_reports import BatchReportsProcessor
from exceltrust.orchestration.cloud_publisher import _check_file
from exceltrust.orchestration.duplicate_report import DuplicateReportProcessor
from exceltrust.orchestration.long_report import LongFormatProcessor
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan
from exceltrust.orchestration.schema_report import SchemaReportProcessor
from exceltrust.orchestration.storage_capacity import StorageCapacityManager
from exceltrust.transformations.merging import DataMerger
from exceltrust.validation.gate import ValidationGate
from exceltrust.validation.rules import RuleEngine


@dataclass(frozen=True)
class WorksheetArtifact:
    role: str
    path: Path
    sha256: str
    size_bytes: int

    def verify(self, workspace: TemporaryWorkspace) -> None:
        if self.path.absolute() != workspace.file_path("staging", self.path.name).absolute():
            raise PipelineError("Artifact is outside staging.")
        _check_file(self.path, self.sha256, self.size_bytes)


@dataclass(frozen=True)
class WorksheetResult:
    worksheet_id: str
    rows: int
    columns: int
    sources: tuple[BatchSourceEvidence, ...]
    rule_checks: tuple[tuple[str, str, str], ...]
    rule_gate: str
    artifacts: tuple[WorksheetArtifact, ...]


@dataclass(frozen=True)
class MultiWorksheetResult:
    plan_hash: str
    worksheets: tuple[WorksheetResult, ...]


def verify_inputs(workspace: TemporaryWorkspace, inputs: Sequence[MergeInput]) -> None:
    identities = set()
    for item in inputs:
        candidate = BatchMergeProcessor._verify_input(workspace, item)
        outcome = item.outcome
        source = Path(outcome.source)
        if source.absolute() != workspace.file_path("downloads", source.name).absolute():
            raise PipelineError("Snapshot is outside the downloads workspace.")
        for path, checksum, size in (
            (source, outcome.source_checksum, outcome.source_size_bytes),
            (candidate, outcome.destination_checksum, outcome.destination_size_bytes),
        ):
            identity = _check_file(path, checksum, size)
            if identity in identities:
                raise PipelineError("Workbook storage identity is duplicated.")
            identities.add(identity)


class MultiWorksheetStager:
    def __init__(self, capacity: StorageCapacityManager | None = None):
        self.capacity = capacity or StorageCapacityManager()

    def stage(self, workspace: TemporaryWorkspace, inputs: Sequence[MergeInput],
              plan: MultiWorksheetPlan) -> MultiWorksheetResult:
        plan = MultiWorksheetPlan.model_validate(plan.model_dump(mode="python"))
        inputs = tuple(inputs)
        selected = plan.select(tuple(item.source_file for item in inputs))
        verify_inputs(workspace, inputs)
        if sum(item.outcome.source_size_bytes for item in inputs) > plan.max_total_source_bytes:
            raise PipelineError("Combined source budget exceeded.")
        remaining_bytes = plan.max_total_output_bytes - sum(
            item.outcome.destination_size_bytes for item in inputs
        )
        if remaining_bytes <= 0:
            raise PipelineError("Output budget exhausted by values-only workbooks.")
        results = []
        merged_cells = 0
        directory = workspace.directory("staging")
        budget = plan.max_cells_per_stage
        for sheet in plan.worksheets:
            subset = tuple(item for item in inputs if item.source_file in selected[sheet.worksheet_id])
            artifacts = []

            def capacity_check():
                if self.capacity.available_bytes(directory) < (
                    remaining_bytes + self.capacity.policy.reserve_bytes
                ):
                    raise PipelineError("Insufficient staging disk headroom.")

            def record(role, artifact):
                nonlocal remaining_bytes
                entry = WorksheetArtifact(role, artifact.path, artifact.sha256, artifact.size_bytes)
                entry.verify(workspace)
                remaining_bytes -= entry.size_bytes
                if remaining_bytes < 0:
                    raise PipelineError("Combined output budget exceeded.")
                artifacts.append(entry)

            def name(role):
                return f"{sheet.worksheet_id}__{role}.xlsx"

            capacity_check()
            remaining_cells = plan.max_total_merged_cells - merged_cells
            if remaining_cells <= 0:
                raise PipelineError("Combined merged cell budget exhausted.")
            merged = BatchMergeProcessor(max_cells=min(budget, remaining_cells)).merge(
                workspace, subset, sheet_name=sheet.sheet_name, header_row=sheet.header_row,
                output_name=name("merged"),
                harmonisation=sheet.harmonisation.to_plan() if sheet.harmonisation else None,
                source_layouts={key: (value.sheet_name, value.header_row)
                                for key, value in sheet.source_layouts.items()},
                table_layout=sheet.table_layout,
                source_table_layouts={key: value.table_layout
                                      for key, value in sheet.source_layouts.items()},
            )
            record("merged", merged)
            merged_cells += (merged.rows + 1) * merged.columns

            checks = ()
            gate_status = "not_configured"
            if sheet.validation_rules:
                business = merged.result.data.drop(columns=list(DataMerger.RESERVED_COLUMNS))
                evaluated = RuleEngine().evaluate(business, sheet.validation_rules)
                decision = ValidationGate().evaluate(
                    evaluated, [rule.name for rule in sheet.validation_rules.rules],
                    allow_warnings=sheet.allow_rule_warnings,
                )
                if not decision.can_publish:
                    raise PipelineError("Worksheet business validation refused publication.")
                checks = tuple((c.check_name, c.status.value, c.severity.value) for c in evaluated)
                gate_status = decision.status.value

            capacity_check()
            duplicates = DuplicateReportProcessor(max_cells=budget).report(
                workspace, merged, key_columns=sheet.duplicate_key_columns or None,
                output_name=name("duplicates"),
            )
            record("duplicates", duplicates)
            long = None
            if sheet.long_id_columns:
                capacity_check()
                long = LongFormatProcessor(max_cells=budget).reshape(
                    workspace, merged, id_columns=sheet.long_id_columns,
                    value_columns=sheet.long_value_columns, output_name=name("long"),
                )
                record("long", long)
            capacity_check()
            schema = SchemaReportProcessor(max_cells=budget).report(
                workspace, merged, output_name=name("schema"),
            )
            record("schema", schema)
            capacity_check()
            reports = BatchReportsProcessor(max_cells=budget).report(
                workspace, merged, subset, duplicates=duplicates, long=long,
                schema=schema, notes_sheets=sheet.notes_sheets, require_notes=sheet.require_notes,
                output_prefix=sheet.worksheet_id,
            )
            for role in ("mapping", "notes", "processing"):
                record(role, getattr(reports, role))
            results.append(WorksheetResult(
                sheet.worksheet_id, merged.rows, merged.columns, merged.source_evidence,
                checks, gate_status, tuple(artifacts),
            ))
            del merged, duplicates, long, schema, reports
            if sheet.validation_rules:
                del business, evaluated

        verify_inputs(workspace, inputs)
        for result in results:
            for artifact in result.artifacts:
                artifact.verify(workspace)
        return MultiWorksheetResult(plan.fingerprint(), tuple(results))
