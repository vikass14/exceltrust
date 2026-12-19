"""Reconcile report inputs and immutable in-process batch evidence."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Sequence

from openpyxl import load_workbook

from exceltrust.exceptions import TransformationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import (
    BatchMergeArtifact, BatchMergeProcessor, BatchSourceEvidence, MergeInput,
)
from exceltrust.orchestration.duplicate_report import DuplicateReportArtifact
from exceltrust.orchestration.long_report import LongFormatArtifact
from exceltrust.orchestration.schema_report import SchemaReportArtifact
from exceltrust.orchestration.staged_tables import read_merged_artifact, verify_merged_artifact
from exceltrust.transformations.batch_harmonisation import ColumnMapping, excel_scalar
from exceltrust.transformations.duplicates import typed_value
from exceltrust.transformations.merging import DataMerger

MAPPING_STATUSES = frozenset({
    "mapped", "unchanged", "unmapped_retained", "missing_added", "union_missing_added",
})


def _fail(message: str):
    raise TransformationError(message)


def verify_batch_inputs(
    workspace: TemporaryWorkspace,
    merged: BatchMergeArtifact,
    inputs: Sequence[MergeInput],
    *,
    max_cells: int,
) -> tuple[tuple[str, ...], list[tuple]]:
    """Check complete input list, stored evidence, row counts and mapping coverage."""
    source = verify_merged_artifact(workspace, merged)
    if (merged.rows + 1) * merged.columns > max_cells:
        _fail("Report input cell budget exceeded.")
    columns, records = read_merged_artifact(source, merged)
    verify_merged_artifact(workspace, merged)
    if (
        any(not isinstance(name, str) or not name.strip() for name in columns)
        or len(set(columns)) != len(columns)
        or not DataMerger.RESERVED_COLUMNS.issubset(columns)
    ):
        _fail("Invalid merged schema for batch reports.")
    evidence = merged.source_evidence
    items = tuple(inputs)
    if (
        not evidence or len(evidence) != len(items)
        or any(not isinstance(entry, BatchSourceEvidence) for entry in evidence)
    ):
        _fail("Complete merge input evidence is required.")
    if any(
        not isinstance(entry.source_file, str) or not entry.source_file.strip()
        or not isinstance(entry.source_sheet, str) or not entry.source_sheet.strip()
        or type(entry.input_rows) is not int or entry.input_rows < 0
        for entry in evidence
    ):
        _fail("Invalid source evidence.")
    keys = [(entry.source_file, entry.source_sheet) for entry in evidence]
    if len(set(keys)) != len(keys) or len({name.casefold() for name, _ in keys}) != len(keys):
        _fail("Duplicate source evidence.")
    if sum(entry.input_rows for entry in evidence) != merged.rows:
        _fail("Merge input row evidence mismatch.")

    paths = set()
    for item, entry in zip(items, evidence, strict=True):
        candidate = BatchMergeProcessor._verify_input(workspace, item)
        outcome = item.outcome
        actual = (
            item.source_file, candidate.name,
            outcome.source_checksum, outcome.destination_checksum,
            outcome.source_size_bytes, outcome.destination_size_bytes,
            tuple((c.check_name, c.status.value, c.severity.value) for c in outcome.validation_results),
        )
        recorded = (
            entry.source_file, entry.candidate_name,
            entry.source_checksum, entry.candidate_checksum,
            entry.source_size_bytes, entry.candidate_size_bytes, entry.checks,
        )
        if (
            actual != recorded or candidate in paths
            or type(entry.input_rows) is not int or entry.input_rows < 0
            or type(entry.header_row) is not int or entry.header_row < 1
            or not entry.input_headers
            or any(not isinstance(name, str) or not name.strip() for name in entry.input_headers)
            or len(set(entry.input_headers)) != len(entry.input_headers)
        ):
            _fail("Merge source evidence no longer matches supplied inputs.")
        paths.add(candidate)

    indices = [columns.index(name) for name in ("_source_file", "_source_sheet", "_source_row")]
    observed = Counter()
    expected_counts = {(e.source_file, e.source_sheet): e.input_rows for e in evidence}
    previous = {}
    grouped_records = {key: [] for key in expected_counts}
    for record in records:
        filename, sheet, row = (record[i] for i in indices)
        key = (filename, sheet)
        if (
            not isinstance(filename, str) or not isinstance(sheet, str)
            or key not in expected_counts
            or type(row) is not int
            or row != previous.get(key, 0) + 1
        ):
            _fail("Merged record provenance does not reconcile with input evidence.")
        previous[key] = row
        observed[key] += 1
        grouped_records[key].append(record)
    if any(observed[key] != count for key, count in expected_counts.items()):
        _fail("Merged source row counts do not reconcile.")
    verify_mapping_evidence(evidence, merged.column_mappings, columns)
    # Reopen the accepted values-only inputs and reconcile every mapped
    # scalar (including padding) against the checksum-bound merged rows.
    # Do not trust a mutable DataFrame or simply count mapping entries.
    by_source = {key: [] for key in keys}
    for mapping in merged.column_mappings:
        by_source[(mapping.source_file, mapping.source_sheet)].append(mapping)
    remaining = max_cells
    reader = BatchMergeProcessor(max_cells=max_cells)
    output_indices = {name: index for index, name in enumerate(columns)}
    for item, entry in zip(items, evidence, strict=True):
        path = reader._verify_input(workspace, item)
        if entry.table_layout is None:
            data = reader._read(path, entry.source_sheet, entry.header_row, remaining)
        else:
            data = reader._read(path, entry.source_sheet, entry.header_row, remaining, entry.table_layout)
        if tuple(data.columns) != entry.input_headers or len(data) != entry.input_rows:
            _fail("Input worksheet shape no longer matches merge evidence.")
        remaining -= len(data) * (len(data.columns) + 3)
        input_indices = {name: index for index, name in enumerate(data.columns)}
        key = (entry.source_file, entry.source_sheet)
        for original, output in zip(
            data.itertuples(index=False, name=None), grouped_records[key], strict=True
        ):
            for mapping in by_source[key]:
                expected = None if mapping.source_column is None else original[input_indices[mapping.source_column]]
                actual = output[output_indices[mapping.target_column]]
                if typed_value(excel_scalar(expected)) != typed_value(actual):
                    _fail("Recorded mapping does not reconcile with source and merged values.")
        reader._verify_input(workspace, item)
    verify_merged_artifact(workspace, merged)
    return columns, records


def verify_mapping_evidence(evidence, mappings, columns) -> None:
    business = set(columns) - DataMerger.RESERVED_COLUMNS
    expected = {(entry.source_file, entry.source_sheet): entry for entry in evidence}
    covered = {key: set() for key in expected}
    originals = {key: set() for key in expected}
    for mapping in mappings:
        if not isinstance(mapping, ColumnMapping):
            _fail("Invalid column mapping evidence.")
        key = (mapping.source_file, mapping.source_sheet)
        if (
            key not in expected
            or mapping.status not in MAPPING_STATUSES
            or mapping.target_column not in business
            or mapping.target_column in covered[key]
        ):
            _fail("Invalid, unknown or repeated mapping target.")
        covered[key].add(mapping.target_column)
        original = mapping.source_column
        if mapping.status in {"missing_added", "union_missing_added"}:
            if original is not None:
                _fail("Padded columns cannot claim a source header.")
        else:
            if (
                original not in expected[key].input_headers
                or original in originals[key]
                or (mapping.status == "mapped") != (original != mapping.target_column)
            ):
                _fail("Original header is missing, duplicated or inconsistent.")
            originals[key].add(original)
    for key, entry in expected.items():
        if covered[key] != business or originals[key] != set(entry.input_headers):
            _fail("Mapping evidence does not cover every source and merged business column.")


ARTIFACT_TYPES = {
    "duplicates": DuplicateReportArtifact,
    "long": LongFormatArtifact,
    "schema": SchemaReportArtifact,
}


def verify_derived_artifact(workspace, merged, role, artifact, *, max_cells: int):
    """Return checksum-verified artifact path and summary read from its XLSX file."""

    expected_type = ARTIFACT_TYPES.get(role)
    if expected_type is None or not isinstance(artifact, expected_type):
        _fail("Unexpected derived artifact type.")
    path = Path(artifact.path)
    target = workspace.file_path("staging", path.name)
    if (
        target.absolute() != path.absolute() or target == merged.path
        or target.suffix.lower() != ".xlsx" or not target.is_file()
        or artifact.merged_sha256 != merged.sha256
        or type(artifact.size_bytes) is not int or artifact.size_bytes <= 0
        or target.stat().st_size != artifact.size_bytes
        or sha256_file(target) != artifact.sha256
    ):
        _fail("Derived artifact binding or fingerprint mismatch.")
    book = load_workbook(target, read_only=True, data_only=False, keep_links=False)
    try:
        if "summary" not in book.sheetnames:
            _fail("Derived workbook summary is missing.")
        sheet = book["summary"]
        sheet.reset_dimensions()
        summary = {}
        for index, row in enumerate(sheet.iter_rows(), 1):
            if 2 * index > max_cells or len(row) > 2:
                _fail("Derived summary exceeds expected bounds.")
            if any(cell.data_type in {"f", "e"} for cell in row):
                _fail("Formula or error in derived summary.")
            values = tuple(cell.value for cell in row) + (None,) * (2 - len(row))
            if index == 1:
                if values != ("metric", "value"):
                    _fail("Derived summary headers are invalid.")
                continue
            name, value = values
            if not isinstance(name, str) or not name.strip() or name in summary:
                _fail("Derived summary metric is invalid or repeated.")
            if value is not None and not isinstance(value, (str, bool, int, float)):
                _fail("Unsupported derived summary metric value.")
            typed_value(value)
            summary[name] = value
        if not summary or set(summary) != set(artifact.summary):
            _fail("Derived summary evidence mismatch.")
        if any(typed_value(value) != typed_value(artifact.summary[name]) for name, value in summary.items()):
            _fail("Derived summary evidence mismatch.")
        count = summary.get("input_rows" if role == "long" else "total_rows")
        if type(count) is not int or count != merged.rows:
            _fail("Derived input count does not reconcile.")
        if role == "long":
            if (
                type(summary.get("output_rows")) is not int
                or summary["output_rows"] != artifact.rows
                or "long" not in book.sheetnames
                or book["long"].max_row != artifact.rows + 1
                or book["long"].max_column != artifact.columns
            ):
                _fail("Long-format artifact shape mismatch.")
    finally:
        book.close()
    if sha256_file(target) != artifact.sha256:
        _fail("Derived workbook changed during report inspection.")
    return target, summary
