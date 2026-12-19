"""Non-destructive, typed duplicate diagnostics for merged records."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Sequence

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.merging import DataMerger

GROUP_COLUMNS = (
    "_duplicate_group",
    "_duplicate_group_size",
    "_duplicate_class",
)
MISSING_COLUMNS = ("_missing_key_count",)
REPORT_COLUMNS = frozenset((*GROUP_COLUMNS, *MISSING_COLUMNS))


@dataclass(frozen=True)
class DuplicateGroup:
    group_id: int
    members: tuple[int, ...]
    classification: str


@dataclass(frozen=True)
class DuplicateAnalysis:
    """Record positions are zero-based internally; no records are deleted."""

    key_columns: tuple[str, ...] | None
    exact_groups: tuple[DuplicateGroup, ...]
    key_groups: tuple[DuplicateGroup, ...]
    missing_keys: tuple[tuple[int, int], ...]
    summary: dict[str, int | bool | None]


def typed_value(value):
    """Canonicalise Excel scalar types without conflating bool, number and text.

    Excel numeric 1 and 1.0 compare equal; text '1' and '001' remain distinct.
    No trimming, case folding or string-to-number conversions are performed.
    """
    if value is None:
        return ("missing", None)
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise TransformationError("Non-finite numeric value in duplicate analysis.")
        return ("number", value)
    if isinstance(value, str):
        return ("text", value)
    if isinstance(value, (datetime, date, time, timedelta)):
        return (type(value).__name__, value)
    raise TransformationError("Unsupported Excel scalar in duplicate analysis.")


def _missing_key(value) -> bool:
    # Whitespace-only identifiers are incomplete; nonblank strings are exact.
    return value is None or (isinstance(value, str) and not value.strip())


class DuplicateAnalyzer:
    """Report exact duplicates and optionally duplicates on chosen business keys."""

    def analyse(
        self,
        columns: Sequence[str],
        records: Sequence[tuple],
        *,
        key_columns: Sequence[str] | None = None,
    ) -> DuplicateAnalysis:
        columns = tuple(columns)
        if (
            not columns
            or any(not isinstance(c, str) or not c.strip() for c in columns)
            or len(set(columns)) != len(columns)
        ):
            raise TransformationError("Duplicate analysis requires unique nonblank columns.")
        if not DataMerger.RESERVED_COLUMNS.issubset(columns):
            raise TransformationError("Merged provenance columns are missing.")
        if REPORT_COLUMNS.intersection(columns):
            raise TransformationError("Duplicate report column collision.")

        business = tuple(c for c in columns if c not in DataMerger.RESERVED_COLUMNS)
        if not business:
            raise TransformationError("No business columns available for analysis.")
        business_indices = tuple(columns.index(c) for c in business)
        key_indices = ()
        if key_columns is not None:
            if not isinstance(key_columns, Sequence) or isinstance(key_columns, (str, bytes)):
                raise TransformationError("Duplicate keys must be a sequence of columns.")
            key_columns = tuple(key_columns)
            if (
                not key_columns
                or any(not isinstance(c, str) for c in key_columns)
                or len(set(key_columns)) != len(key_columns)
                or not set(key_columns).issubset(business)
            ):
                raise TransformationError("Duplicate keys must be unique existing business columns.")
            key_indices = tuple(columns.index(c) for c in key_columns)

        source_indices = tuple(
            columns.index(c) for c in ("_source_file", "_source_sheet", "_source_row")
        )
        seen_provenance = set()
        exact_buckets = {}
        key_buckets = {}
        exact_values = []
        missing = []

        for position, record in enumerate(records):
            if len(record) != len(columns):
                raise TransformationError("Merged record width mismatch.")
            filename, sheetname, row = (record[i] for i in source_indices)
            if (
                not isinstance(filename, str) or not filename.strip()
                or not isinstance(sheetname, str) or not sheetname.strip()
                or type(row) is not int or row <= 0
            ):
                raise TransformationError("Invalid merged record provenance.")
            identity = (filename, sheetname, row)
            if identity in seen_provenance:
                raise TransformationError("Duplicate merged record provenance.")
            seen_provenance.add(identity)

            exact = tuple(typed_value(record[i]) for i in business_indices)
            exact_values.append(exact)
            exact_buckets.setdefault(exact, []).append(position)
            if key_columns is not None:
                incomplete = sum(_missing_key(record[i]) for i in key_indices)
                if incomplete:
                    missing.append((position, incomplete))
                else:
                    key = tuple(typed_value(record[i]) for i in key_indices)
                    key_buckets.setdefault(key, []).append(position)

        exact_groups = tuple(
            DuplicateGroup(group_id, tuple(members), "exact_match")
            for group_id, members in enumerate(
                (v for v in exact_buckets.values() if len(v) > 1), 1
            )
        )
        key_groups = tuple(
            DuplicateGroup(
                group_id,
                tuple(members),
                "exact_match" if len({exact_values[i] for i in members}) == 1
                else "conflicting_values",
            )
            for group_id, members in enumerate(
                (v for v in key_buckets.values() if len(v) > 1), 1
            )
        )
        exact_positions = {i for group in exact_groups for i in group.members}
        key_positions = {i for group in key_groups for i in group.members}
        conflicts = tuple(group for group in key_groups if group.classification == "conflicting_values")
        complete = len(records) - len(missing)
        summary = {
            "total_rows": len(records),
            "exact_duplicate_groups": len(exact_groups),
            "exact_duplicate_rows": len(exact_positions),
            "exact_excess_rows": len(exact_positions) - len(exact_groups),
            "rows_not_in_exact_duplicate_groups": len(records) - len(exact_positions),
            "key_analysis_enabled": key_columns is not None,
            "complete_key_rows": complete if key_columns is not None else None,
            "missing_key_rows": len(missing) if key_columns is not None else None,
            "key_duplicate_groups": len(key_groups) if key_columns is not None else None,
            "key_duplicate_rows": len(key_positions) if key_columns is not None else None,
            "key_excess_rows": len(key_positions) - len(key_groups) if key_columns is not None else None,
            "unique_complete_key_rows": complete - len(key_positions) if key_columns is not None else None,
            "key_conflict_groups": len(conflicts) if key_columns is not None else None,
            "key_conflict_rows": sum(len(group.members) for group in conflicts) if key_columns is not None else None,
            "exact_and_key_duplicate_rows": len(exact_positions & key_positions) if key_columns is not None else None,
            "rows_removed": 0,
        }
        return DuplicateAnalysis(key_columns, exact_groups, key_groups, tuple(missing), summary)
