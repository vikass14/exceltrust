"""Cross-variable and record-level consistency checks."""

import operator

import pandas as pd

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
    Severity,
)


class ConsistencyValidator:

    OPERATORS = {
        "lt": operator.lt,
        "le": operator.le,
        "gt": operator.gt,
        "ge": operator.ge,
        "eq": operator.eq,
        "ne": operator.ne,
    }

    @staticmethod
    def _result(
        name,
        failures,
        column=None,
        details=None,
    ):

        return ValidationResult(
            check_name=name,
            column_name=column,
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

    @staticmethod
    def _missing_columns(data, columns):

        missing = [
            column
            for column in columns
            if column not in data.columns
        ]

        if missing or not data.columns.is_unique:

            return ValidationResult(
                check_name="validation_input_columns",
                status=ValidationStatus.FAILED,
                severity=Severity.ERROR,
                message="Missing or ambiguous input columns.",
                details={"missing_columns": missing},
            )

        return None

    def validate_not_null(
        self,
        data: pd.DataFrame,
        column: str,
    ) -> ValidationResult:

        invalid = self._missing_columns(
            data, [column]
        )

        if invalid is not None:
            return invalid

        series = data[column]

        blank = series.map(
            lambda value: (
                isinstance(value, str)
                and not value.strip()
            )
        )

        failures = (
            series.isna() | blank
        ).sum()

        return self._result(
            "not_null",
            failures,
            column,
        )

    def validate_unique(
        self,
        data: pd.DataFrame,
        keys: list[str],
    ) -> ValidationResult:

        if not keys or len(keys) != len(set(keys)):

            raise ValueError(
                "Distinct identifier columns required."
            )

        invalid = self._missing_columns(data, keys)

        if invalid is not None:
            return invalid

        identifiers = data[keys]

        missing = identifiers.isna().any(axis=1)

        for key in keys:

            missing |= identifiers[key].map(
                lambda value: (
                    isinstance(value, str)
                    and not value.strip()
                )
            )

        duplicates = data.duplicated(
            subset=keys,
            keep=False,
        )

        failures = (missing | duplicates).sum()

        return self._result(
            "unique_key",
            failures,
            details={
                "keys": keys,
                "missing_key_rows": int(missing.sum()),
                "duplicate_rows": int(duplicates.sum()),
            },
        )

    def validate_range(
        self,
        data: pd.DataFrame,
        column: str,
        minimum: float,
        maximum: float,
        allow_missing: bool = True,
    ) -> ValidationResult:

        if minimum > maximum:
            raise ValueError("Invalid range.")

        invalid = self._missing_columns(
            data, [column]
        )

        if invalid is not None:
            return invalid

        original = data[column]

        numeric = pd.to_numeric(
            original,
            errors="coerce",
        )

        failures = (
            original.notna() & numeric.isna()
        )

        failures |= (
            numeric.notna()
            & ~numeric.between(minimum, maximum)
        )

        if not allow_missing:
            failures |= original.isna()

        return self._result(
            "numeric_range",
            failures.sum(),
            column,
            {
                "minimum": minimum,
                "maximum": maximum,
            },
        )

    def validate_allowed_values(
        self,
        data: pd.DataFrame,
        column: str,
        allowed_values: list,
        allow_missing: bool = True,
    ) -> ValidationResult:

        invalid = self._missing_columns(
            data, [column]
        )

        if invalid is not None:
            return invalid

        series = data[column]

        failures = (
            series.notna()
            & ~series.isin(allowed_values)
        )

        if not allow_missing:
            failures |= series.isna()

        return self._result(
            "allowed_values",
            failures.sum(),
            column,
        )

    def validate_relationship(
        self,
        data: pd.DataFrame,
        left: str,
        right: str,
        comparison: str,
        allow_missing: bool = False,
    ) -> ValidationResult:

        if comparison not in self.OPERATORS:

            raise ValueError(
                "Unsupported comparison operator."
            )

        invalid = self._missing_columns(
            data, [left, right]
        )

        if invalid is not None:
            return invalid

        complete = (
            data[left].notna()
            & data[right].notna()
        )

        failures = 0

        try:

            valid = self.OPERATORS[comparison](
                data.loc[complete, left],
                data.loc[complete, right],
            )

            failures = int(
                (~valid.fillna(False)).sum()
            )

        except (TypeError, ValueError):

            return ValidationResult(
                check_name="cross_variable_relationship",
                status=ValidationStatus.FAILED,
                severity=Severity.ERROR,
                message="Variables cannot be compared.",
            )

        if not allow_missing:

            failures += int((~complete).sum())

        return self._result(
            "cross_variable_relationship",
            failures,
            details={
                "left": left,
                "right": right,
                "comparison": comparison,
                "evaluated_rows": int(complete.sum()),
            },
        )
