"""Create a private, verified set of mapping, notes and processing reports."""
from __future__ import annotations

import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from exceltrust.exceptions import TransformationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.governance.security import validate_filename
from exceltrust.orchestration.batch_merge import (
    BatchMergeArtifact, MergeInput, EXCEL_MAX_ROWS, EXCEL_MAX_COLUMNS,
)
from exceltrust.orchestration.batch_notes import (
    NOTE_CELL_COLUMNS, NOTE_COVERAGE_COLUMNS, extract_notes, build_operational_notes,
)
from exceltrust.orchestration.batch_report_evidence import (
    MAPPING_STATUSES, verify_batch_inputs, verify_derived_artifact,
)
from exceltrust.orchestration.duplicate_report import DuplicateReportArtifact
from exceltrust.orchestration.long_report import LongFormatArtifact
from exceltrust.orchestration.schema_report import SchemaReportArtifact
from exceltrust.orchestration.staged_tables import write_verified_tables

DEFAULT_BATCH_REPORT_CELL_BUDGET = 3_000_000
MAPPING_COLUMNS = ("source_file", "source_sheet", "source_column", "target_column", "status")
INPUT_COLUMNS = (
    "source_file", "source_sheet", "candidate_name", "source_sha256", "candidate_sha256",
    "source_size_bytes", "candidate_size_bytes", "input_rows", "input_columns", "header_row",
    "validation_checks", "status",
)
CHECK_COLUMNS = ("source_file", "source_sheet", "check_name", "status", "severity")
ARTIFACT_COLUMNS = ("artifact", "filename", "status", "sha256", "size_bytes", "merged_sha256")
REPORT_NAMES = {
    "mapping": "MappingReport.xlsx",
    "notes": "NotesSummary.xlsx",
    "processing": "ProcessingSummary.xlsx",
}


@dataclass(frozen=True)
class BatchReportFile:
    path: Path
    sha256: str
    size_bytes: int
    merged_sha256: str


@dataclass(frozen=True)
class BatchReportsArtifact:
    mapping: BatchReportFile
    notes: BatchReportFile
    processing: BatchReportFile
    summary: dict[str, int | str]


def _check_tables(tables, max_cells):
    cells = 0
    for columns, records in tables.values():
        if len(columns) > EXCEL_MAX_COLUMNS or len(records) + 1 > EXCEL_MAX_ROWS:
            raise TransformationError("Batch report exceeds Excel dimensions.")
        cells += len(columns) * (len(records) + 1)
    if cells > max_cells:
        raise TransformationError("Batch reports exceed total cell budget.")
    return cells


