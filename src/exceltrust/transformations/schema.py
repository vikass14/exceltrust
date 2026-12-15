"""Generate observed dataset schema metadata."""

import pandas as pd

from exceltrust.exceptions import TransformationError


class SchemaGenerator:

    def generate(
        self,
        data: pd.DataFrame,
        include_value_ranges: bool = False,
    ) -> pd.DataFrame:

        if not data.columns.is_unique:

            raise TransformationError(
                "Cannot profile duplicate column names."
            )

        records = []

        total_rows = len(data)

        for column in data.columns:

            series = data[column]

            missing = int(series.isna().sum())
            non_missing = total_rows - missing

            unique = int(
                series.nunique(dropna=True)
            )

            record = {
                "column_name": column,
                "data_type": str(series.dtype),
                "total_rows": total_rows,
                "non_missing": non_missing,
                "missing": missing,
                "missing_percentage": (
                    round(
                        missing / total_rows * 100,
                        2,
                    )
                    if total_rows
                    else 0.0
                ),
                "unique_values": unique,
                "is_observed_unique": bool(
                    total_rows > 0
                    and missing == 0
                    and unique == total_rows
                ),
                "is_nullable_observed": missing > 0,
                "minimum": None,
                "maximum": None,
            }

            if (
                include_value_ranges
                and non_missing
                and pd.api.types.is_numeric_dtype(series)
            ):

                record["minimum"] = series.min()
                record["maximum"] = series.max()

            records.append(record)

        return pd.DataFrame(records)
