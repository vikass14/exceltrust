"""Observed, type-aware schema metadata without sample values or ranges."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Sequence

import pandas as pd

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.duplicates import typed_value
from exceltrust.transformations.merging import DataMerger
from exceltrust.transformations.schema import SchemaGenerator

DEFAULT_SCHEMA_CELL_BUDGET = 3_000_000
EXCEL_MAX_ROWS = 1_048_576

SCHEMA_COLUMNS = (
    "column_name", "role", "observed_type", "observed_types",
    "total_rows", "non_missing", "missing", "missing_percentage",
    "unique_values", "is_observed_unique", "is_nullable_observed",
)
COVERAGE_COLUMNS = (
    "source_file", "source_sheet", "column_name", "total_rows",
    "non_missing", "missing", "observed_type",
)


@dataclass(frozen=True)
class SchemaProfile:
    schema: tuple[tuple, ...]
    source_coverage: tuple[tuple, ...]
    summary: dict[str, int]


def _observed(values) -> tuple[str, str, int]:
    keys = [typed_value(value) for value in values if value is not None]
    types = sorted({key[0] for key in keys})
    # Numeric int and float intentionally share Excel's numeric category.
    primary = "empty" if not types else types[0] if len(types) == 1 else "mixed"
    return primary, ", ".join(types), len(set(keys))


class ObservedSchemaProfiler:
    def __init__(self, *, max_cells: int = DEFAULT_SCHEMA_CELL_BUDGET):
        if type(max_cells) is not int or max_cells <= 0:
            raise TransformationError("Schema cell budget must be a positive integer.")
        self.max_cells = max_cells

    def profile(
        self,
        columns: Sequence[str],
        records: Sequence[tuple],
    ) -> SchemaProfile:
        columns = tuple(columns)
        if (
            not columns
            or any(not isinstance(name, str) or not name.strip() for name in columns)
            or len(set(columns)) != len(columns)
            or not DataMerger.RESERVED_COLUMNS.issubset(columns)
            or len(columns) <= len(DataMerger.RESERVED_COLUMNS)
            or not records
        ):
            raise TransformationError("Schema profiling requires merged records and unique headers.")
        if (len(records) + 1) * len(columns) > self.max_cells:
            raise TransformationError("Schema input cell budget exceeded.")

        indices = tuple(columns.index(name) for name in ("_source_file", "_source_sheet", "_source_row"))
        identities = set()
        groups = {}
        for record in records:
            if len(record) != len(columns):
                raise TransformationError("Merged record width mismatch.")
            identity = tuple(record[index] for index in indices)
            filename, sheetname, row = identity
            if (
                not isinstance(filename, str) or not filename.strip()
                or not isinstance(sheetname, str) or not sheetname.strip()
                or type(row) is not int or row <= 0
                or identity in identities
            ):
                raise TransformationError("Invalid or duplicated source-record provenance.")
            identities.add(identity)
            groups.setdefault((filename, sheetname), []).append(record)

        business_indices = [i for i, name in enumerate(columns) if name not in DataMerger.RESERVED_COLUMNS]
        coverage_count = len(groups) * len(business_indices)
        # The summary contains six metrics and a header.
        if (
            len(columns) + 1 > EXCEL_MAX_ROWS
            or coverage_count + 1 > EXCEL_MAX_ROWS
            or ((len(columns) + 1) * len(SCHEMA_COLUMNS)
                + (coverage_count + 1) * len(COVERAGE_COLUMNS) + 14) > self.max_cells
        ):
            raise TransformationError("Schema report exceeds output cell budget or Excel row limit.")

        # Existing SchemaGenerator supplies baseline completeness counts, not
        # inferred pandas dtypes or untyped unique counts. The observed report
        # cross-checks completeness and calculates typed uniqueness itself.
        frame = pd.DataFrame(records, columns=columns, dtype=object)
        baseline = SchemaGenerator().generate(frame, include_value_ranges=False)
        if baseline["column_name"].tolist() != list(columns):
            raise TransformationError("Schema engine returned unexpected columns.")
        completeness = dict(zip(baseline["column_name"], baseline["missing"], strict=True))
        profile = []
        for index, name in enumerate(columns):
            values = [record[index] for record in records]
            missing = sum(value is None for value in values)
            if missing != completeness[name]:
                raise TransformationError("Schema completeness reconciliation failed.")
            primary, types, unique = _observed(values)
            profile.append((
                name,
                "provenance" if name in DataMerger.RESERVED_COLUMNS else "business",
                primary, types or None, len(records), len(records) - missing, missing,
                round(100 * missing / len(records), 2), unique,
                missing == 0 and unique == len(records), missing > 0,
            ))

        coverage = []
        for (filename, sheetname), group in groups.items():
            for index in business_indices:
                values = [record[index] for record in group]
                missing = sum(value is None for value in values)
                primary, _, _ = _observed(values)
                coverage.append((
                    filename, sheetname, columns[index], len(group),
                    len(group) - missing, missing, primary,
                ))
        counts = Counter(row[2] for row in profile if row[1] == "business")
        summary = {
            "total_rows": len(records),
            "business_columns": len(business_indices),
            "provenance_columns": len(DataMerger.RESERVED_COLUMNS),
            "source_worksheets": len(groups),
            "mixed_business_columns": counts["mixed"],
            "empty_business_columns": counts["empty"],
        }
        return SchemaProfile(tuple(profile), tuple(coverage), summary)
