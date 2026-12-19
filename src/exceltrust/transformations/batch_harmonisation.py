"""Explicit, non-destructive harmonisation of validated batch datasets."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import pandas as pd

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.duplicates import typed_value
from exceltrust.transformations.harmonisation import DataHarmoniser
from exceltrust.transformations.merging import DataMerger

EXCEL_MAX_COLUMNS = 16_384


@dataclass(frozen=True)
class HarmonisationPlan:
    """Canonical schema and explicit per-source rename rules.

    Keys in source_mappings are the unique original filename labels supplied
    to the batch merger. Required columns must exist in every input after
    renaming. Optional columns may be added with missing values.
    """

    canonical_columns: Sequence[str]
    required_columns: Sequence[str] = ()
    source_mappings: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    keep_unmapped: bool = False


@dataclass(frozen=True)
class ColumnMapping:
    source_file: str
    source_sheet: str
    source_column: str | None
    target_column: str
    status: str


@dataclass(frozen=True)
class BatchHarmonisationResult:
    datasets: dict[tuple[str, str], pd.DataFrame]
    column_mappings: tuple[ColumnMapping, ...]


def _names(values, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise TransformationError("Schema columns must be an explicit sequence.")
    names = tuple(values)
    if (
        (not names and not allow_empty)
        or any(not isinstance(name, str) or not name.strip() for name in names)
        or len(set(names)) != len(names)
        or DataMerger.RESERVED_COLUMNS.intersection(names)
    ):
        raise TransformationError("Schema columns must be unique nonblank business names.")
    return names


def excel_scalar(value):
    """Convert Pandas missing wrappers to blank; retain every other scalar."""
    if pd.isna(value):
        return None
    return value


def strict_column_mappings(datasets) -> tuple[ColumnMapping, ...]:
    return tuple(
        ColumnMapping(filename, sheetname, column, column, "unchanged")
        for (filename, sheetname), data in datasets.items()
        for column in data.columns
    )


class BatchHarmoniser:
    def harmonise(
        self,
        datasets: dict[tuple[str, str], pd.DataFrame],
        plan: HarmonisationPlan,
        *,
        max_cells: int,
    ) -> BatchHarmonisationResult:
        if not isinstance(plan, HarmonisationPlan) or type(plan.keep_unmapped) is not bool:
            raise TransformationError("A validated explicit harmonisation plan is required.")
        if type(max_cells) is not int or max_cells <= 0 or not datasets:
            raise TransformationError("Invalid batch harmonisation budget or empty input.")
        canonical = _names(plan.canonical_columns)
        required = _names(plan.required_columns, allow_empty=True)
        if not set(required).issubset(canonical):
            raise TransformationError("Required columns must belong to the canonical schema.")
        if not isinstance(plan.source_mappings, Mapping):
            raise TransformationError("Source mappings must be an explicit mapping.")

        source_names = {filename for filename, _ in datasets}
        if not set(plan.source_mappings).issubset(source_names):
            raise TransformationError("Mapping refers to an unknown input workbook.")
        # Copy rule dictionaries before use. Do not mutate caller configuration.
        mappings = {}
        for filename, mapping in plan.source_mappings.items():
            if not isinstance(mapping, Mapping):
                raise TransformationError("Each source mapping must be a dictionary.")
            entries = dict(mapping)
            if (
                any(not isinstance(k, str) or not isinstance(v, str)
                    for k, v in entries.items())
                or not set(entries.values()).issubset(canonical)
            ):
                raise TransformationError("Mapped target columns must belong to the canonical schema.")
            mappings[filename] = entries

        union = list(canonical)
        union_set = set(canonical)
        planned = {}
        for key, frame in datasets.items():
            filename, _ = key
            columns = _names(list(frame.columns))
            mapping = mappings.get(filename, {})
            if not set(mapping).issubset(columns):
                raise TransformationError("Mapping refers to a missing source column.")
            renamed = tuple(mapping.get(name, name) for name in columns)
            if len(set(renamed)) != len(renamed):
                raise TransformationError("Multiple source columns map to the same target.")
            if not set(required).issubset(renamed):
                raise TransformationError("A required canonical column is absent from an input.")
            extras = [name for name in renamed if name not in canonical]
            if extras and not plan.keep_unmapped:
                raise TransformationError("Unmapped columns would be lost; provide mappings or retain them.")
            for name in extras:
                if name not in union_set:
                    union.append(name)
                    union_set.add(name)
            planned[key] = (columns, renamed, mapping)

        rows = sum(len(frame) for frame in datasets.values())
        if len(union) + 3 > EXCEL_MAX_COLUMNS or (rows + 1) * (len(union) + 3) > max_cells:
            raise TransformationError("Harmonised batch exceeds the Excel or cell budget.")

        result = {}
        entries = []
        canonical_set = set(canonical)
        for key, frame in datasets.items():
            filename, sheetname = key
            columns, renamed, mapping = planned[key]
            actual = DataHarmoniser().harmonise(
                frame,
                mapping=mapping,
                canonical_columns=union,
                required_columns=list(required),
                keep_unmapped=False,
            ).data
            if tuple(actual.columns) != tuple(union) or len(actual) != len(frame):
                raise TransformationError("Harmonisation output shape changed.")
            target_indices = {name: index for index, name in enumerate(renamed)}
            # Check all values, including fields added as blank. This avoids
            # relying on engine dtype inference or a mutable mapping report.
            for original, aligned in zip(
                frame.itertuples(index=False, name=None),
                actual.itertuples(index=False, name=None),
                strict=True,
            ):
                for name, observed in zip(union, aligned, strict=True):
                    expected = original[target_indices[name]] if name in target_indices else None
                    if typed_value(excel_scalar(observed)) != typed_value(excel_scalar(expected)):
                        raise TransformationError("Harmonisation changed a source value.")

            for original, target in zip(columns, renamed, strict=True):
                entries.append(ColumnMapping(
                    filename, sheetname, original, target,
                    "mapped" if original != target else
                    "unchanged" if target in canonical_set else "unmapped_retained",
                ))
            for name in union:
                if name not in target_indices:
                    entries.append(ColumnMapping(
                        filename, sheetname, None, name,
                        "missing_added" if name in canonical_set else "union_missing_added",
                    ))
            result[key] = actual
        return BatchHarmonisationResult(result, tuple(entries))


def verify_append_values(datasets, merged: pd.DataFrame) -> None:
    """Check the append's values and provenance against every aligned source."""
    business = tuple(name for name in merged.columns if name not in DataMerger.RESERVED_COLUMNS)
    if tuple(merged.columns) != (*business, "_source_file", "_source_sheet", "_source_row"):
        raise TransformationError("Unexpected merged provenance column order.")
    expected = (
        (*row, filename, sheetname, number)
        for (filename, sheetname), frame in datasets.items()
        for number, row in enumerate(frame.loc[:, list(business)].itertuples(index=False, name=None), 1)
    )
    if len(merged) != sum(len(frame) for frame in datasets.values()):
        raise TransformationError("Merged row reconciliation failed.")
    for left, right in zip(expected, merged.itertuples(index=False, name=None), strict=True):
        if tuple(typed_value(excel_scalar(value)) for value in left) != tuple(
            typed_value(excel_scalar(value)) for value in right
        ):
            raise TransformationError("Merged data or source provenance changed.")
