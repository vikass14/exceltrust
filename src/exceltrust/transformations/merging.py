"""Traceable dataset merging and relational joins."""

from dataclasses import dataclass

import pandas as pd

from exceltrust.exceptions import TransformationError


@dataclass
class MergeResult:

    data: pd.DataFrame
    duplicates: pd.DataFrame
    report: pd.DataFrame


class DataMerger:

    RESERVED_COLUMNS = {
        "_source_file",
        "_source_sheet",
        "_source_row",
    }

    def append(
        self,
        datasets: dict[tuple[str, str], pd.DataFrame],
        duplicate_keys: list[str] | None = None,
        require_same_schema: bool = True,
    ) -> MergeResult:

        if not datasets:

            raise TransformationError(
                "No datasets supplied."
            )

        if duplicate_keys is not None and not duplicate_keys:

            raise TransformationError(
                "Duplicate keys cannot be empty."
            )

        frames = []
        report = []

        reference_columns = None

        for (filename, sheetname), data in datasets.items():

            if not data.columns.is_unique:

                raise TransformationError(
                    "Dataset contains duplicate columns."
                )

            if self.RESERVED_COLUMNS.intersection(
                data.columns
            ):

                raise TransformationError(
                    "Reserved provenance column collision."
                )

            if duplicate_keys is not None:

                if not set(duplicate_keys).issubset(
                    data.columns
                ):

                    raise TransformationError(
                        "Duplicate keys missing from source."
                    )

            if reference_columns is None:

                reference_columns = list(data.columns)

            elif require_same_schema:

                if set(data.columns) != set(
                    reference_columns
                ):

                    raise TransformationError(
                        "Source schemas are inconsistent."
                    )

            frame = data.copy(deep=True)

            frame["_source_file"] = filename
            frame["_source_sheet"] = sheetname

            # Logical record number, not physical Excel row.
            frame["_source_row"] = range(
                1,
                len(frame) + 1,
            )

            frames.append(frame)

            report.append(
                {
                    "source_file": filename,
                    "source_sheet": sheetname,
                    "input_rows": len(data),
                    "input_columns": len(data.columns),
                }
            )

        merged = pd.concat(
            frames,
            ignore_index=True,
            sort=False,
        )

        business_columns = [
            column
            for column in merged.columns
            if column not in self.RESERVED_COLUMNS
        ]

        keys = duplicate_keys or business_columns

        if not keys:

            raise TransformationError(
                "No business columns available."
            )

        duplicates = merged.loc[
            merged.duplicated(
                subset=keys,
                keep=False,
            )
        ].copy()

        expected_rows = sum(
            len(frame)
            for frame in frames
        )

        if len(merged) != expected_rows:

            raise TransformationError(
                "Unexpected record loss during merging."
            )

        return MergeResult(
            data=merged,
            duplicates=duplicates,
            report=pd.DataFrame(report),
        )

    def join(
        self,
        left: pd.DataFrame,
        right: pd.DataFrame,
        keys: list[str],
        how: str = "left",
        cardinality: str = "many_to_one",
    ) -> tuple[pd.DataFrame, dict]:

        if not keys:

            raise TransformationError(
                "Join keys must be explicitly supplied."
            )

        if not left.columns.is_unique or not right.columns.is_unique:

            raise TransformationError(
                "Join inputs contain duplicate columns."
            )

        if how not in {"left", "right", "inner", "outer"}:

            raise TransformationError(
                "Unsupported join type."
            )

        if cardinality not in {
            "one_to_one",
            "one_to_many",
            "many_to_one",
        }:

            raise TransformationError(
                "Unrestricted many-to-many joins are disabled."
            )

        for frame in (left, right):

            if not set(keys).issubset(frame.columns):

                raise TransformationError(
                    "Join keys are missing."
                )

            if frame[keys].isna().any().any():

                raise TransformationError(
                    "Missing join identifiers require resolution."
                )

            if "_merge" in frame.columns:

                raise TransformationError(
                    "Reserved merge indicator already exists."
                )

        overlapping = (
            set(left.columns)
            & set(right.columns)
        ) - set(keys)

        if overlapping:

            raise TransformationError(
                "Overlapping non-key columns require "
                "explicit renaming before joining."
            )

        try:

            merged = pd.merge(
                left,
                right,
                on=keys,
                how=how,
                validate=cardinality,
                indicator=True,
            )

        except Exception as exc:

            raise TransformationError(
                "Relational join validation failed."
            ) from exc

        report = {
            "join_type": how,
            "cardinality": cardinality,
            "join_keys": keys,
            "left_rows": len(left),
            "right_rows": len(right),
            "output_rows": len(merged),
            "matched_output_rows": int(
                (merged["_merge"] == "both").sum()
            ),
            "left_only_output_rows": int(
                (merged["_merge"] == "left_only").sum()
            ),
            "right_only_output_rows": int(
                (merged["_merge"] == "right_only").sum()
            ),
        }

        return merged, report
