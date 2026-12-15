"""Non-destructive tabular data cleaning."""

from dataclasses import dataclass

import pandas as pd

from exceltrust.exceptions import TransformationError


@dataclass
class CleaningResult:

    data: pd.DataFrame
    duplicates: pd.DataFrame
    report: pd.DataFrame


class DataCleaner:

    def clean(
        self,
        data: pd.DataFrame,
        trim_whitespace: bool = True,
        normalise_missing: bool = False,
        missing_tokens: tuple[str, ...] = ("",),
        duplicate_keys: list[str] | None = None,
        remove_duplicates: bool = False,
    ) -> CleaningResult:

        if not data.columns.is_unique:

            raise TransformationError(
                "Duplicate column names are not supported."
            )

        if duplicate_keys is not None:

            if not duplicate_keys:

                raise TransformationError(
                    "Duplicate keys cannot be empty."
                )

            missing = set(duplicate_keys) - set(data.columns)

            if missing:

                raise TransformationError(
                    f"Duplicate keys not found: {missing}"
                )

        cleaned = data.copy(deep=True)

        records = []

        for column in cleaned.columns:

            before = cleaned[column].copy()

            whitespace_changes = 0
            missing_changes = 0

            if trim_whitespace:

                whitespace_changes = int(
                    before.map(
                        lambda value: (
                            isinstance(value, str)
                            and value != value.strip()
                        )
                    ).sum()
                )

                cleaned[column] = cleaned[column].map(
                    lambda value: (
                        value.strip()
                        if isinstance(value, str)
                        else value
                    )
                )

            if normalise_missing:

                tokens = set(missing_tokens)

                mask = cleaned[column].map(
                    lambda value: (
                        isinstance(value, str)
                        and value in tokens
                    )
                )

                missing_changes = int(mask.sum())

                cleaned.loc[mask, column] = pd.NA

            records.append(
                {
                    "column": column,
                    "whitespace_changes": whitespace_changes,
                    "missing_values_normalised": missing_changes,
                    "missing_before": int(before.isna().sum()),
                    "missing_after": int(
                        cleaned[column].isna().sum()
                    ),
                }
            )

        duplicate_mask = cleaned.duplicated(
            subset=duplicate_keys,
            keep=False,
        )

        duplicates = cleaned.loc[
            duplicate_mask
        ].copy()

        rows_before = len(cleaned)

        if remove_duplicates:

            if duplicate_keys is not None:

                raise TransformationError(
                    "Key-based duplicates require an "
                    "explicit conflict-resolution policy."
                )

            cleaned = cleaned.drop_duplicates(
                keep="first"
            )

        report = pd.DataFrame(records)

        report.attrs["rows_before"] = rows_before
        report.attrs["rows_after"] = len(cleaned)
        report.attrs["duplicate_rows"] = len(duplicates)
        report.attrs["rows_removed"] = (
            rows_before - len(cleaned)
        )

        return CleaningResult(
            data=cleaned,
            duplicates=duplicates,
            report=report,
        )