class BatchReportsProcessor:
    """Generate three reports only after verifying the full accepted input batch."""

    def __init__(self, *, max_cells: int = DEFAULT_BATCH_REPORT_CELL_BUDGET):
        if type(max_cells) is not int or max_cells <= 0:
            raise TransformationError("Batch report budget must be a positive integer.")
        self.max_cells = max_cells

    _write_and_verify = staticmethod(write_verified_tables)

    def report(
        self,
        workspace: TemporaryWorkspace,
        merged: BatchMergeArtifact,
        inputs: Sequence[MergeInput],
        *,
        duplicates: DuplicateReportArtifact | None = None,
        long: LongFormatArtifact | None = None,
        schema: SchemaReportArtifact | None = None,
        notes_sheets: Sequence[str] = (),
        require_notes: bool = False,
        output_prefix: str = "",
    ) -> BatchReportsArtifact:
        inputs = tuple(inputs)
        if output_prefix:
            validate_filename(output_prefix)
        report_names = {
            role: f"{output_prefix}__{name}" if output_prefix else name
            for role, name in REPORT_NAMES.items()
        }
        destinations = {
            key: workspace.file_path("staging", name) for key, name in report_names.items()
        }
        if any(path.exists() for path in destinations.values()):
            raise TransformationError("A batch report destination already exists.")
        verify_batch_inputs(workspace, merged, inputs, max_cells=self.max_cells)
        optional = {"duplicates": duplicates, "long": long, "schema": schema}
        summaries = {}
        upstream = [("merged", merged.path.name, "verified_local", merged.sha256,
                     merged.size_bytes, merged.sha256)]
        used_paths = {merged.path}
        for role, artifact in optional.items():
            if artifact is None:
                upstream.append((role, None, "not_requested", None, None, merged.sha256))
                continue
            path, summary = verify_derived_artifact(
                workspace, merged, role, artifact, max_cells=self.max_cells
            )
            if path in used_paths or path in destinations.values():
                raise TransformationError("Derived artifacts must have separate destinations.")
            used_paths.add(path)
            summaries[role] = summary
            upstream.append((role, path.name, "verified_local", artifact.sha256,
                             artifact.size_bytes, merged.sha256))

        status_counts = Counter(entry.status for entry in merged.column_mappings)
        mapping_summary = {
            "source_worksheets": len(merged.source_evidence),
            "mapping_entries": len(merged.column_mappings),
            **{status: status_counts[status] for status in sorted(MAPPING_STATUSES)},
        }
        mapping_rows = [
            (entry.source_file, entry.source_sheet, entry.source_column, entry.target_column, entry.status)
            for entry in merged.column_mappings
        ]
        mapping_tables = {
            "mappings": (MAPPING_COLUMNS, mapping_rows),
            "summary": (("metric", "value"), list(mapping_summary.items())),
        }
        mapping_cells = _check_tables(mapping_tables, self.max_cells)

        extracted = extract_notes(
            workspace, inputs, notes_sheets, required=require_notes, max_cells=self.max_cells
        )
        note_headers, note_rows, tracker_summary = build_operational_notes(
            merged, mapping_summary, summaries, extracted
        )
        notes_summary = {
            **tracker_summary,
            "selected_worksheets": len(notes_sheets),
            "notes_sheet_checks": len(extracted.coverage),
            "missing_notes_sheets": sum(row[2] == "missing" for row in extracted.coverage),
            "empty_notes_sheets": sum(row[2] == "empty" for row in extracted.coverage),
            "extracted_note_cells": len(extracted.cells),
        }
        notes_tables = {
            "processing_notes": (note_headers, note_rows),
            "notes_cells": (NOTE_CELL_COLUMNS, extracted.cells),
            "notes_coverage": (NOTE_COVERAGE_COLUMNS, extracted.coverage),
            "summary": (("metric", "value"), list(notes_summary.items())),
        }
        notes_cells = _check_tables(notes_tables, self.max_cells - mapping_cells)

        input_rows = [
            (
                entry.source_file, entry.source_sheet, entry.candidate_name,
                entry.source_checksum, entry.candidate_checksum, entry.source_size_bytes,
                entry.candidate_size_bytes, entry.input_rows, len(entry.input_headers),
                entry.header_row, len(entry.checks), "accepted",
            )
            for entry in merged.source_evidence
        ]
        checks = [
            (entry.source_file, entry.source_sheet, name, status, severity)
            for entry in merged.source_evidence for name, status, severity in entry.checks
        ]
        summary = {
            "batch_status": "validated_local",
            "accepted_input_files": len(input_rows),
            "input_rows": sum(entry.input_rows for entry in merged.source_evidence),
            "merged_rows": merged.rows,
            "merged_columns": merged.columns,
            "rows_removed": 0,
            "validation_checks": len(checks),
            "validation_checks_passed": sum(row[3] == "passed" for row in checks),
            "mapping_entries": len(mapping_rows),
            "operational_notes": tracker_summary["total_notes"],
            "operational_warnings": tracker_summary["warnings"],
            "extracted_note_cells": len(extracted.cells),
            "remote_publication": "not_attempted",
        }
        metrics = [
            (role, name, value)
            for role, metrics_dict in (
                *summaries.items(), ("mapping", mapping_summary), ("notes", notes_summary)
            )
            for name, value in metrics_dict.items()
        ]

        # Generate and verify all three candidates before promoting any report.
        # The processing summary lists the first two report fingerprints but
        # cannot self-reference its own SHA-256.
        pending = {}
        temporary_paths = []
        promoted = []
        try:
            def stage(role, tables):
                with tempfile.NamedTemporaryFile(
                    suffix=".xlsx", prefix=".batch_report_",
                    dir=workspace.directory("staging"), delete=False,
                ) as stream:
                    path = Path(stream.name)
                temporary_paths.append(path)
                self._write_and_verify(path, tables)
                checksum = sha256_file(path)
                pending[role] = (path, checksum, path.stat().st_size)

            # Add placeholders to reconcile output dimensions before writing.
            placeholder = [
                (role, report_names[role], "verified_local", None, None, merged.sha256)
                for role in ("mapping", "notes")
            ]
            self_row = ("processing", report_names["processing"], "self_digest_excluded",
                        None, None, merged.sha256)
            processing_tables = {
                "summary": (("metric", "value"), list(summary.items())),
                "input_files": (INPUT_COLUMNS, input_rows),
                "validation_checks": (CHECK_COLUMNS, checks),
                "artifacts": (ARTIFACT_COLUMNS, [*upstream, *placeholder, self_row]),
                "metrics": (("artifact", "metric", "value"), metrics),
            }
            layout_rows = []
            for entry in merged.source_evidence:
                layout = entry.table_layout
                if layout is None:
                    continue
                header_end, data_start = layout.rows(entry.header_row)
                layout_rows.append((
                    entry.source_file, entry.source_sheet, entry.header_row, header_end,
                    data_start, data_start + entry.input_rows - 1 if entry.input_rows else None,
                    layout.first_column, layout.first_column + len(entry.input_headers) - 1,
                    layout.header_separator, layout.expand_merged_headers,
                ))
            if layout_rows:
                processing_tables["worksheet_layouts"] = (
                    ("source_file", "source_sheet", "header_first", "header_last",
                     "data_first", "data_last", "first_column", "last_column",
                     "header_separator", "expand_merged_headers"), layout_rows,
                )
            _check_tables(processing_tables, self.max_cells - mapping_cells - notes_cells)
            stage("mapping", mapping_tables)
            stage("notes", notes_tables)
            processing_tables["artifacts"] = (
                ARTIFACT_COLUMNS,
                [*upstream, *(
                    (role, report_names[role], "verified_local", pending[role][1],
                     pending[role][2], merged.sha256)
                    for role in ("mapping", "notes")
                ), self_row],
            )
            stage("processing", processing_tables)

            verify_batch_inputs(workspace, merged, inputs, max_cells=self.max_cells)
            for role, artifact in optional.items():
                if artifact is not None:
                    _, refreshed = verify_derived_artifact(
                        workspace, merged, role, artifact, max_cells=self.max_cells
                    )
                    if refreshed != summaries[role]:
                        raise TransformationError("Derived metrics changed before report publication.")
            for role, destination in destinations.items():
                if workspace.file_path("staging", destination.name).exists():
                    raise TransformationError("A batch report destination already exists.")
            results = {}
            for role, (path, checksum, size) in pending.items():
                destination = workspace.file_path("staging", report_names[role])
                receipt = AtomicPublisher().publish(path, destination, checksum)
                stat = receipt.destination.stat()
                promoted.append((receipt.destination, checksum, stat.st_dev, stat.st_ino))
                if receipt.size_bytes != size or receipt.sha256 != checksum:
                    raise TransformationError("Batch report publication evidence mismatch.")
                results[role] = BatchReportFile(
                    receipt.destination, receipt.sha256, receipt.size_bytes, merged.sha256
                )
            return BatchReportsArtifact(
                results["mapping"], results["notes"], results["processing"], summary
            )
        except BaseException as failure:
            # Best-effort rollback of only reports for which we own a successful
            # publication receipt. A crash is not a multi-file transaction.
            rollback_failed = False
            for destination, checksum, dev, ino in reversed(promoted):
                try:
                    current = workspace.file_path("staging", destination.name)
                    if current.is_file():
                        stat = current.stat()
                        if (stat.st_dev, stat.st_ino) == (dev, ino) and sha256_file(current) == checksum:
                            current.unlink()
                        else:
                            rollback_failed = True
                except Exception:
                    # Caller must discard the failed private workspace; no
                    # complete report-set receipt is returned.
                    rollback_failed = True
            if rollback_failed:
                raise TransformationError(
                    'Report rollback was incomplete; discard the failed private workspace.'
                ) from failure
            raise
        finally:
            for path in temporary_paths:
                path.unlink(missing_ok=True)
