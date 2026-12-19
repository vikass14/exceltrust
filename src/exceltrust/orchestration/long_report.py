"""Stage a validated, loss-checked long-format workbook without remote writes."""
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
from exceltrust.orchestration.batch_merge import BatchMergeArtifact
from exceltrust.orchestration.staged_tables import (
    read_merged_artifact,
    verify_merged_artifact,
    write_verified_tables,
)
from exceltrust.transformations.long_format import (
    DEFAULT_LONG_CELL_BUDGET,
    ProvenanceReshaper,
)


@dataclass(frozen=True)
class LongFormatArtifact:
    path: Path
    sha256: str
    size_bytes: int
    merged_sha256: str
    rows: int
    columns: int
    summary: dict[str, int | str]


class LongFormatProcessor:
    def __init__(self, *, max_cells: int = DEFAULT_LONG_CELL_BUDGET) -> None:
        self.reshaper = ProvenanceReshaper(max_cells=max_cells)
        self.max_cells = max_cells

    _write_and_verify = staticmethod(write_verified_tables)

    def reshape(
        self,
        workspace: TemporaryWorkspace,
        merged: BatchMergeArtifact,
        *,
        id_columns: Sequence[str],
        value_columns: Sequence[str],
        variable_name: str = "variable",
        value_name: str = "value",
        output_name: str = "long.xlsx",
    ) -> LongFormatArtifact:
        if not isinstance(output_name, str) or Path(output_name).suffix.lower() != ".xlsx":
            raise TransformationError("Long-format output must be XLSX.")
        validate_filename(output_name)
        source = verify_merged_artifact(workspace, merged)
        destination = workspace.file_path("staging", output_name)
        if destination.exists():
            raise TransformationError("Long-format output already exists.")
        if merged.columns * (merged.rows + 1) > self.max_cells:
            raise TransformationError("Long-format input budget exceeded.")
        columns, records = read_merged_artifact(source, merged)
        verify_merged_artifact(workspace, merged)

        result = self.reshaper.reshape(
            columns, records,
            id_columns=id_columns,
            value_columns=value_columns,
            variable_name=variable_name,
            value_name=value_name,
        )
        tables = {
            "long": (result.columns, result.records),
            "summary": (("metric", "value"), list(result.summary.items())),
            "column_roles": (("source_column", "role"), result.column_roles),
        }

        with tempfile.NamedTemporaryFile(
            suffix=".xlsx",
            prefix=".long_",
            dir=workspace.directory("staging"),
            delete=False,
        ) as temporary:
            temp_path = Path(temporary.name)
        try:
            self._write_and_verify(temp_path, tables)
            checksum = sha256_file(temp_path)
            verify_merged_artifact(workspace, merged)
            destination = workspace.file_path("staging", output_name)
            receipt = AtomicPublisher().publish(temp_path, destination, checksum)
            return LongFormatArtifact(
                receipt.destination, receipt.sha256, receipt.size_bytes,
                merged.sha256, len(result.records), len(result.columns), dict(result.summary),
            )
        finally:
            temp_path.unlink(missing_ok=True)
