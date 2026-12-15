"""Explicit and auditable data standardisation."""

import re
import unicodedata

import pandas as pd

from exceltrust.exceptions import TransformationError


def normalise_column_name(name: str) -> str:

    name = unicodedata.normalize(
        "NFKC",
        str(name),
    )

    name = name.strip().lower()

    name = re.sub(
        r"[^\w]+",
        "_",
        name,
    )

    name = re.sub(
        r"_+",
        "_",
        name,
    )

    return name.strip("_")


class DataStandardiser:

    def standardise_columns(
        self,
        data: pd.DataFrame,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:

        if not data.columns.is_unique:

            raise TransformationError(
                "Original column names are not unique."
            )

        names = [
            normalise_column_name(column)
            for column in data.columns
        ]

        if any(not name for name in names):

            raise TransformationError(
                "Column normalisation produced an empty name."
            )

        if len(names) != len(set(names)):

            raise TransformationError(
                "Column normalisation produced collisions."
            )

        mapping = pd.DataFrame(
            {
                "original_column": list(data.columns),
                "standardised_column": names,
            }
        )

        result = data.copy(deep=True)
        result.columns = names

        return result, mapping

    def convert_types(
        self,
        data: pd.DataFrame,
        schema: dict[str, str],
        date_formats: dict[str, str] | None = None,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:

        result = data.copy(deep=True)

        date_formats = date_formats or {}

        report = []

        for column, target in schema.items():

            if column not in result.columns:

                raise TransformationError(
                    f"Column not found: {column}"
                )

            original = result[column]

            try:

                if target in {"integer", "Int64"}:

                    converted = pd.to_numeric(
                        original,
                        errors="raise",
                    ).astype("Int64")

                elif target in {"float", "Float64"}:

                    converted = pd.to_numeric(
                        original,
                        errors="raise",
                    ).astype("Float64")

                elif target == "string":

                    converted = original.astype("string")

                elif target == "datetime":

                    if column not in date_formats:

                        raise TransformationError(
                            "Explicit date format required."
                        )

                    converted = pd.to_datetime(
                        original,
                        format=date_formats[column],
                        errors="raise",
                    )

                else:

                    raise TransformationError(
                        f"Unsupported data type: {target}"
                    )

                if (
                    original.notna()
                    & converted.isna()
                ).any():

                    raise TransformationError(
                        "Conversion introduced missing values."
                    )

            except Exception as exc:

                raise TransformationError(
                    f"Type conversion failed for {column}."
                ) from exc

            result[column] = converted

            report.append(
                {
                    "column": column,
                    "original_type": str(original.dtype),
                    "target_type": str(converted.dtype),
                    "non_missing_values": int(
                        converted.notna().sum()
                    ),
                }
            )

        return result, pd.DataFrame(report)

    def convert_units(
        self,
        data: pd.DataFrame,
        column: str,
        source_unit: str,
        target_unit: str,
    ) -> tuple[pd.DataFrame, dict]:

        conversions = {
            ("cm", "m"): 0.01,
            ("m", "cm"): 100,
            ("g", "kg"): 0.001,
            ("kg", "g"): 1000,
            ("lb", "kg"): 0.45359237,
            ("kg", "lb"): 1 / 0.45359237,
            ("inch", "cm"): 2.54,
            ("cm", "inch"): 1 / 2.54,
        }

        if column not in data.columns:

            raise TransformationError(
                f"Column not found: {column}"
            )

        key = (source_unit, target_unit)

        if source_unit == target_unit:

            factor = 1.0

        elif key in conversions:

            factor = conversions[key]

        else:

            raise TransformationError(
                "Unsupported unit conversion."
            )

        result = data.copy(deep=True)

        result[column] = pd.to_numeric(
            result[column],
            errors="raise",
        ) * factor

        report = {
            "column": column,
            "source_unit": source_unit,
            "target_unit": target_unit,
            "conversion_factor": factor,
            "affected_rows": int(
                result[column].notna().sum()
            ),
        }

        return result, report
