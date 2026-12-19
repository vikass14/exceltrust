"""Merge explicitly selected, validated values-only workbooks in private staging.

No remote operations, implicit mappings, filtering, or business-key resolution.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Mapping, Sequence

import pandas as pd
from openpyxl import Workbook, load_workbook

from exceltrust.exceptions import TransformationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.governance.security import validate_filename
from exceltrust.models import ValidationStatus
from exceltrust.orchestration.workbook_evidence import (
    REQUIRED_VALIDATION_CHECKS,
    WorkbookProcessingOutcome,
)
from exceltrust.orchestration.worksheet_layout import TableLayout, read_advanced_table
from exceltrust.transformations.merging import DataMerger, MergeResult
from exceltrust.transformations.batch_harmonisation import (
    BatchHarmoniser,
    ColumnMapping,
    HarmonisationPlan,
    strict_column_mappings,
    verify_append_values,
)

EXCEL_MAX_ROWS = 1_048_576
EXCEL_MAX_COLUMNS = 16_384
DEFAULT_MAX_CELLS = 1_000_000


@dataclass(frozen=True)
class MergeInput:
    """Bind a unique original workbook label to an accepted processing outcome."""

    source_file: str
    outcome: WorkbookProcessingOutcome


@dataclass(frozen=True)
class BatchSourceEvidence:
    """Immutable input identity, selected schema and validation evidence."""

    source_file: str
    source_sheet: str
    candidate_name: str
    source_checksum: str
    candidate_checksum: str
    source_size_bytes: int
    candidate_size_bytes: int
    input_rows: int
    input_headers: tuple[str, ...]
    header_row: int
    checks: tuple[tuple[str, str, str], ...]

    table_layout: TableLayout | None = None

    @classmethod
    def capture(cls, item: MergeInput, sheet_name: str, header_row: int, data, table_layout=None):
        outcome = item.outcome
        return cls(
            item.source_file, sheet_name, outcome.destination.name,
            outcome.source_checksum, outcome.destination_checksum,
            outcome.source_size_bytes, outcome.destination_size_bytes,
            len(data), tuple(data.columns), header_row,
            tuple((check.check_name, check.status.value, check.severity.value)
                  for check in outcome.validation_results),
            table_layout,
        )


@dataclass(frozen=True)
class BatchMergeArtifact:
    """Local staged output and in-memory result for downstream stages."""

    path: Path
    sha256: str
    size_bytes: int
    rows: int
    columns: int
    result: MergeResult
    column_mappings: tuple[ColumnMapping, ...] = ()
    source_evidence: tuple[BatchSourceEvidence, ...] = ()


def _refuse(message: str) -> None:
    raise TransformationError(message)


def _valid_checksum(value: str) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


class BatchMergeProcessor:
    """Append selected validated sheets, with optional explicit harmonisation."""

    def __init__(self, *, max_cells: int = DEFAULT_MAX_CELLS) -> None:
        if type(max_cells) is not int or max_cells <= 0:
            _refuse("Merge cell budget must be a positive integer.")
        self.max_cells = max_cells

    @staticmethod
    def _verify_input(
        workspace: TemporaryWorkspace,
        item: MergeInput,
    ) -> Path:
        if not isinstance(item, MergeInput):
            _refuse("Invalid merge input.")
        if (
            not isinstance(item.source_file, str)
            or len(item.source_file) > 255
        ):
            _refuse("Invalid merge source label.")
        validate_filename(item.source_file)

        outcome = item.outcome
        if not isinstance(outcome, WorkbookProcessingOutcome):
            _refuse("Workbook processing evidence is required.")
        if outcome.can_publish is not True:
            _refuse("Rejected or unresolved workbook cannot be merged.")
        checks = outcome.validation_results
        if (
            not checks
            or any(check.status != ValidationStatus.PASSED for check in checks)
            or not set(REQUIRED_VALIDATION_CHECKS).issubset(
                check.check_name for check in checks
            )
        ):
            _refuse("Complete passing validation evidence is required.")
        if (
            not _valid_checksum(outcome.source_checksum)
            or not _valid_checksum(outcome.destination_checksum)
            or type(outcome.destination_size_bytes) is not int
            or outcome.destination_size_bytes <= 0
        ):
            _refuse("Invalid workbook fingerprint evidence.")

        candidate = Path(outcome.destination)
        expected = workspace.file_path("processed", candidate.name)
        if candidate.absolute() != expected.absolute():
            _refuse("Merge input must be in the active processed workspace.")
        if candidate.suffix.lower() != ".xlsx" or not expected.is_file():
            _refuse("Validated XLSX candidate is unavailable.")
        if (
            expected.stat().st_size != outcome.destination_size_bytes
            or sha256_file(expected) != outcome.destination_checksum
        ):
            _refuse("Validated workbook fingerprint has changed.")
        return expected

    @staticmethod
    def _values(row: tuple) -> list:
        values = []
        for cell in row:
            if cell.data_type in {"f", "e"}:
                _refuse("Formula or Excel error in values-only merge input.")
            values.append(cell.value)
        return values

    def _read(
        self,
        candidate: Path,
        sheet_name: str,
        header_row: int,
        remaining_cells: int,
        table_layout: TableLayout | None = None,
    ) -> pd.DataFrame:
        if table_layout is not None:
            return read_advanced_table(candidate, sheet_name, header_row, table_layout, remaining_cells)
        workbook = load_workbook(candidate, read_only=True, data_only=False, keep_links=False)
        try:
            if sheet_name not in workbook.sheetnames:
                _refuse("Required worksheet is missing.")
            sheet = workbook[sheet_name]
            if not hasattr(sheet, "iter_rows"):
                _refuse("Selected sheet is not a data worksheet.")
            # Do not trust the XLSX dimension hint to include every actual cell.
            sheet.reset_dimensions()
            iterator = sheet.iter_rows()
            headers = None
            records = []
            for physical_row, row in enumerate(iterator, 1):
                if physical_row > EXCEL_MAX_ROWS:
                    _refuse("Worksheet exceeds the Excel row limit.")
                if physical_row < header_row:
                    continue
                values = self._values(row)
                if physical_row == header_row:
                    while values and values[-1] is None:
                        values.pop()
                    if (
                        not values
                        or any(not isinstance(v, str) or not v.strip() for v in values)
                        or len(set(values)) != len(values)
                        or DataMerger.RESERVED_COLUMNS.intersection(values)
                    ):
                        _refuse("Worksheet headers must be unique, nonblank text.")
                    if len(values) + 3 > EXCEL_MAX_COLUMNS:
                        _refuse("Merged columns exceed the Excel column limit.")
                    headers = values
                    continue
                if any(value is not None for value in values[len(headers):]):
                    _refuse("Data exists outside the declared header columns.")
                width = len(headers)
                # Object dtype preserves identifiers, strings and mixed value types.
                if (len(records) + 1) * (width + 3) > remaining_cells:
                    _refuse("Merge cell budget exceeded.")
                records.append(values[:width] + [None] * max(0, width - len(values)))
            if headers is None:
                _refuse("Required header row is missing.")
            return pd.DataFrame(records, columns=headers, dtype=object)
        finally:
            workbook.close()

    @staticmethod
    def _excel_value(value):
        if pd.isna(value):
            return None
        return value

    @classmethod
    def _write_and_verify(cls, path: Path, data: pd.DataFrame) -> None:
        workbook = Workbook()
        try:
            sheet = workbook.active
            sheet.title = "merged"
            for row_index, row in enumerate(
                chain((tuple(data.columns),), data.itertuples(index=False, name=None)), 1
            ):
                for column_index, value in enumerate(row, 1):
                    value = cls._excel_value(value)
                    cell = sheet.cell(row_index, column_index, value)
                    if isinstance(value, str):
                        # Text beginning with "=" or Excel error literals must
                        # remain literal text rather than become executable cells.
                        cell.data_type = "s"
            workbook.save(path)
        finally:
            workbook.close()

        check = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            sheet = check["merged"]
            if (sheet.max_row, sheet.max_column) != (len(data) + 1, len(data.columns)):
                _refuse("Staged merge shape verification failed.")
            iterator = sheet.iter_rows()
            for expected_row in chain((tuple(data.columns),), data.itertuples(index=False, name=None)):
                actual_row = next(iterator)
                for expected, cell in zip(expected_row, actual_row):
                    expected = cls._excel_value(expected)
                    if cell.data_type in {"f", "e"}:
                        _refuse("Staged merge contains executable or error cells.")
                    actual = cell.value
                    # Excel stores numbers as numbers, but must not turn
                    # booleans into numbers or text identifiers into numbers.
                    if isinstance(expected, bool) != isinstance(actual, bool):
                        _refuse("Staged merge value type changed.")
                    if expected != actual:
                        _refuse("Staged merge value verification failed.")
        finally:
            check.close()

    def merge(
        self,
        workspace: TemporaryWorkspace,
        inputs: Sequence[MergeInput],
        *,
        sheet_name: str,
        header_row: int = 1,
        output_name: str = "merged.xlsx",
        harmonisation: HarmonisationPlan | None = None,
        source_layouts: Mapping[str, tuple[str, int]] | None = None,
        table_layout: TableLayout | None = None,
        source_table_layouts: Mapping[str, TableLayout | None] | None = None,
    ) -> BatchMergeArtifact:
        """Stage a merged workbook only after every input and output is verified."""
        if not isinstance(sheet_name, str) or not sheet_name.strip():
            _refuse("A worksheet must be explicitly selected.")
        if type(header_row) is not int or not 1 <= header_row <= EXCEL_MAX_ROWS:
            _refuse("Invalid header row.")
        if not isinstance(output_name, str) or Path(output_name).suffix.lower() != ".xlsx":
            _refuse("Merge output must be an XLSX file.")
        validate_filename(output_name)
        items = tuple(inputs)
        if not items:
            _refuse("No validated merge inputs supplied.")
        layouts = dict(source_layouts or {})
        table_layouts = dict(source_table_layouts or {})
        if not (set(layouts) | set(table_layouts)).issubset(item.source_file for item in items):
            _refuse("Layout override refers to an unknown input.")
        for selected_sheet, selected_header in layouts.values():
            if not isinstance(selected_sheet, str) or not selected_sheet.strip():
                _refuse("Invalid worksheet override.")
            if type(selected_header) is not int or not 1 <= selected_header <= EXCEL_MAX_ROWS:
                _refuse("Invalid header row override.")
        destination = workspace.file_path("staging", output_name)
        if destination.exists():
            _refuse("Merge output already exists.")

        datasets = {}
        evidence = []
        paths = set()
        labels = set()
        remaining = self.max_cells
        total_rows = 0
        for item in items:
            candidate = self._verify_input(workspace, item)
            label = item.source_file.casefold()
            if candidate in paths or label in labels:
                _refuse("Merge input path or source label is duplicated.")
            paths.add(candidate)
            labels.add(label)
            selected_sheet, selected_header = layouts.get(
                item.source_file, (sheet_name, header_row)
            )
            selected_layout = table_layouts.get(item.source_file, table_layout)
            if selected_layout is not None:
                if not isinstance(selected_layout, TableLayout):
                    _refuse("Invalid explicit table layout.")
                selected_layout = TableLayout.model_validate(selected_layout.model_dump())
                data = self._read(candidate, selected_sheet, selected_header, remaining, selected_layout)
            else:
                data = self._read(candidate, selected_sheet, selected_header, remaining)
            self._verify_input(workspace, item)
            total_rows += len(data)
            if total_rows + 1 > EXCEL_MAX_ROWS:
                _refuse("Merged rows exceed the Excel row limit.")
            remaining -= len(data) * (len(data.columns) + 3)
            datasets[(item.source_file, selected_sheet)] = data
            evidence.append(BatchSourceEvidence.capture(
                item, selected_sheet, selected_header, data, selected_layout
            ))

        if harmonisation is None:
            column_mappings = strict_column_mappings(datasets)
        else:
            aligned = BatchHarmoniser().harmonise(
                datasets, harmonisation, max_cells=self.max_cells
            )
            datasets = aligned.datasets
            column_mappings = aligned.column_mappings

        result = DataMerger().append(datasets, require_same_schema=True)
        verify_append_values(datasets, result.data)
        if len(result.data) != total_rows:
            _refuse("Merge row reconciliation failed.")
        if not total_rows:
            _refuse("Selected worksheets contain no records.")
        if len(result.data.columns) * (total_rows + 1) > self.max_cells:
            _refuse("Merge cell budget exceeded including output headers.")

        staging = workspace.directory("staging")
        # Temporary file is private and removed on success or failure.
        with tempfile.NamedTemporaryFile(
            suffix=".xlsx", prefix=".merge_", dir=staging, delete=False
        ) as temporary:
            temp_path = Path(temporary.name)
        try:
            self._write_and_verify(temp_path, result.data)
            checksum = sha256_file(temp_path)
            for item in items:
                self._verify_input(workspace, item)
            # Recheck the active workspace before local atomic publication.
            destination = workspace.file_path("staging", output_name)
            receipt = AtomicPublisher().publish(temp_path, destination, checksum)
            return BatchMergeArtifact(
                path=receipt.destination,
                sha256=receipt.sha256,
                size_bytes=receipt.size_bytes,
                rows=len(result.data),
                columns=len(result.data.columns),
                result=result,
                column_mappings=column_mappings,
                source_evidence=tuple(evidence),
            )
        finally:
            temp_path.unlink(missing_ok=True)
