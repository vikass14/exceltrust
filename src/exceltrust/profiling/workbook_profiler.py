"""Workbook structure and risk profiling."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.cell.cell import ERROR_CODES

from exceltrust.exceptions import WorkbookProfilingError
from exceltrust.profiling.package_parts import (
    blank_text_formula_results,
    comment_drawings,
)


@dataclass(frozen=True)
class SheetProfile:

    name: str
    state: str
    rows: int
    columns: int
    populated_cells: int
    formula_cells: int
    missing_formula_caches: int
    merged_ranges: int
    hidden_rows: int
    hidden_columns: int
    protected: bool
    charts: int
    images: int
    tables: int
    blank_formula_results: int = 0
    comments: int = 0


@dataclass(frozen=True)
class WorkbookProfile:

    filename: str
    extension: str
    size_bytes: int
    sheets: tuple[SheetProfile, ...]
    has_macros: bool
    has_external_links: bool
    has_pivot_tables: bool
    has_advanced_objects: bool
    workbook_protected: bool

    @property
    def sheet_count(self) -> int:

        return len(self.sheets)

    @property
    def total_formulas(self) -> int:

        return sum(
            sheet.formula_cells
            for sheet in self.sheets
        )

    @property
    def total_populated_cells(self) -> int:

        return sum(
            sheet.populated_cells
            for sheet in self.sheets
        )

    @property
    def missing_formula_caches(self) -> int:
        """Formulas with no usable cached result (absent or an error)."""

        return sum(
            sheet.missing_formula_caches
            for sheet in self.sheets
        )

    @property
    def blank_formula_results(self) -> int:
        """Formulas whose cached result is an empty string."""

        return sum(
            sheet.blank_formula_results
            for sheet in self.sheets
        )

    @property
    def protected_sheets(self) -> int:

        return sum(
            sheet.protected
            for sheet in self.sheets
        )

    def to_dict(self) -> dict:

        result = asdict(self)

        result.update(
            {
                "sheet_count": self.sheet_count,
                "total_formulas": self.total_formulas,
                "total_populated_cells": (
                    self.total_populated_cells
                ),
                "missing_formula_caches": (
                    self.missing_formula_caches
                ),
                "blank_formula_results": (
                    self.blank_formula_results
                ),
                "protected_sheets": (
                    self.protected_sheets
                ),
            }
        )

        return result


class WorkbookProfiler:
    """Inspect an Excel workbook without saving changes."""

    def __init__(
        self,
        max_scan_cells: int = 2_000_000,
        max_uncompressed_bytes: int = 512 * 1024**2,
    ):

        self.max_scan_cells = max_scan_cells
        self.max_uncompressed_bytes = (
            max_uncompressed_bytes
        )

    def profile(
        self,
        path: str | Path,
    ) -> WorkbookProfile:

        path = Path(path)

        if not path.is_file():
            raise WorkbookProfilingError(
                "Workbook does not exist."
            )

        if path.suffix.lower() not in {
            ".xlsx", ".xlsm"
        }:
            raise WorkbookProfilingError(
                "Profiler supports XLSX and XLSM."
            )

        workbook = None
        cached_workbook = None

        try:

            with ZipFile(path) as archive:

                if sum(
                    item.file_size
                    for item in archive.infolist()
                ) > self.max_uncompressed_bytes:

                    raise WorkbookProfilingError(
                        "Uncompressed workbook exceeds limit."
                    )

                names = {
                    name.lower()
                    for name in archive.namelist()
                }

                blank_results = blank_text_formula_results(
                    archive
                )

                comment_vml = comment_drawings(archive)

            has_macros = any(
                name.endswith("vbaproject.bin")
                for name in names
            )

            has_external_links = any(
                name.startswith("xl/externallinks/")
                for name in names
            )

            has_pivot_tables = any(
                name.startswith("xl/pivottables/")
                for name in names
            )

            has_advanced_objects = any(
                name not in comment_vml
                and name.startswith(
                    (
                        "xl/slicers/",
                        "xl/slicercaches/",
                        "xl/activex/",
                        "xl/embeddings/",
                        "xl/querytables/",
                        "xl/model/",
                        "xl/connections",
                        "customxml/",
                        "xl/drawings/",
                        "xl/ctrlprops/",
                        "xl/threadedcomments/",
                        "xl/persons/",
                    )
                )
                for name in names
            )

            workbook = load_workbook(
                path,
                data_only=False,
                keep_links=True,
            )

            cached_workbook = load_workbook(
                path,
                data_only=True,
                read_only=True,
            )

            profiles = []

            scan_cells = 0

            for sheet in workbook.worksheets:

                rows = sheet.max_row
                columns = sheet.max_column

                scan_cells += rows * columns

                if scan_cells > self.max_scan_cells:

                    raise WorkbookProfilingError(
                        "Workbook exceeds cell scan limit."
                    )

                populated = 0
                formulas = 0
                missing_caches = 0
                blank_formulas = 0
                comments = 0

                sheet_blanks = blank_results.get(
                    sheet.title,
                    set(),
                )

                cached_sheet = cached_workbook[sheet.title]

                cached_rows = cached_sheet.iter_rows(
                    min_row=1,
                    max_row=rows,
                    min_col=1,
                    max_col=columns,
                    values_only=True,
                )

                for row, cached_row in zip(
                    sheet.iter_rows(),
                    cached_rows,
                ):

                    for cell, cached_value in zip(
                        row,
                        cached_row,
                    ):

                        if cell.value is not None:
                            populated += 1

                        if cell.comment is not None:
                            comments += 1

                        if cell.data_type == "f":

                            formulas += 1

                            if cell.coordinate in sheet_blanks:
                                blank_formulas += 1

                            elif (
                                cached_value is None
                                or cached_value in ERROR_CODES
                            ):
                                missing_caches += 1

                profiles.append(
                    SheetProfile(
                        name=sheet.title,
                        state=sheet.sheet_state,
                        rows=rows,
                        columns=columns,
                        populated_cells=populated,
                        formula_cells=formulas,
                        missing_formula_caches=(
                            missing_caches
                        ),
                        merged_ranges=len(
                            sheet.merged_cells.ranges
                        ),
                        hidden_rows=sum(
                            bool(d.hidden)
                            for d in sheet.row_dimensions.values()
                        ),
                        hidden_columns=sum(
                            bool(d.hidden)
                            for d in sheet.column_dimensions.values()
                        ),
                        protected=bool(
                            sheet.protection.sheet
                        ),
                        charts=len(sheet._charts),
                        images=len(sheet._images),
                        tables=len(sheet.tables),
                        blank_formula_results=blank_formulas,
                        comments=comments,
                    )
                )

            return WorkbookProfile(
                filename=path.name,
                extension=path.suffix.lower(),
                size_bytes=path.stat().st_size,
                sheets=tuple(profiles),
                has_macros=has_macros,
                has_external_links=has_external_links,
                has_pivot_tables=has_pivot_tables,
                has_advanced_objects=has_advanced_objects,
                workbook_protected=bool(
                    workbook.security
                    and (
                        workbook.security.lockStructure
                        or workbook.security.lockWindows
                    )
                ),
            )

        except WorkbookProfilingError:
            raise

        except Exception as exc:

            raise WorkbookProfilingError(
                "Unable to inspect workbook."
            ) from exc

        finally:

            if workbook is not None:
                workbook.close()

            if cached_workbook is not None:
                cached_workbook.close()
