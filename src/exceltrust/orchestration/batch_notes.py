"""Opt-in extraction of values-only notes cells plus operational notes."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from openpyxl import load_workbook

from exceltrust.exceptions import TransformationError
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, EXCEL_MAX_COLUMNS, EXCEL_MAX_ROWS
from exceltrust.transformations.duplicates import typed_value
from exceltrust.transformations.batch_harmonisation import excel_scalar
from exceltrust.transformations.notes import NotesTracker, ProcessingNote

NOTE_CELL_COLUMNS = ("source_file", "source_sheet", "excel_row", "excel_column", "value")
NOTE_COVERAGE_COLUMNS = ("source_file", "source_sheet", "status", "nonempty_cells")


@dataclass(frozen=True)
class ExtractedNotes:
    cells: tuple[tuple, ...]
    coverage: tuple[tuple, ...]


def extract_notes(workspace, inputs, sheets: Sequence[str], *, required: bool, max_cells: int):
    if (
        not isinstance(sheets, Sequence) or isinstance(sheets, (str, bytes))
        or type(required) is not bool or type(max_cells) is not int or max_cells <= 0
    ):
        raise TransformationError("Notes selection or cell budget is invalid.")
    names = tuple(sheets)
    if (
        any(not isinstance(name, str) or not name.strip() or len(name) > 31 for name in names)
        or len(set(names)) != len(names)
    ):
        raise TransformationError("Notes worksheets must be unique explicit names.")
    if required and not names:
        raise TransformationError("Required notes extraction needs explicit worksheet names.")
    if not names:
        return ExtractedNotes((), ())
    if (len(inputs) * len(names) + 1) * len(NOTE_COVERAGE_COLUMNS) > max_cells:
        raise TransformationError('Notes sheet coverage budget exceeded.')
    cells = []
    coverage = []
    scanned = 0
    for item in inputs:
        path = BatchMergeProcessor._verify_input(workspace, item)
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        try:
            for name in names:
                if name not in book.sheetnames:
                    if required:
                        raise TransformationError("A required notes worksheet is missing.")
                    coverage.append((item.source_file, name, "missing", 0))
                    continue
                sheet = book[name]
                if not hasattr(sheet, "iter_rows"):
                    raise TransformationError("Selected notes sheet is not a worksheet.")
                sheet.reset_dimensions()
                count = 0
                for row_index, row in enumerate(sheet.iter_rows(), 1):
                    scanned += max(1, len(row))
                    if scanned > max_cells or row_index > EXCEL_MAX_ROWS or len(row) > EXCEL_MAX_COLUMNS:
                        raise TransformationError("Notes scan budget or Excel limits exceeded.")
                    for column_index, cell in enumerate(row, 1):
                        if cell.data_type in {"f", "e"}:
                            raise TransformationError("Formula or error in selected values-only notes.")
                        if cell.value is None:
                            continue
                        typed_value(cell.value)
                        count += 1
                        if (len(cells) + 2) * len(NOTE_CELL_COLUMNS) > max_cells or len(cells) + 2 > EXCEL_MAX_ROWS:
                            raise TransformationError("Notes report cell budget exceeded.")
                        cells.append((item.source_file, name, row_index, column_index, cell.value))
                coverage.append((item.source_file, name, "extracted" if count else "empty", count))
        finally:
            book.close()
        BatchMergeProcessor._verify_input(workspace, item)
    return ExtractedNotes(tuple(cells), tuple(coverage))


def build_operational_notes(merged, mapping_summary, summaries, extracted):
    """Generate structured, count-only operational notes; never log note cell text."""
    tracker = NotesTracker()
    tracker.add(
        "batch", "merge", "Validated workbooks merged without deleting records.",
        "Retained source provenance.", affected_rows=merged.rows,
    )
    for status in ("missing_added", "union_missing_added", "unmapped_retained"):
        count = mapping_summary.get(status, 0)
        if count:
            tracker.add(
                "batch", "harmonisation", f"{count} column mappings have status {status}.",
                "Inspect MappingReport.xlsx.", severity="warning",
            )
    for role, metric in (
        ("duplicates", "exact_duplicate_rows"), ("duplicates", "key_conflict_rows"),
        ("duplicates", "missing_key_rows"), ("long", "missing_identifier_source_rows"),
        ("schema", "mixed_business_columns"),
    ):
        count = summaries.get(role, {}).get(metric)
        if type(count) is int and count > 0:
            # Some metrics count columns, not affected rows.
            tracker.add(
                "batch", role, f"{metric}: {count}.", "Review diagnostic report; no values removed.",
                severity="warning", affected_rows=count if role != "schema" else 0,
            )
    for filename, sheet, status, count in extracted.coverage:
        if status in {"missing", "empty"}:
            tracker.add(
                filename, "notes", f"Selected notes worksheet is {status}.",
                "Recorded extraction coverage.", severity="warning" if status == "missing" else "info",
                source_sheet=sheet,
            )
    frame = tracker.to_dataframe()
    rows = tuple(
        tuple(excel_scalar(value) for value in row)
        for row in frame.itertuples(index=False, name=None)
    )
    return tuple(ProcessingNote.__dataclass_fields__), rows, tracker.summary()
