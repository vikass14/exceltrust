"""Loss-checked wide-to-long reshaping with stable source-record identity."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import pandas as pd

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.duplicates import typed_value
from exceltrust.transformations.reshaping import DataReshaper

PROVENANCE_COLUMNS = ("_source_file", "_source_sheet", "_source_row")
EXCEL_MAX_ROWS = 1_048_576
EXCEL_MAX_COLUMNS = 16_384
DEFAULT_LONG_CELL_BUDGET = 3_000_000


@dataclass(frozen=True)
class LongFormatResult:
    columns: tuple[str, ...]
    records: tuple[tuple, ...]
    column_roles: tuple[tuple[str, str], ...]
    summary: dict[str, int | str]


def _selected_columns(value, business: set[str]) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise TransformationError("Column selection must be an explicit sequence.")
    names = tuple(value)
    if (
        not names
        or any(not isinstance(name, str) for name in names)
        or len(set(names)) != len(names)
        or not set(names).issubset(business)
    ):
        raise TransformationError("Select unique existing business columns.")
    return names


def _missing_identifier(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _engine_scalar(value):
    """Normalise only Pandas' internal scalar wrappers for typed comparison."""
    if value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, pd.Timestamp):
        if value.nanosecond:
            raise TransformationError("Unexpected sub-microsecond timestamp precision.")
        return value.to_pydatetime()
    if isinstance(value, pd.Timedelta):
        if value.nanoseconds:
            raise TransformationError("Unexpected sub-microsecond duration precision.")
        return value.to_pytimedelta()
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


