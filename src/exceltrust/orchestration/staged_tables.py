"""Shared read and write integrity checks for local derived XLSX artifacts."""

from __future__ import annotations

from itertools import chain
from pathlib import Path

from openpyxl import Workbook, load_workbook

from exceltrust.exceptions import TransformationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import (
    BatchMergeArtifact,
    EXCEL_MAX_COLUMNS,
    EXCEL_MAX_ROWS,
)
from exceltrust.transformations.duplicates import typed_value


def verify_merged_artifact(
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

def read_merged_artifact(path: Path, merged: BatchMergeArtifact):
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

def write_verified_tables(path: Path, tables: dict) -> None:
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
            raise TransformationError("Staged workbook worksheet verification failed.")
        for name, (columns, records) in tables.items():
            sheet = verified[name]
            if (sheet.max_row, sheet.max_column) != (len(records) + 1, len(columns)):
                raise TransformationError("Staged workbook shape verification failed.")
            for expected_row, actual_row in zip(
                chain((columns,), records), sheet.iter_rows(), strict=True
            ):
                for expected, cell in zip(expected_row, actual_row, strict=True):
                    if cell.data_type in {"f", "e"} or typed_value(expected) != typed_value(cell.value):
                        raise TransformationError("Staged workbook value verification failed.")
    finally:
        verified.close()
