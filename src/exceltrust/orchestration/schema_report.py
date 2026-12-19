"""Stage a verified schema report from the checksum-bound merged workbook."""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path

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
from exceltrust.transformations.schema_profile import (
    COVERAGE_COLUMNS,
    DEFAULT_SCHEMA_CELL_BUDGET,
    SCHEMA_COLUMNS,
    ObservedSchemaProfiler,
)


@dataclass(frozen=True)
class SchemaReportArtifact:
    path: Path
    sha256: str
    size_bytes: int
    merged_sha256: str
    summary: dict[str, int]


class SchemaReportProcessor:
    def __init__(self, *, max_cells: int = DEFAULT_SCHEMA_CELL_BUDGET):
        self.profiler = ObservedSchemaProfiler(max_cells=max_cells)
        self.max_cells = max_cells

    _write_and_verify = staticmethod(write_verified_tables)

    def report(
        self,
        workspace: TemporaryWorkspace,
        merged: BatchMergeArtifact,
        *,
        output_name: str = "schema.xlsx",
    ) -> SchemaReportArtifact:
        if not isinstance(output_name, str) or Path(output_name).suffix.lower() != ".xlsx":
            raise TransformationError("Schema report output must be XLSX.")
        validate_filename(output_name)
        source = verify_merged_artifact(workspace, merged)
        destination = workspace.file_path("staging", output_name)
        if destination.exists():
            raise TransformationError("Schema report output already exists.")
        if merged.columns * (merged.rows + 1) > self.max_cells:
            raise TransformationError("Schema report input budget exceeded.")
        columns, records = read_merged_artifact(source, merged)
        verify_merged_artifact(workspace, merged)
        profile = self.profiler.profile(columns, records)
        tables = {
            "schema": (SCHEMA_COLUMNS, profile.schema),
            "source_coverage": (COVERAGE_COLUMNS, profile.source_coverage),
            "summary": (("metric", "value"), list(profile.summary.items())),
        }
        with tempfile.NamedTemporaryFile(
            suffix=".xlsx", prefix=".schema_", dir=workspace.directory("staging"), delete=False
        ) as temporary:
            temp_path = Path(temporary.name)
        try:
            self._write_and_verify(temp_path, tables)
            checksum = sha256_file(temp_path)
            verify_merged_artifact(workspace, merged)
            destination = workspace.file_path("staging", output_name)
            receipt = AtomicPublisher().publish(temp_path, destination, checksum)
            return SchemaReportArtifact(
                receipt.destination, receipt.sha256, receipt.size_bytes,
                merged.sha256, dict(profile.summary),
            )
        finally:
            temp_path.unlink(missing_ok=True)
