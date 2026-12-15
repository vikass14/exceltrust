"""Conservative OpenPyXL values-only processing engine."""

from __future__ import annotations

import shutil
import tempfile
import time

from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook

from exceltrust.engines.base import (
    BaseEngine,
    EngineCapabilities,
    EngineResult,
)

from exceltrust.exceptions import (
    EngineError,
    FormulaValidationError,
    ProtectedWorkbookError,
)

from exceltrust.governance.checksum import sha256_file

from exceltrust.profiling.package_parts import (
    blank_text_formula_results,
)

from exceltrust.profiling.workbook_profiler import (
    WorkbookProfiler,
)


class OpenPyXLEngine(BaseEngine):

    def capabilities(self) -> EngineCapabilities:

        return EngineCapabilities(
            name="openpyxl",
            available=True,
            extensions=(".xlsx",),
            supports_recalculation=False,
            supports_cached_values=True,
            preserves_workbook_structure=True,
            supports_tabular_processing=True,
            requires_native_excel=False,
            reason=(
                "Supports basic XLSX workbooks. "
                "Cannot recalculate formulas."
            ),
        )

    def convert_values_only(
        self,
        source: str | Path,
        destination: str | Path,
        allow_cached_values: bool = False,
    ) -> EngineResult:

        started = time.perf_counter()

        source = Path(source)
        destination = Path(destination)

        if source.resolve() == destination.resolve():

            raise EngineError(
                "Source and destination must differ."
            )

        if destination.exists() or destination.is_symlink():

            raise EngineError(
                "Destination already exists."
            )

        if (
            source.suffix.lower() != ".xlsx"
            or destination.suffix.lower() != ".xlsx"
        ):

            raise EngineError(
                "Only XLSX conversion is supported."
            )

        original_hash = sha256_file(source)

        profile = WorkbookProfiler().profile(source)

        if (
            profile.protected_sheets
            or profile.workbook_protected
        ):

            raise ProtectedWorkbookError(
                "Protected workbook cannot be transformed."
            )

        if (
            profile.has_macros
            or profile.has_external_links
            or profile.has_pivot_tables
            or profile.has_advanced_objects
        ):

            raise EngineError(
                "Workbook contains unsupported features."
            )

        if (
            profile.total_formulas
            and not allow_cached_values
        ):

            raise FormulaValidationError(
                "Formula caches require explicit permission."
            )

        if profile.missing_formula_caches:

            raise FormulaValidationError(
                "Formula caches are missing."
            )

        workbook = None
        cached = None

        replaced = 0
        blanked = 0
        published = False

        with ZipFile(source) as archive:
            blank_results = blank_text_formula_results(archive)

        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        try:

            with tempfile.TemporaryDirectory(
                dir=destination.parent
            ) as temporary:

                temporary_output = (
                    Path(temporary) / "converted.xlsx"
                )

                workbook = load_workbook(
                    source,
                    data_only=False,
                )

                cached = load_workbook(
                    source,
                    data_only=True,
                )

                for sheet in workbook.worksheets:

                    cached_sheet = cached[sheet.title]

                    sheet_blanks = blank_results.get(
                        sheet.title,
                        set(),
                    )

                    for row in sheet.iter_rows():

                        for cell in row:

                            if cell.data_type != "f":
                                continue

                            cached_cell = cached_sheet[
                                cell.coordinate
                            ]

                            value = cached_cell.value

                            if (
                                value is None
                                and cell.coordinate in sheet_blanks
                            ):

                                # Excel shows an empty-text result as a
                                # blank cell, so values-only leaves it empty.
                                cell.value = None
                                blanked += 1
                                replaced += 1
                                continue

                            if (
                                value is None
                                or cached_cell.data_type == "e"
                            ):

                                raise FormulaValidationError(
                                    "Unusable formula cache."
                                )

                            cell.value = value

                            # Prevent cached text beginning
                            # with '=' becoming a new formula.
                            if isinstance(value, str):

                                cell.data_type = "s"

                            replaced += 1

                workbook.save(temporary_output)

                workbook.close()
                workbook = None

                cached.close()
                cached = None

                output_profile = (
                    WorkbookProfiler().profile(
                        temporary_output
                    )
                )

                if output_profile.total_formulas:

                    raise FormulaValidationError(
                        "Formulas remain in output."
                    )

                if (
                    output_profile.sheet_count
                    != profile.sheet_count
                ):

                    raise EngineError(
                        "Worksheet count changed."
                    )

                if (
                    output_profile.total_populated_cells
                    != profile.total_populated_cells - blanked
                ):

                    raise EngineError(
                        "Populated cell count changed."
                    )

                if sum(
                    sheet.comments
                    for sheet in output_profile.sheets
                ) != sum(
                    sheet.comments
                    for sheet in profile.sheets
                ):

                    raise EngineError(
                        "Cell comments were not preserved."
                    )

                if replaced != profile.total_formulas:

                    raise FormulaValidationError(
                        "Formula replacement count differs."
                    )

                if sha256_file(source) != original_hash:

                    raise EngineError(
                        "Original workbook changed."
                    )

                with temporary_output.open("rb") as reader:

                    with destination.open("xb") as writer:

                        published = True

                        shutil.copyfileobj(
                            reader,
                            writer,
                        )

                if (
                    sha256_file(destination)
                    != sha256_file(temporary_output)
                ):

                    raise EngineError(
                        "Output checksum mismatch."
                    )

        except Exception:

            if published:
                destination.unlink(missing_ok=True)

            raise

        finally:

            if workbook is not None:
                workbook.close()

            if cached is not None:
                cached.close()

        warnings = ()

        if replaced:

            warnings = (
                "Existing formula caches were used. "
                "Their freshness cannot be guaranteed.",
            )

        return EngineResult(
            engine="openpyxl",
            source=source,
            destination=destination,
            formulas_replaced=replaced,
            duration_seconds=(
                time.perf_counter() - started
            ),
            warnings=warnings,
        )
