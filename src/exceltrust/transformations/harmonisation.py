"""Explicit schema and variable harmonisation."""

from dataclasses import dataclass

import pandas as pd

from exceltrust.exceptions import TransformationError


@dataclass
class HarmonisationResult:

    data: pd.DataFrame
    mapping_report: pd.DataFrame
    missing_columns: list[str]
    unexpected_columns: list[str]


class DataHarmoniser:

    def harmonise(
        self,
        data: pd.DataFrame,
        mapping: dict[str, str],
        canonical_columns: list[str],
        required_columns: list[str] | None = None,
        keep_unmapped: bool = True,
    ) -> HarmonisationResult:

        if not data.columns.is_unique:

            raise TransformationError(
                "Source columns must be unique."
            )

        if len(canonical_columns) != len(
            set(canonical_columns)
        ):

            raise TransformationError(
                "Canonical columns must be unique."
            )

        required_columns = required_columns or []

        if not set(required_columns).issubset(
            canonical_columns
        ):

            raise TransformationError(
                "Required columns must belong to "
                "the canonical schema."
            )

        if not set(mapping.values()).issubset(
            canonical_columns
        ):

            raise TransformationError(
                "Mapping contains unknown target variables."
            )

        result = data.copy(deep=True)

        final_names = [
            mapping.get(column, column)
            for column in result.columns
        ]

        if len(final_names) != len(set(final_names)):

            raise TransformationError(
                "Multiple source variables map to "
                "the same destination variable."
            )

        report = []

        for column in result.columns:

            target = mapping.get(column, column)

            report.append(
                {
                    "source_column": column,
                    "target_column": target,
                    "mapping_status": (
                        "mapped"
                        if column in mapping
                        else "unchanged"
                        if target in canonical_columns
                        else "unmapped"
                    ),
                }
            )

        result.columns = final_names

        missing = [
            column
            for column in canonical_columns
            if column not in result.columns
        ]

        missing_required = set(required_columns) & set(missing)

        if missing_required:

            raise TransformationError(
                f"Required variables missing: {missing_required}"
            )

        unexpected = [
            column
            for column in result.columns
            if column not in canonical_columns
        ]

        for column in missing:

            result[column] = pd.NA

            report.append(
                {
                    "source_column": None,
                    "target_column": column,
                    "mapping_status": "missing_added",
                }
            )

        if keep_unmapped:

            order = canonical_columns + unexpected

        else:

            if unexpected:

                raise TransformationError(
                    "Unmapped variables would be lost. "
                    "Provide an explicit mapping first."
                )

            order = canonical_columns

        result = result.loc[:, order]

        return HarmonisationResult(
            data=result,
            mapping_report=pd.DataFrame(report),
            missing_columns=missing,
            unexpected_columns=unexpected,
        )
