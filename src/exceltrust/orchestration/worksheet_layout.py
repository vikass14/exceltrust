"""Explicit rectangular worksheet layouts; only real header merges are expanded."""
from __future__ import annotations

import re
from pathlib import Path
from xml.parsers import expat
from zipfile import ZipFile

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils.cell import range_boundaries
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.merging import DataMerger

MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main "
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships "
MAX_SHEET_XML = 256 * 1024**2
MAX_METADATA_XML = 2 * 1024**2


class TableLayout(BaseModel):
    """One explicit table; Excel coordinates are inclusive and one-based."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    header_rows: StrictInt = Field(default=1, ge=1, le=32)
    first_column: StrictInt = Field(default=1, ge=1, le=MAX_COLUMNS)
    last_column: StrictInt | None = Field(default=None, ge=1, le=MAX_COLUMNS)
    data_start_row: StrictInt | None = Field(default=None, ge=1, le=MAX_ROWS)
    data_end_row: StrictInt | None = Field(default=None, ge=1, le=MAX_ROWS)
    header_separator: StrictStr = Field(default=" | ", min_length=1, max_length=16)
    expand_merged_headers: StrictBool = True

    @model_validator(mode="after")
    def check_bounds(self):
        if self.last_column is not None and self.last_column < self.first_column:
            raise ValueError("Reversed column bounds.")
        if not self.header_separator.strip() or not self.header_separator.isprintable():
            raise ValueError("Header separator must be printable nonblank text.")
        if (self.data_start_row is not None and self.data_end_row is not None
                and self.data_end_row < self.data_start_row):
            raise ValueError("Reversed data bounds.")
        return self

    def rows(self, header_row: int) -> tuple[int, int]:
        if type(header_row) is not int or not 1 <= header_row <= MAX_ROWS:
            raise ValueError("Invalid header row.")
        header_end = header_row + self.header_rows - 1
        start = self.data_start_row if self.data_start_row is not None else header_end + 1
        if not header_end < start <= MAX_ROWS:
            raise ValueError("Data must start after the complete header.")
        if self.data_end_row is not None and self.data_end_row < start:
            raise ValueError("Data end precedes data start.")
        return header_end, start


def _fail(message):
    raise TransformationError(message)


def _parse_member(archive, name, limit, handler):
    """Stream only bounded XML, rejecting DTDs and entity declarations."""
    members = [entry for entry in archive.infolist() if entry.filename == name]
    if len(members) != 1 or members[0].file_size > limit:
        _fail("Missing, ambiguous or oversized worksheet XML.")
    parser = expat.ParserCreate(namespace_separator=" ")
    stack = []

    def prohibited(*args):
        _fail("DTD or entity declarations in worksheet XML are prohibited.")

    def start(tag, attrs):
        if len(stack) >= 128:
            _fail("Worksheet XML nesting limit exceeded.")
        handler(tuple(stack), tag, attrs)
        stack.append(tag)

    def end(tag):
        stack.pop()

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.StartDoctypeDeclHandler = prohibited
    parser.EntityDeclHandler = prohibited
    parser.ExternalEntityRefHandler = prohibited
    with archive.open(members[0]) as stream:
        total = 0
        while chunk := stream.read(64 * 1024):
            total += len(chunk)
            if total > limit:
                _fail("Worksheet XML expansion limit exceeded.")
            parser.Parse(chunk, False)
        parser.Parse(b"", True)


def _merged_ranges(path: Path, sheet_name: str):
    """Read actual OOXML merge declarations without expanding data cells."""
    identifiers = []
    targets = []
    ranges = []
    try:
        with ZipFile(path) as archive:
            def workbook_handler(parents, tag, attrs):
                if (parents == (MAIN + "workbook", MAIN + "sheets")
                        and tag == MAIN + "sheet" and attrs.get("name") == sheet_name):
                    identifiers.append(attrs.get(REL + " id"))

            _parse_member(archive, "xl/workbook.xml", MAX_METADATA_XML, workbook_handler)
            if len(identifiers) != 1 or not identifiers[0]:
                _fail("Worksheet XML identity is missing or ambiguous.")

            def relationship_handler(parents, tag, attrs):
                if (parents == (PACKAGE + "Relationships",)
                        and tag == PACKAGE + "Relationship" and attrs.get("Id") == identifiers[0]):
                    if (attrs.get("Type") != REL + "/worksheet"
                            or attrs.get("TargetMode", "Internal") != "Internal"):
                        _fail("Selected sheet is not an internal data worksheet.")
                    targets.append(attrs.get("Target", ""))

            _parse_member(archive, "xl/_rels/workbook.xml.rels", MAX_METADATA_XML, relationship_handler)
            if len(targets) != 1:
                _fail("Worksheet XML relationship is missing or ambiguous.")
            target = targets[0]
            name = target[1:] if target.startswith("/") else "xl/" + target
            if not re.fullmatch(r"xl/worksheets/[A-Za-z0-9_.-]+\.xml", name):
                _fail("Unsupported worksheet XML target.")

            def sheet_handler(parents, tag, attrs):
                if parents == (MAIN + "worksheet", MAIN + "mergeCells") and tag == MAIN + "mergeCell":
                    ref = attrs.get("ref", "")
                    if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}", ref):
                        _fail("Invalid merged-cell declaration.")
                    left, top, right, bottom = range_boundaries(ref)
                    if not (1 <= left <= right <= MAX_COLUMNS and 1 <= top <= bottom <= MAX_ROWS):
                        _fail("Merged-cell range exceeds Excel bounds.")
                    ranges.append((left, top, right, bottom))
                    if len(ranges) > 10_000:
                        _fail("Merged-cell declaration limit exceeded.")

            _parse_member(archive, name, MAX_SHEET_XML, sheet_handler)
    except TransformationError:
        raise
    except Exception:
        _fail("Unable to verify worksheet merge metadata.")
    return ranges


def _values(row, first, last):
    cells = row[first - 1:last]
    if any(cell.data_type in {"f", "e"} for cell in cells):
        _fail("Formula or Excel error in selected table.")
    return [cell.value for cell in cells]


def read_advanced_table(
    candidate: Path, sheet_name: str, header_row: int, layout: TableLayout, remaining_cells: int
) -> pd.DataFrame:
    """Extract a bounded table without editing the workbook or filling data."""
    try:
        if not isinstance(layout, TableLayout):
            _fail("Explicit table layout required.")
        layout = TableLayout.model_validate(layout.model_dump())
        header_end, start = layout.rows(header_row)
    except (TypeError, ValueError):
        _fail("Invalid explicit table bounds.")
    left, declared_right = layout.first_column, layout.last_column
    ranges = _merged_ranges(candidate, sheet_name)
    book = load_workbook(candidate, read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book[sheet_name]
        sheet.reset_dimensions()
        iterator = enumerate(sheet.iter_rows(min_row=header_row), header_row)
        raw = []
        for _ in range(layout.header_rows):
            item = next(iterator, None)
            if item is None:
                _fail("Complete header block is missing.")
            _, row = item
            if len(row) > MAX_COLUMNS:
                _fail("Worksheet exceeds Excel column bounds.")
            values = _values(row, left, declared_right)
            while values and values[-1] is None:
                values.pop()
            raw.append(values)
        right = declared_right if declared_right is not None else left + max(map(len, raw)) - 1
        header_ranges = []
        for a, b, c, d in ranges:
            if d < header_row or b > header_end or c < left:
                continue
            if declared_right is not None and a > declared_right:
                continue
            if (a < left or b < header_row or d > header_end
                    or (declared_right is not None and c > declared_right)):
                _fail("Merged range crosses the selected header boundary.")
            if not layout.expand_merged_headers:
                _fail("Merged headers are disabled by the table layout.")
            header_ranges.append((a, b, c, d))
            if declared_right is None:
                right = max(right, c)
        width = right - left + 1
        if not 1 <= width <= MAX_COLUMNS - 3 or width * layout.header_rows > remaining_cells:
            _fail("Header width or cell budget exceeded.")
        # Map only the finite selected header rectangle; reject intersecting spans.
        anchors = {}
        for a, b, c, d in header_ranges:
            for r in range(b, d + 1):
                for col in range(a, c + 1):
                    key = r, col
                    if key in anchors:
                        _fail("Overlapping merged header ranges.")
                    anchors[key] = (b, a)
        matrix = [values[:width] + [None] * max(0, width - len(values)) for values in raw]
        for (r, c), (ar, ac) in anchors.items():
            if (r, c) != (ar, ac) and matrix[r - header_row][c - left] is not None:
                _fail("Non-anchor content in a merged header.")
            if matrix[ar - header_row][ac - left] is None:
                _fail("Merged header lacks a text anchor.")
        headers = []
        for col in range(left, right + 1):
            parts, seen = [], set()
            for r in range(header_row, header_end + 1):
                ar, ac = anchors.get((r, col), (r, col))
                if (ar, ac) in seen:
                    continue
                seen.add((ar, ac))
                value = matrix[ar - header_row][ac - left]
                if value is None:
                    continue
                if not isinstance(value, str) or not value.strip():
                    _fail("Header components must be nonblank text.")
                parts.append(value)
            label = layout.header_separator.join(parts)
            if not label or len(label) > 32767:
                _fail("Empty or oversized flattened header.")
            headers.append(label)
        if len(set(headers)) != len(headers) or DataMerger.RESERVED_COLUMNS.intersection(headers):
            _fail("Flattened worksheet headers are ambiguous or reserved.")
        end = layout.data_end_row
        for a, b, c, d in ranges:
            if c >= left and a <= right and d > header_end and (end is None or b <= end):
                _fail("Merged cells intersect the selected non-header region.")
        records = []
        last_seen = header_end
        for physical, row in iterator:
            if physical > MAX_ROWS or len(row) > MAX_COLUMNS:
                _fail("Worksheet exceeds Excel bounds.")
            if end is not None and physical > end:
                break
            last_seen = physical
            values = _values(row, left, declared_right)
            if declared_right is None and any(v is not None for v in values[width:]):
                _fail("Data exists outside inferred header columns.")
            if physical < start:
                if any(v is not None for v in values[:width]):
                    _fail("Nonblank cells between header and data start.")
                continue
            if (len(records) + 1) * (width + 3) > remaining_cells:
                _fail("Merge cell budget exceeded.")
            records.append(values[:width] + [None] * max(0, width - len(values)))
        if end is not None and last_seen != end:
            _fail("Configured data end exceeds stored worksheet rows.")
        return pd.DataFrame(records, columns=headers, dtype=object)
    finally:
        book.close()
