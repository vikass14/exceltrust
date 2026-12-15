"""Validate formulas and Excel cell errors."""

from pathlib import Path

from openpyxl import load_workbook

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
    Severity,
)

from exceltrust.profiling.workbook_profiler import (
    WorkbookProfiler,
)


class FormulaValidator:

    def validate(
        self,
        path: str | Path,
        require_values_only: bool = True,
        fail_on_excel_errors: bool = True,
        require_formula_caches: bool = False,
    ) -> list[ValidationResult]:

        profile = WorkbookProfiler().profile(path)

        results = []

        if require_values_only:

            results.append(
                ValidationResult(
                    check_name="formula_removal",
                    status=(
                        ValidationStatus.PASSED
                        if profile.total_formulas == 0
                        else ValidationStatus.FAILED
                    ),
                    severity=Severity.ERROR,
                    expected=0,
                    observed=profile.total_formulas,
                    message=(
                        "Check for remaining worksheet formulas."
                    ),
                )
            )

        if require_formula_caches:

            results.append(
                ValidationResult(
                    check_name="formula_cache_availability",
                    status=(
                        ValidationStatus.PASSED
                        if profile.missing_formula_caches == 0
                        else ValidationStatus.FAILED
                    ),
                    severity=Severity.ERROR,
                    expected=0,
                    observed=profile.missing_formula_caches,
                    message=(
                        "Cache availability does not "
                        "establish cache freshness."
                    ),
                )
            )

        workbook = load_workbook(
            path,
            read_only=True,
            data_only=True,
        )

        try:

            for sheet in workbook.worksheets:

                errors = sum(
                    cell.data_type == "e"
                    for row in sheet.iter_rows()
                    for cell in row
                )

                status = ValidationStatus.PASSED

                if errors:

                    status = (
                        ValidationStatus.FAILED
                        if fail_on_excel_errors
                        else ValidationStatus.WARNING
                    )

                results.append(
                    ValidationResult(
                        check_name="excel_cell_errors",
                        sheet_name=sheet.title,
                        status=status,
                        severity=(
                            Severity.ERROR
                            if fail_on_excel_errors
                            else Severity.WARNING
                        ),
                        expected=0,
                        observed=errors,
                    )
                )

        finally:

            workbook.close()

        return results
