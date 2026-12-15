"""Core data models for the ExcelTrust framework."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    AwareDatetime,
    computed_field,
    model_validator,
)


# ============================================================
# COMMON UTILITIES
# ============================================================


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def generate_id() -> str:
    """Generate a unique identifier."""
    return str(uuid4())


# ============================================================
# ENUMERATIONS
# ============================================================


class SourceType(str, Enum):
    LOCAL = "local"
    SHAREPOINT = "sharepoint"
    ONEDRIVE = "onedrive"


class EngineType(str, Enum):
    AUTO = "auto"
    OPENPYXL = "openpyxl"
    PANDAS = "pandas"
    XLWINGS = "xlwings"
    SPIRE = "spire"


class ProcessingStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    QUARANTINED = "quarantined"
    PARTIAL = "partial"


class ValidationStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    WARNING = "warning"
    SKIPPED = "skipped"


class Severity(str, Enum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class TransformationType(str, Enum):
    VALUES_ONLY = "values_only"
    CLEANING = "cleaning"
    STANDARDISATION = "standardisation"
    HARMONISATION = "harmonisation"
    UNHIDE_SHEETS = "unhide_sheets"
    UNHIDE_ROWS = "unhide_rows"
    UNHIDE_COLUMNS = "unhide_columns"
    REMOVE_FREEZE_PANES = "remove_freeze_panes"
    RECALCULATE = "recalculate"


# ============================================================
# BASE MODEL
# ============================================================


class ExcelTrustModel(BaseModel):
    """Shared configuration for framework models."""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        str_strip_whitespace=True,
    )


# ============================================================
# FILE METADATA
# ============================================================


class FileMetadata(ExcelTrustModel):
    """Metadata describing a source or destination file."""

    file_id: str = Field(default_factory=generate_id)
    name: str = Field(min_length=1)
    extension: str
    size_bytes: int = Field(ge=0)

    source_type: SourceType

    source_path: str | None = None
    local_path: Path | None = None

    remote_item_id: str | None = None
    drive_id: str | None = None
    site_id: str | None = None

    etag: str | None = None
    version: str | None = None

    sha256: str | None = Field(
        default=None,
        pattern=r"^[a-fA-F0-9]{64}$",
    )

    created_at: AwareDatetime | None = None
    modified_at: AwareDatetime | None = None

    discovered_at: AwareDatetime = Field(
        default_factory=utc_now
    )

    metadata: dict[str, Any] = Field(
        default_factory=dict
    )

    @computed_field
    @property
    def size_mb(self) -> float:
        return round(self.size_bytes / (1024 ** 2), 4)


# ============================================================
# WORKSHEET PROFILING
# ============================================================


class WorksheetProfile(ExcelTrustModel):
    """Structural characteristics of an Excel worksheet."""

    name: str = Field(min_length=1)

    max_row: int = Field(default=0, ge=0)
    max_column: int = Field(default=0, ge=0)

    populated_cells: int = Field(default=0, ge=0)
    formula_cells: int = Field(default=0, ge=0)
    error_cells: int = Field(default=0, ge=0)

    merged_ranges: int = Field(default=0, ge=0)

    hidden_rows: int = Field(default=0, ge=0)
    hidden_columns: int = Field(default=0, ge=0)

    is_hidden: bool = False
    is_protected: bool = False

    has_freeze_panes: bool = False
    has_external_references: bool = False

    @model_validator(mode="after")
    def validate_cell_counts(self):
        if self.formula_cells > self.populated_cells:
            raise ValueError(
                "Formula count exceeds populated cell count."
            )

        if self.error_cells > self.populated_cells:
            raise ValueError(
                "Error count exceeds populated cell count."
            )

        return self


# ============================================================
# WORKBOOK PROFILING
# ============================================================


class WorkbookProfile(ExcelTrustModel):
    """Structural and functional characteristics of a workbook."""

    profile_id: str = Field(default_factory=generate_id)

    file: FileMetadata

    worksheets: list[WorksheetProfile] = Field(
        default_factory=list
    )

    has_macros: bool = False
    has_external_links: bool = False
    is_workbook_protected: bool = False

    profiling_engine: str | None = None

    profiled_at: AwareDatetime = Field(
        default_factory=utc_now
    )

    warnings: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def total_sheets(self) -> int:
        return len(self.worksheets)

    @computed_field
    @property
    def total_formula_cells(self) -> int:
        return sum(
            sheet.formula_cells
            for sheet in self.worksheets
        )

    @computed_field
    @property
    def total_populated_cells(self) -> int:
        return sum(
            sheet.populated_cells
            for sheet in self.worksheets
        )

    @computed_field
    @property
    def total_protected_sheets(self) -> int:
        return sum(
            sheet.is_protected
            for sheet in self.worksheets
        )

    @computed_field
    @property
    def total_hidden_sheets(self) -> int:
        return sum(
            sheet.is_hidden
            for sheet in self.worksheets
        )


# ============================================================
# VALIDATION
# ============================================================


class ValidationResult(ExcelTrustModel):
    """Result of an individual validation check."""

    validation_id: str = Field(
        default_factory=generate_id
    )

    check_name: str = Field(min_length=1)
    status: ValidationStatus

    severity: Severity = Severity.INFO

    message: str = ""

    expected: Any = None
    observed: Any = None

    sheet_name: str | None = None
    column_name: str | None = None

    checked_at: AwareDatetime = Field(
        default_factory=utc_now
    )

    details: dict[str, Any] = Field(
        default_factory=dict
    )


# ============================================================
# TRANSFORMATION RECORD
# ============================================================


class TransformationRecord(ExcelTrustModel):
    """Record of an individual data transformation."""

    transformation_id: str = Field(
        default_factory=generate_id
    )

    transformation_type: TransformationType

    engine: EngineType

    status: ProcessingStatus

    sheet_name: str | None = None

    affected_cells: int | None = Field(
        default=None,
        ge=0,
    )

    started_at: AwareDatetime = Field(
        default_factory=utc_now
    )

    completed_at: AwareDatetime | None = None

    parameters: dict[str, Any] = Field(
        default_factory=dict
    )

    warnings: list[str] = Field(default_factory=list)

    error_message: str | None = None

    @computed_field
    @property
    def duration_seconds(self) -> float | None:
        if self.completed_at is None:
            return None

        return (
            self.completed_at - self.started_at
        ).total_seconds()

    @model_validator(mode="after")
    def validate_timestamps(self):
        if (
            self.completed_at is not None
            and self.completed_at < self.started_at
        ):
            raise ValueError(
                "Completion time precedes start time."
            )

        return self


# ============================================================
# AUDIT EVENT
# ============================================================


class AuditEvent(ExcelTrustModel):
    """Machine-readable audit event."""

    event_id: str = Field(default_factory=generate_id)

    run_id: str

    timestamp: AwareDatetime = Field(
        default_factory=utc_now
    )

    event_type: str = Field(min_length=1)

    severity: Severity = Severity.INFO

    component: str

    message: str

    file_id: str | None = None
    sheet_name: str | None = None

    details: dict[str, Any] = Field(
        default_factory=dict
    )

    previous_hash: str | None = None
    event_hash: str | None = None


# ============================================================
# LINEAGE
# ============================================================


class LineageRecord(ExcelTrustModel):
    """Relationship between source and derived data."""

    lineage_id: str = Field(
        default_factory=generate_id
    )

    run_id: str

    source_file_id: str
    destination_file_id: str

    source_sheet: str | None = None
    destination_sheet: str | None = None

    source_column: str | None = None
    destination_column: str | None = None

    transformation_ids: list[str] = Field(
        default_factory=list
    )

    relationship: str = "wasDerivedFrom"

    created_at: AwareDatetime = Field(
        default_factory=utc_now
    )


# ============================================================
# PROVENANCE
# ============================================================


class ProvenanceRecord(ExcelTrustModel):
    """Processing history of a derived data asset."""

    provenance_id: str = Field(
        default_factory=generate_id
    )

    run_id: str

    source: FileMetadata
    destination: FileMetadata | None = None

    engine: EngineType

    software_versions: dict[str, str] = Field(
        default_factory=dict
    )

    transformations: list[TransformationRecord] = Field(
        default_factory=list
    )

    validation_results: list[ValidationResult] = Field(
        default_factory=list
    )

    configuration_hash: str | None = None

    created_at: AwareDatetime = Field(
        default_factory=utc_now
    )


# ============================================================
# PROCESSING RESULT
# ============================================================


class ProcessingResult(ExcelTrustModel):
    """Complete processing outcome for one source file."""

    result_id: str = Field(
        default_factory=generate_id
    )

    run_id: str

    source: FileMetadata
    destination: FileMetadata | None = None

    engine: EngineType | None = None

    status: ProcessingStatus = ProcessingStatus.PENDING

    started_at: AwareDatetime = Field(
        default_factory=utc_now
    )

    completed_at: AwareDatetime | None = None

    before_profile: WorkbookProfile | None = None
    after_profile: WorkbookProfile | None = None

    transformations: list[TransformationRecord] = Field(
        default_factory=list
    )

    validation_results: list[ValidationResult] = Field(
        default_factory=list
    )

    provenance_id: str | None = None

    lineage_ids: list[str] = Field(default_factory=list)

    warnings: list[str] = Field(default_factory=list)

    error_type: str | None = None
    error_message: str | None = None

    @computed_field
    @property
    def duration_seconds(self) -> float | None:
        if self.completed_at is None:
            return None

        return (
            self.completed_at - self.started_at
        ).total_seconds()

    @computed_field
    @property
    def failed_validations(self) -> int:
        return sum(
            result.status == ValidationStatus.FAILED
            for result in self.validation_results
        )

    @model_validator(mode="after")
    def validate_result(self):
        if (
            self.completed_at is not None
            and self.completed_at < self.started_at
        ):
            raise ValueError(
                "Completion time precedes start time."
            )

        if self.status == ProcessingStatus.SUCCESS:
            if self.destination is None:
                raise ValueError(
                    "Successful processing requires a destination."
                )

            if self.completed_at is None:
                raise ValueError(
                    "Successful processing requires a completion time."
                )

            if self.failed_validations:
                raise ValueError(
                    "Successful processing cannot contain "
                    "failed validation checks."
                )

        return self


# ============================================================
# PIPELINE RUN SUMMARY
# ============================================================


class RunSummary(ExcelTrustModel):
    """Summary of an entire pipeline execution."""

    run_id: str = Field(default_factory=generate_id)

    started_at: AwareDatetime = Field(
        default_factory=utc_now
    )

    completed_at: AwareDatetime | None = None

    results: list[ProcessingResult] = Field(
        default_factory=list
    )

    warnings: list[str] = Field(default_factory=list)

    @computed_field
    @property
    def total_files(self) -> int:
        return len(self.results)

    @computed_field
    @property
    def successful_files(self) -> int:
        return sum(
            result.status == ProcessingStatus.SUCCESS
            for result in self.results
        )

    @computed_field
    @property
    def failed_files(self) -> int:
        return sum(
            result.status == ProcessingStatus.FAILED
            for result in self.results
        )

    @computed_field
    @property
    def skipped_files(self) -> int:
        return sum(
            result.status == ProcessingStatus.SKIPPED
            for result in self.results
        )

    @computed_field
    @property
    def quarantined_files(self) -> int:
        return sum(
            result.status == ProcessingStatus.QUARANTINED
            for result in self.results
        )

    @computed_field
    @property
    def partial_files(self) -> int:
        return sum(
            result.status == ProcessingStatus.PARTIAL
            for result in self.results
        )

    @computed_field
    @property
    def success_rate(self) -> float:
        if self.total_files == 0:
            return 0.0

        return round(
            self.successful_files / self.total_files * 100,
            2,
        )

    @computed_field
    @property
    def duration_seconds(self) -> float | None:
        if self.completed_at is None:
            return None

        return (
            self.completed_at - self.started_at
        ).total_seconds()

    @model_validator(mode="after")
    def validate_run(self):
        if (
            self.completed_at is not None
            and self.completed_at < self.started_at
        ):
            raise ValueError(
                "Completion time precedes start time."
            )

        if any(
            result.run_id != self.run_id
            for result in self.results
        ):
            raise ValueError(
                "Processing results must belong to this run."
            )

        return self
