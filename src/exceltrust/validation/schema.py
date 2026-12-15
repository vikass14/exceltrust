"""Dataset schema validation."""

import pandas as pd

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
    Severity,
)


class SchemaValidator:

    def validate(
        self,
        data: pd.DataFrame,
        required_columns: list[str],
        expected_types: dict[str, str] | None = None,
        allowed_columns: list[str] | None = None,
        allow_extra_columns: bool = True,
    ) -> list[ValidationResult]:

        results = []

        unique = data.columns.is_unique

        results.append(
            ValidationResult(
                check_name="unique_column_names",
                status=(
                    ValidationStatus.PASSED
                    if unique
                    else ValidationStatus.FAILED
                ),
                severity=Severity.ERROR,
                expected=True,
                observed=bool(unique),
            )
        )

        if not unique:
            return results

        missing = sorted(
            set(required_columns) - set(data.columns)
        )

        results.append(
            ValidationResult(
                check_name="required_columns",
                status=(
                    ValidationStatus.FAILED
                    if missing
                    else ValidationStatus.PASSED
                ),
                severity=Severity.ERROR,
                message=(
                    "Required columns are missing."
                    if missing
                    else "All required columns are present."
                ),
                details={"missing_columns": missing},
            )
        )

        if not allow_extra_columns:

            permitted = (
                allowed_columns
                if allowed_columns is not None
                else required_columns
            )

            unexpected = [
                str(column)
                for column in data.columns
                if column not in permitted
            ]

            results.append(
                ValidationResult(
                    check_name="unexpected_columns",
                    status=(
                        ValidationStatus.FAILED
                        if unexpected
                        else ValidationStatus.PASSED
                    ),
                    severity=Severity.ERROR,
                    details={
                        "unexpected_columns": unexpected
                    },
                )
            )

        for column, expected in (
            expected_types or {}
        ).items():

            if column not in data.columns:

                results.append(
                    ValidationResult(
                        check_name="column_data_type",
                        column_name=column,
                        status=ValidationStatus.FAILED,
                        severity=Severity.ERROR,
                        message="Column is missing.",
                        expected=expected,
                    )
                )

                continue

            observed = str(data[column].dtype)

            results.append(
                ValidationResult(
                    check_name="column_data_type",
                    column_name=column,
                    status=(
                        ValidationStatus.PASSED
                        if observed == expected
                        else ValidationStatus.FAILED
                    ),
                    severity=Severity.ERROR,
                    expected=expected,
                    observed=observed,
                )
            )

        return results
