"""Quantitative dataset quality indicators."""

import pandas as pd

from exceltrust.models import ValidationStatus


class DataQualityAssessor:

    @staticmethod
    def _percentage(numerator, denominator):

        if denominator == 0:
            return None

        return round(
            numerator / denominator * 100,
            2,
        )

    def assess_columns(
        self,
        data: pd.DataFrame,
    ) -> pd.DataFrame:

        if not data.columns.is_unique:

            raise ValueError(
                "Column names must be unique."
            )

        records = []

        for column in data.columns:

            series = data[column]

            blank = series.map(
                lambda value: (
                    isinstance(value, str)
                    and not value.strip()
                )
            )

            missing_mask = series.isna() | blank

            observed = series.loc[~missing_mask]

            total = len(series)
            missing = int(missing_mask.sum())
            non_missing = len(observed)

            distinct = int(
                observed.nunique(dropna=True)
            )

            records.append(
                {
                    "column": column,
                    "total_records": total,
                    "missing_records": missing,
                    "non_missing_records": non_missing,
                    "distinct_values": distinct,
                    "completeness_pct": self._percentage(
                        non_missing, total
                    ),
                    "distinctness_pct": self._percentage(
                        distinct, non_missing
                    ),
                    "missing_pct": self._percentage(
                        missing, total
                    ),
                    "data_type": str(series.dtype),
                }
            )

        return pd.DataFrame(records)

    def assess_dataset(
        self,
        data: pd.DataFrame,
        keys: list[str] | None = None,
    ) -> dict:

        if not data.columns.is_unique:

            raise ValueError(
                "Column names must be unique."
            )

        total_cells = data.shape[0] * data.shape[1]

        missing = int(data.isna().sum().sum())

        blank = sum(
            int(
                data[column].map(
                    lambda value: (
                        isinstance(value, str)
                        and not value.strip()
                    )
                ).sum()
            )
            for column in data.columns
        )

        missing += blank

        duplicate_rows = (
            int(data.duplicated(keep=False).sum())
            if len(data.columns)
            else 0
        )

        result = {
            "total_rows": len(data),
            "total_columns": len(data.columns),
            "total_cells": total_cells,
            "missing_cells": missing,
            "completeness_pct": self._percentage(
                total_cells - missing,
                total_cells,
            ),
            "exact_duplicate_rows": duplicate_rows,
            "duplicate_row_pct": self._percentage(
                duplicate_rows,
                len(data),
            ),
        }

        if keys is not None:

            if not keys or not set(keys).issubset(data.columns):

                raise ValueError(
                    "Valid identifier columns required."
                )

            missing_keys = data[keys].isna().any(axis=1)

            for key in keys:

                missing_keys |= data[key].map(
                    lambda value: (
                        isinstance(value, str)
                        and not value.strip()
                    )
                )

            duplicates = data.duplicated(
                subset=keys,
                keep=False,
            )

            invalid_keys = missing_keys | duplicates

            result.update(
                {
                    "missing_key_rows": int(
                        missing_keys.sum()
                    ),
                    "duplicate_key_rows": int(
                        duplicates.sum()
                    ),
                    "valid_unique_key_pct": self._percentage(
                        int((~invalid_keys).sum()),
                        len(data),
                    ),
                }
            )

        return result

    def assess_validation_results(
        self,
        results: list,
    ) -> dict:

        passed = sum(
            result.status == ValidationStatus.PASSED
            for result in results
        )

        failed = sum(
            result.status == ValidationStatus.FAILED
            for result in results
        )

        warnings = sum(
            result.status == ValidationStatus.WARNING
            for result in results
        )

        skipped = sum(
            result.status == ValidationStatus.SKIPPED
            for result in results
        )

        evaluated = passed + failed + warnings

        return {
            "total_checks": len(results),
            "passed_checks": passed,
            "failed_checks": failed,
            "warning_checks": warnings,
            "skipped_checks": skipped,
            "validation_pass_rate_pct": self._percentage(
                passed,
                evaluated,
            ),
            "validation_coverage_pct": self._percentage(
                evaluated,
                len(results),
            ),
        }
