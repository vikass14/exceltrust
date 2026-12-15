"""Validated wide and long data transformations."""

import pandas as pd

from exceltrust.exceptions import TransformationError


class DataReshaper:

    def wide_to_long(
        self,
        data: pd.DataFrame,
        id_columns: list[str],
        value_columns: list[str],
        variable_name: str = "variable",
        value_name: str = "value",
    ) -> pd.DataFrame:

        if not data.columns.is_unique:

            raise TransformationError(
                "Column names must be unique."
            )

        if not id_columns or not value_columns:

            raise TransformationError(
                "Identifier and value columns are required."
            )

        if len(id_columns) != len(set(id_columns)):

            raise TransformationError(
                "Repeated identifier columns."
            )

        if len(value_columns) != len(set(value_columns)):

            raise TransformationError(
                "Repeated value columns."
            )

        if set(id_columns) & set(value_columns):

            raise TransformationError(
                "Identifier and value columns overlap."
            )

        required = set(id_columns + value_columns)

        if not required.issubset(data.columns):

            raise TransformationError(
                "Reshaping columns are missing."
            )

        if (
            variable_name == value_name
            or variable_name in data.columns
            or value_name in data.columns
        ):

            raise TransformationError(
                "Output column name collision."
            )

        if data[id_columns].isna().any().any():

            raise TransformationError(
                "Missing reshape identifiers."
            )

        if data.duplicated(
            subset=id_columns
        ).any():

            raise TransformationError(
                "Identifier combination is not unique."
            )

        result = data.melt(
            id_vars=id_columns,
            value_vars=value_columns,
            var_name=variable_name,
            value_name=value_name,
        )

        expected_rows = (
            len(data) * len(value_columns)
        )

        if len(result) != expected_rows:

            raise TransformationError(
                "Unexpected row count after reshaping."
            )

        return result

    def long_to_wide(
        self,
        data: pd.DataFrame,
        id_columns: list[str],
        variable_column: str,
        value_column: str,
    ) -> pd.DataFrame:

        if not data.columns.is_unique:

            raise TransformationError(
                "Column names must be unique."
            )

        if not id_columns:

            raise TransformationError(
                "Identifier columns are required."
            )

        keys = id_columns + [variable_column]

        required = keys + [value_column]

        if len(required) != len(set(required)):

            raise TransformationError(
                "Reshaping columns overlap."
            )

        if not set(required).issubset(data.columns):

            raise TransformationError(
                "Required reshape columns are missing."
            )

        if data[keys].isna().any().any():

            raise TransformationError(
                "Missing reshape identifiers."
            )

        if data.duplicated(subset=keys).any():

            raise TransformationError(
                "Duplicate identifier-variable combinations."
            )

        if set(data[variable_column].unique()) & set(id_columns):

            raise TransformationError(
                "Generated columns collide with identifiers."
            )

        result = data.pivot(
            index=id_columns,
            columns=variable_column,
            values=value_column,
        ).reset_index()

        result.columns.name = None

        return result
