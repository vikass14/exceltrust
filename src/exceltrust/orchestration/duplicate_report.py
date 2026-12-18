"""Verified duplicate diagnostics from a staged batch merge.

This stage creates one private XLSX artifact; it never changes the merged
workbook, resolves a disputed value, or performs a remote mutation.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Sequence

from openpyxl import Workbook, load_workbook

from exceltrust.exceptions import TransformationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.governance.security import validate_filename
from exceltrust.orchestration.batch_merge import (
    BatchMergeArtifact,
    EXCEL_MAX_COLUMNS,
    EXCEL_MAX_ROWS,
)
from exceltrust.transformations.duplicates import (
    DuplicateAnalyzer,
    GROUP_COLUMNS,
    MISSING_COLUMNS,
    typed_value,
)

DEFAULT_REPORT_CELL_BUDGET = 3_000_000


@dataclass(frozen=True)
class DuplicateReportArtifact:
    path: Path
    sha256: str
    size_bytes: int
    merged_sha256: str
    summary: dict[str, int | bool | None]


class DuplicateReportProcessor:
    def __init__(
        self,
        *,
        max_cells: int = DEFAULT_REPORT_CELL_BUDGET,
    ) -> None:
        if type(max_cells) is not int or max_cells <= 0:
            raise TransformationError("Duplicate report budget must be a positive integer.")
        self.max_cells = max_cells

    @staticmethod
    def _verify_merge(
        workspace: TemporaryWorkspace,
        merged: BatchMergeArtifact,
    ) -> Path:
        if not isinstance(merged, BatchMergeArtifact):
            raise TransformationError("Verified batch merge artifact is required.")
        path = Path(merged.path)
        expected = workspace.file_path("staging", path.name)
        if (
            path.absolute() != expected.absolute()
            or expected.suffix.lower() != ".xlsx"
            or not expected.is_file()
        ):
            raise TransformationError("Merged workbook must be in the active staging workspace.")
        if (
            not isinstance(merged.sha256, str)
            or len(merged.sha256) != 64
            or any(c not in "0123456789abcdef" for c in merged.sha256)
            or type(merged.size_bytes) is not int
            or merged.size_bytes <= 0
            or type(merged.rows) is not int
            or not 0 < merged.rows < EXCEL_MAX_ROWS
            or type(merged.columns) is not int
            or not 3 < merged.columns <= EXCEL_MAX_COLUMNS
        ):
            raise TransformationError("Invalid merged workbook evidence.")
        if expected.stat().st_size != merged.size_bytes or sha256_file(expected) != merged.sha256:
            raise TransformationError("Merged workbook fingerprint has changed.")
        return expected

    @staticmethod
    def _read(path: Path, merged: BatchMergeArtifact):
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            if book.sheetnames != ["merged"]:
                raise TransformationError("Unexpected worksheet in merged workbook.")
            sheet = book["merged"]
            sheet.reset_dimensions()
            rows = []
            for index, row in enumerate(sheet.iter_rows()):
                if index > merged.rows:
                    raise TransformationError("Merged workbook row evidence mismatch.")
                if len(row) > merged.columns:
                    raise TransformationError("Merged workbook column evidence mismatch.")
                if any(cell.data_type in {"f", "e"} for cell in row):
                    raise TransformationError("Formula or Excel error in merged workbook.")
                values = tuple(cell.value for cell in row)
                rows.append(values + (None,) * (merged.columns - len(values)))
            if len(rows) != merged.rows + 1:
                raise TransformationError("Merged workbook row evidence mismatch.")
            return rows[0], rows[1:]
        finally:
            book.close()

    @staticmethod
    def _write_and_verify(path: Path, tables: dict) -> None:
        book = Workbook()
        try:
            book.remove(book.active)
            for name, (columns, records) in tables.items():
                sheet = book.create_sheet(name)
                for row_index, row in enumerate(chain((columns,), records), 1):
                    for col_index, value in enumerate(row, 1):
                        cell = sheet.cell(row_index, col_index, value)
                        # Prevent formula/error interpretation of literal strings.
                        if isinstance(value, str):
                            cell.data_type = "s"
            book.save(path)
        finally:
            book.close()

        verified = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            if verified.sheetnames != list(tables):
                raise TransformationError("Duplicate report worksheet verification failed.")
            for name, (columns, records) in tables.items():
                sheet = verified[name]
                if (sheet.max_row, sheet.max_column) != (len(records) + 1, len(columns)):
                    raise TransformationError("Duplicate report shape verification failed.")
                for expected_row, actual_row in zip(
                    chain((columns,), records), sheet.iter_rows(), strict=True
                ):
                    for expected, cell in zip(expected_row, actual_row, strict=True):
                        if cell.data_type in {"f", "e"} or typed_value(expected) != typed_value(cell.value):
                            raise TransformationError("Duplicate report value verification failed.")
        finally:
            verified.close()

    @staticmethod
    def _group_rows(records, groups):
        return [
            (*records[index], group.group_id, len(group.members), group.classification)
            for group in groups
            for index in group.members
        ]

    def report(
        self,
        workspace: TemporaryWorkspace,
        merged: BatchMergeArtifact,
        *,
        key_columns: Sequence[str] | None = None,
        output_name: str = "duplicates.xlsx",
    ) -> DuplicateReportArtifact:
        """Report exact duplicates and optional business-key/subset duplicates."""
        if not isinstance(output_name, str) or Path(output_name).suffix.lower() != ".xlsx":
            raise TransformationError("Duplicate report output must be XLSX.")
        validate_filename(output_name)
        source = self._verify_merge(workspace, merged)
        destination = workspace.file_path("staging", output_name)
        if destination.exists():
            raise TransformationError("Duplicate report output already exists.")
        if merged.columns * (merged.rows + 1) > self.max_cells:
            raise TransformationError("Duplicate analysis input budget exceeded.")
        columns, records = self._read(source, merged)
        self._verify_merge(workspace, merged)

        analysis = DuplicateAnalyzer().analyse(columns, records, key_columns=key_columns)
        summary = analysis.summary
        key_names = analysis.key_columns or ()
        # Check resource and XLSX limits before constructing report rows.
        shapes = (
            (len(summary) + 1, 2),
            (len(key_names) + 1, 1),
            (sum(len(g.members) for g in analysis.exact_groups) + 1, len(columns) + len(GROUP_COLUMNS)),
            (sum(len(g.members) for g in analysis.key_groups) + 1, len(columns) + len(GROUP_COLUMNS)),
            (len(analysis.missing_keys) + 1, len(columns) + len(MISSING_COLUMNS)),
        )
        if (
            any(rows > EXCEL_MAX_ROWS or cols > EXCEL_MAX_COLUMNS for rows, cols in shapes)
            or sum(rows * cols for rows, cols in shapes) > self.max_cells
        ):
            raise TransformationError("Duplicate report output budget or Excel limits exceeded.")
        tables = {
            "summary": (("metric", "value"), list(summary.items())),
            "key_columns": (("column",), [(name,) for name in key_names]),
            "exact_duplicates": (
                (*columns, *GROUP_COLUMNS), self._group_rows(records, analysis.exact_groups)
            ),
            "key_duplicates": (
                (*columns, *GROUP_COLUMNS), self._group_rows(records, analysis.key_groups)
            ),
            "missing_keys": (
                (*columns, *MISSING_COLUMNS),
                [(*records[index], count) for index, count in analysis.missing_keys],
            ),
        }

        with tempfile.NamedTemporaryFile(
            suffix=".xlsx",
            prefix=".duplicates_",
            dir=workspace.directory("staging"),
            delete=False,
        ) as temporary:
            temp_path = Path(temporary.name)
        try:
            self._write_and_verify(temp_path, tables)
            checksum = sha256_file(temp_path)
            self._verify_merge(workspace, merged)
            destination = workspace.file_path("staging", output_name)
            receipt = AtomicPublisher().publish(temp_path, destination, checksum)
            return DuplicateReportArtifact(
                receipt.destination, receipt.sha256, receipt.size_bytes, merged.sha256, dict(summary)
            )
        finally:
            temp_path.unlink(missing_ok=True)