class ProvenanceReshaper:
    """Reshape selected measurements without using a business ID as row identity.

    The existing DataReshaper performs the melt using the three provenance
    columns as unique identifiers. Selected business identifiers and all
    unselected business fields are copied as context, including missing IDs.
    Every melted value and provenance combination is checked against the
    original record before returning the long-format representation.
    """

    def __init__(self, *, max_cells: int = DEFAULT_LONG_CELL_BUDGET) -> None:
        if type(max_cells) is not int or max_cells <= 0:
            raise TransformationError("Long-format cell budget must be a positive integer.")
        self.max_cells = max_cells

    def reshape(
        self,
        columns: Sequence[str],
        records: Sequence[tuple],
        *,
        id_columns: Sequence[str],
        value_columns: Sequence[str],
        variable_name: str = "variable",
        value_name: str = "value",
    ) -> LongFormatResult:
        columns = tuple(columns)
        if (
            not columns
            or any(not isinstance(name, str) or not name.strip() for name in columns)
            or len(set(columns)) != len(columns)
            or not set(PROVENANCE_COLUMNS).issubset(columns)
        ):
            raise TransformationError("Long-format input requires unique headers and provenance.")
        if not records:
            raise TransformationError("No merged records supplied for reshaping.")
        business = set(columns) - set(PROVENANCE_COLUMNS)
        identifiers = _selected_columns(id_columns, business)
        measurements = _selected_columns(value_columns, business)
        if set(identifiers) & set(measurements):
            raise TransformationError("Identifier and measurement columns overlap.")
        if (
            not isinstance(variable_name, str)
            or not variable_name.strip()
            or not isinstance(value_name, str)
            or not value_name.strip()
            or variable_name == value_name
            or variable_name in columns
            or value_name in columns
        ):
            raise TransformationError("Invalid or colliding long-format output names.")

        context = tuple(
            name for name in columns
            if name in business and name not in identifiers and name not in measurements
        )
        retained = (*identifiers, *context, *PROVENANCE_COLUMNS)
        output_columns = (*retained, variable_name, value_name)
        roles = tuple(
            (name, "provenance" if name in PROVENANCE_COLUMNS
             else "identifier" if name in identifiers
             else "measurement" if name in measurements
             else "context")
            for name in columns
        )
        expected_rows = len(records) * len(measurements)
        # Include the small summary and column-role sheets in the output budget.
        # Summary is fixed at nine metrics plus its header.
        output_cells = (expected_rows + 1) * len(output_columns) + 20 + (len(roles) + 1) * 2
        if (
            len(records) + 1 > EXCEL_MAX_ROWS
            or len(columns) > EXCEL_MAX_COLUMNS
            or expected_rows + 1 > EXCEL_MAX_ROWS
            or len(output_columns) > EXCEL_MAX_COLUMNS
            or len(records) * len(columns) + len(columns) > self.max_cells
            or output_cells > self.max_cells
        ):
            raise TransformationError("Long-format cell budget or Excel limits exceeded.")

        indices = {name: index for index, name in enumerate(columns)}
        provenance_indices = tuple(indices[name] for name in PROVENANCE_COLUMNS)
        retained_indices = tuple(indices[name] for name in retained)
        identifiers_indices = tuple(indices[name] for name in identifiers)
        measurement_indices = tuple(indices[name] for name in measurements)
        seen_provenance = set()
        missing_ids = 0
        missing_values = 0
        for record in records:
            if len(record) != len(columns):
                raise TransformationError("Merged record width mismatch.")
            identity = tuple(record[index] for index in provenance_indices)
            filename, sheetname, row = identity
            if (
                not isinstance(filename, str) or not filename.strip()
                or not isinstance(sheetname, str) or not sheetname.strip()
                or type(row) is not int or row <= 0
                or identity in seen_provenance
            ):
                raise TransformationError("Invalid or duplicated source-record provenance.")
            for cell in record:
                typed_value(cell)  # Validate supported Excel scalars.
            seen_provenance.add(identity)
            missing_ids += any(_missing_identifier(record[index]) for index in identifiers_indices)
            missing_values += sum(record[index] is None for index in measurement_indices)

        # Use object dtype to preserve mixed identifiers and measurement types.
        # Only unique, nonmissing provenance participates in the legacy melt.
        input_columns = (*PROVENANCE_COLUMNS, *measurements)
        input_indices = (*provenance_indices, *measurement_indices)
        frame = pd.DataFrame(
            [tuple(record[index] for index in input_indices) for record in records],
            columns=input_columns,
            dtype=object,
        )
        melted = DataReshaper().wide_to_long(
            frame,
            id_columns=list(PROVENANCE_COLUMNS),
            value_columns=list(measurements),
            variable_name=variable_name,
            value_name=value_name,
        )
        if tuple(melted.columns) != (*PROVENANCE_COLUMNS, variable_name, value_name):
            raise TransformationError("Long-format engine returned unexpected columns.")
        if len(melted) != expected_rows:
            raise TransformationError("Long-format row reconciliation failed.")

        # The existing melt groups by configured measurement order, retaining
        # source order inside each group. Verify that every pair occurs once
        # and enforce that deterministic order.
        output = []
        expected_pairs = (
            (record, name)
            for name in measurements
            for record in records
        )
        for (record, name), actual in zip(
            expected_pairs, melted.itertuples(index=False, name=None), strict=True
        ):
            expected_identity = tuple(record[index] for index in provenance_indices)
            actual_identity = tuple(_engine_scalar(value) for value in actual[:3])
            if (
                tuple(typed_value(value) for value in actual_identity)
                != tuple(typed_value(value) for value in expected_identity)
                or actual[3] != name
                or typed_value(_engine_scalar(actual[4])) != typed_value(record[indices[name]])
            ):
                raise TransformationError("Long-format value or provenance reconciliation failed.")
            # Use the original Excel scalars after verifying the melt, rather
            # than retaining Pandas timestamp/nullable representation wrappers.
            output.append((
                *(record[index] for index in retained_indices),
                name,
                record[indices[name]],
            ))

        summary = {
            "input_rows": len(records),
            "output_rows": len(output),
            "measurement_columns": len(measurements),
            "identifier_columns": len(identifiers),
            "context_columns": len(context),
            "missing_identifier_source_rows": missing_ids,
            "missing_measurement_values": missing_values,
            "source_rows_removed": 0,
            "ordering": "measurement_then_source",
        }
        return LongFormatResult(output_columns, tuple(output), roles, summary)
