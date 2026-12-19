"""Verified duplicate diagnostics from a staged batch merge.

This stage creates one private XLSX artifact; it never changes the merged
workbook, resolves a disputed value, or performs a remote mutation.
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from exceltrust.exceptions import TransformationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.governance.security import validate_filename
from exceltrust.orchestration.batch_merge import (
    BatchMergeArtifact,
    EXCEL_MAX_COLUMNS,
    EXCEL_MAX_ROWS,
)
from exceltrust.transformations.duplicates import (
    DuplicateAnalyzer,
    GROUP_COLUMNS,
    MISSING_COLUMNS,
)

from exceltrust.orchestration.staged_tables import (
    read_merged_artifact,
    verify_merged_artifact,
    write_verified_tables,
)

DEFAULT_REPORT_CELL_BUDGET = 3_000_000


@dataclass(frozen=True)
class DuplicateReportArtifact:
    path: Path
    sha256: str
    size_bytes: int
    merged_sha256: str
    summary: dict[str, int | bool | None]


class DuplicateReportProcessor:
    def __init__(
        self,
        *,
        max_cells: int = DEFAULT_REPORT_CELL_BUDGET,
    ) -> None:
        if type(max_cells) is not int or max_cells <= 0:
            raise TransformationError("Duplicate report budget must be a positive integer.")
        self.max_cells = max_cells

    # Retain the established hooks while sharing their implementation with
    # other derived-workbook stages.
    _verify_merge = staticmethod(verify_merged_artifact)
    _read = staticmethod(read_merged_artifact)
    _write_and_verify = staticmethod(write_verified_tables)

    @staticmethod
    def _group_rows(records, groups):
        return [
            (*records[index], group.group_id, len(group.members), group.classification)
            for group in groups
            for index in group.members
        ]

    def report(
        self,
        workspace: TemporaryWorkspace,
        merged: BatchMergeArtifact,
        *,
        key_columns: Sequence[str] | None = None,
        output_name: str = "duplicates.xlsx",
    ) -> DuplicateReportArtifact:
        """Report exact duplicates and optional business-key/subset duplicates."""
        if not isinstance(output_name, str) or Path(output_name).suffix.lower() != ".xlsx":
            raise TransformationError("Duplicate report output must be XLSX.")
        validate_filename(output_name)
        source = self._verify_merge(workspace, merged)
        destination = workspace.file_path("staging", output_name)
        if destination.exists():
            raise TransformationError("Duplicate report output already exists.")
        if merged.columns * (merged.rows + 1) > self.max_cells:
            raise TransformationError("Duplicate analysis input budget exceeded.")
        columns, records = self._read(source, merged)
        self._verify_merge(workspace, merged)

        analysis = DuplicateAnalyzer().analyse(columns, records, key_columns=key_columns)
        summary = analysis.summary
        key_names = analysis.key_columns or ()
        # Check resource and XLSX limits before constructing report rows.
        shapes = (
            (len(summary) + 1, 2),
            (len(key_names) + 1, 1),
            (sum(len(g.members) for g in analysis.exact_groups) + 1, len(columns) + len(GROUP_COLUMNS)),
            (sum(len(g.members) for g in analysis.key_groups) + 1, len(columns) + len(GROUP_COLUMNS)),
            (len(analysis.missing_keys) + 1, len(columns) + len(MISSING_COLUMNS)),
        )
        if (
            any(rows > EXCEL_MAX_ROWS or cols > EXCEL_MAX_COLUMNS for rows, cols in shapes)
            or sum(rows * cols for rows, cols in shapes) > self.max_cells
        ):
            raise TransformationError("Duplicate report output budget or Excel limits exceeded.")
        tables = {
            "summary": (("metric", "value"), list(summary.items())),
            "key_columns": (("column",), [(name,) for name in key_names]),
            "exact_duplicates": (
                (*columns, *GROUP_COLUMNS), self._group_rows(records, analysis.exact_groups)
            ),
            "key_duplicates": (
                (*columns, *GROUP_COLUMNS), self._group_rows(records, analysis.key_groups)
            ),
            "missing_keys": (
                (*columns, *MISSING_COLUMNS),
                [(*records[index], count) for index, count in analysis.missing_keys],
            ),
        }

        with tempfile.NamedTemporaryFile(
            suffix=".xlsx",
            prefix=".duplicates_",
            dir=workspace.directory("staging"),
            delete=False,
        ) as temporary:
            temp_path = Path(temporary.name)
        try:
            self._write_and_verify(temp_path, tables)
            checksum = sha256_file(temp_path)
            self._verify_merge(workspace, merged)
            destination = workspace.file_path("staging", output_name)
            receipt = AtomicPublisher().publish(temp_path, destination, checksum)
            return DuplicateReportArtifact(
                receipt.destination, receipt.sha256, receipt.size_bytes, merged.sha256, dict(summary)
            )
        finally:
            temp_path.unlink(missing_ok=True)
