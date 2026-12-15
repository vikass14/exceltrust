"""Record-level and cell-level preservation checks."""

from math import isclose
from numbers import Real
from pathlib import Path

import pandas as pd

from openpyxl import load_workbook

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
    Severity,
)

from exceltrust.profiling.workbook_profiler import (
    WorkbookProfiler,
)


class DataLossValidator:

    def __init__(
        self,
        absolute_tolerance: float = 1e-10,
        relative_tolerance: float = 1e-9,
    ):

        self.absolute_tolerance = absolute_tolerance
        self.relative_tolerance = relative_tolerance

    def _equal(self, left, right):

        left_missing = bool(pd.isna(left))
        right_missing = bool(pd.isna(right))

        if left_missing or right_missing:

            return left_missing and right_missing

        if isinstance(left, bool) or isinstance(right, bool):

            return (
                type(left) is type(right)
                and left == right
            )

        if (
            isinstance(left, Real)
            and isinstance(right, Real)
        ):

            # Preserve exact comparison for integer IDs.
            if (
                isinstance(left, int)
                and isinstance(right, int)
            ):
                return left == right

            return isclose(
                left,
                right,
                abs_tol=self.absolute_tolerance,
                rel_tol=self.relative_tolerance,
            )

        if type(left) is not type(right):
            return False

        return bool(left == right)

    @staticmethod
    def _result(name, failures, details=None):

        return ValidationResult(
            check_name=name,
            status=(
                ValidationStatus.FAILED
                if failures
                else ValidationStatus.PASSED
            ),
            severity=Severity.ERROR,
            expected=0,
            observed=int(failures),
            details=details or {},
        )

    def compare_datasets(
        self,
        before: pd.DataFrame,
        after: pd.DataFrame,
        keys: list[str],
        protected_columns: list[str] | None = None,
    ) -> list[ValidationResult]:

        if not keys or len(keys) != len(set(keys)):

            raise ValueError(
                "Distinct comparison keys are required."
            )

        for frame in (before, after):

            if (
                not frame.columns.is_unique
                or not set(keys).issubset(frame.columns)
            ):

                return [
                    self._result(
                        "comparison_keys_available", 1
                    )
                ]

            missing = frame[keys].isna().any().any()

            duplicates = frame.duplicated(
                subset=keys
            ).any()

            if missing or duplicates:

                return [
                    self._result(
                        "comparison_keys_valid", 1
                    )
                ]

        source = before.set_index(keys)
        destination = after.set_index(keys)

        removed = source.index.difference(
            destination.index
        )

        added = destination.index.difference(
            source.index
        )

        common = source.index.intersection(
            destination.index
        )

        results = [
            self._result(
                "records_removed", len(removed)
            ),
            self._result(
                "records_added", len(added)
            ),
        ]

        columns = (
            list(source.columns)
            if protected_columns is None
            else protected_columns
        )

        for column in columns:

            if (
                column not in source.columns
                or column not in destination.columns
            ):

                results.append(
                    self._result(
                        "protected_column_missing",
                        1,
                        {"column": column},
                    )
                )

                continue

            original = source.loc[common, column]
            processed = destination.loc[common, column]

            changed = sum(
                not self._equal(left, right)
                for left, right in zip(
                    original.tolist(),
                    processed.tolist(),
                )
            )

            results.append(
                self._result(
                    "protected_values_changed",
                    changed,
                    {
                        "column": column,
                        "compared_records": len(common),
                    },
                )
            )

        return results

    def compare_workbooks(
        self,
        before: str | Path,
        after: str | Path,
    ) -> list[ValidationResult]:

        profiler = WorkbookProfiler()

        source_profile = profiler.profile(before)
        output_profile = profiler.profile(after)

        if source_profile.missing_formula_caches:

            return [
                self._result(
                    "source_formula_caches_available",
                    source_profile.missing_formula_caches,
                )
            ]

        source = load_workbook(
            before,
            read_only=True,
            data_only=True,
        )

        try:

            destination = load_workbook(
                after,
                read_only=True,
                data_only=False,
            )

            try:

                missing = (
                    set(source.sheetnames)
                    - set(destination.sheetnames)
                )

                added = (
                    set(destination.sheetnames)
                    - set(source.sheetnames)
                )

                results = [
                    self._result(
                        "worksheets_removed",
                        len(missing),
                    ),
                    self._result(
                        "worksheets_added",
                        len(added),
                    ),
                    self._result(
                        "remaining_formulas",
                        output_profile.total_formulas,
                    ),
                ]

                source_sheets = {
                    sheet.name: sheet
                    for sheet in source_profile.sheets
                }

                output_sheets = {
                    sheet.name: sheet
                    for sheet in output_profile.sheets
                }

                for name in source_sheets.keys() & output_sheets.keys():

                    left = source[name]
                    right = destination[name]

                    rows = max(
                        source_sheets[name].rows,
                        output_sheets[name].rows,
                    )

                    columns = max(
                        source_sheets[name].columns,
                        output_sheets[name].columns,
                    )

                    if rows * columns > profiler.max_scan_cells:

                        results.append(
                            self._result(
                                "comparison_scan_limit",
                                1,
                                {"sheet": name},
                            )
                        )

                        continue

                    changed = 0
                    removed_cells = 0
                    added_cells = 0

                    left_rows = left.iter_rows(
                        min_row=1,
                        max_row=rows,
                        min_col=1,
                        max_col=columns,
                        values_only=True,
                    )

                    right_rows = right.iter_rows(
                        min_row=1,
                        max_row=rows,
                        min_col=1,
                        max_col=columns,
                        values_only=True,
                    )

                    from itertools import zip_longest

                    empty_row = (None,) * columns

                    for left_row, right_row in zip_longest(
                        left_rows,
                        right_rows,
                        fillvalue=empty_row,
                    ):

                        for a, b in zip(left_row, right_row):

                            if a is not None and b is None:
                                removed_cells += 1

                            elif a is None and b is not None:
                                added_cells += 1

                            elif not self._equal(a, b):
                                changed += 1

                    results.extend(
                        [
                            self._result(
                                "cells_removed",
                                removed_cells,
                                {"sheet": name},
                            ),
                            self._result(
                                "cells_added",
                                added_cells,
                                {"sheet": name},
                            ),
                            self._result(
                                "cell_values_changed",
                                changed,
                                {"sheet": name},
                            ),
                        ]
                    )

                return results

            finally:

                destination.close()

        finally:

            source.close()
