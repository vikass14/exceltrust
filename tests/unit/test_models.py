"""Unit tests for ExcelTrust data models."""

from datetime import timedelta

import pytest
from pydantic import ValidationError

from exceltrust.models import (
    AuditEvent,
    EngineType,
    FileMetadata,
    LineageRecord,
    ProcessingResult,
    ProcessingStatus,
    ProvenanceRecord,
    RunSummary,
    Severity,
    SourceType,
    TransformationRecord,
    TransformationType,
    ValidationResult,
    ValidationStatus,
    WorkbookProfile,
    WorksheetProfile,
    utc_now,
)


@pytest.fixture
def sample_file():
    return FileMetadata(
        name="sample.xlsx",
        extension=".xlsx",
        size_bytes=1048576,
        source_type=SourceType.LOCAL,
    )


def test_file_metadata(sample_file):
    assert sample_file.name == "sample.xlsx"
    assert sample_file.size_mb == 1.0
    assert sample_file.file_id


def test_negative_file_size():
    with pytest.raises(ValidationError):
        FileMetadata(
            name="sample.xlsx",
            extension=".xlsx",
            size_bytes=-100,
            source_type=SourceType.LOCAL,
        )


def test_valid_checksum(sample_file):
    sample_file.sha256 = "a" * 64
    assert len(sample_file.sha256) == 64


def test_invalid_checksum(sample_file):
    with pytest.raises(ValidationError):
        sample_file.sha256 = "invalid"


def test_worksheet_profile():
    sheet = WorksheetProfile(
        name="Sheet1",
        max_row=100,
        max_column=10,
        populated_cells=500,
        formula_cells=100,
    )

    assert sheet.formula_cells == 100


def test_invalid_formula_count():
    with pytest.raises(ValidationError):
        WorksheetProfile(
            name="Sheet1",
            populated_cells=10,
            formula_cells=20,
        )


def test_workbook_profile(sample_file):
    profile = WorkbookProfile(
        file=sample_file,
        worksheets=[
            WorksheetProfile(
                name="Sheet1",
                populated_cells=100,
                formula_cells=10,
            ),
            WorksheetProfile(
                name="Sheet2",
                populated_cells=200,
                formula_cells=20,
                is_hidden=True,
            ),
        ],
    )

    assert profile.total_sheets == 2
    assert profile.total_formula_cells == 30
    assert profile.total_populated_cells == 300
    assert profile.total_hidden_sheets == 1


def test_validation_result():
    result = ValidationResult(
        check_name="formula_check",
        status=ValidationStatus.PASSED,
        expected=0,
        observed=0,
    )

    assert result.status == ValidationStatus.PASSED


def test_transformation_duration():
    start = utc_now()

    result = TransformationRecord(
        transformation_type=TransformationType.VALUES_ONLY,
        engine=EngineType.XLWINGS,
        status=ProcessingStatus.SUCCESS,
        started_at=start,
        completed_at=start + timedelta(seconds=5),
    )

    assert result.duration_seconds == 5


def test_invalid_transformation_timestamps():
    start = utc_now()

    with pytest.raises(ValidationError):
        TransformationRecord(
            transformation_type=TransformationType.VALUES_ONLY,
            engine=EngineType.XLWINGS,
            status=ProcessingStatus.SUCCESS,
            started_at=start,
            completed_at=start - timedelta(seconds=5),
        )


def test_audit_event():
    event = AuditEvent(
        run_id="run-001",
        event_type="FILE_DISCOVERED",
        component="local_connector",
        severity=Severity.INFO,
        message="Source file discovered",
    )

    assert event.event_id
    assert event.timestamp.tzinfo is not None


def test_lineage_record():
    lineage = LineageRecord(
        run_id="run-001",
        source_file_id="source-001",
        destination_file_id="destination-001",
    )

    assert lineage.relationship == "wasDerivedFrom"


def test_provenance_record(sample_file):
    record = ProvenanceRecord(
        run_id="run-001",
        source=sample_file,
        engine=EngineType.OPENPYXL,
    )

    assert record.provenance_id


def test_processing_result(sample_file):
    result = ProcessingResult(
        run_id="run-001",
        source=sample_file,
    )

    assert result.status == ProcessingStatus.PENDING


def test_success_requires_destination(sample_file):
    with pytest.raises(ValidationError):
        ProcessingResult(
            run_id="run-001",
            source=sample_file,
            status=ProcessingStatus.SUCCESS,
            completed_at=utc_now(),
        )


def test_success_rejects_failed_validation(sample_file):
    with pytest.raises(ValidationError):
        ProcessingResult(
            run_id="run-001",
            source=sample_file,
            destination=sample_file.model_copy(
                update={"file_id": "output-001"}
            ),
            status=ProcessingStatus.SUCCESS,
            completed_at=utc_now(),
            validation_results=[
                ValidationResult(
                    check_name="integrity",
                    status=ValidationStatus.FAILED,
                )
            ],
        )


def test_run_summary(sample_file):
    run = RunSummary(
        run_id="run-001",
        results=[
            ProcessingResult(
                run_id="run-001",
                source=sample_file,
                status=ProcessingStatus.FAILED,
            ),
            ProcessingResult(
                run_id="run-001",
                source=sample_file,
                status=ProcessingStatus.SKIPPED,
            ),
        ],
    )

    assert run.total_files == 2
    assert run.failed_files == 1
    assert run.skipped_files == 1
    assert run.success_rate == 0


def test_empty_run_summary():
    run = RunSummary()

    assert run.total_files == 0
    assert run.success_rate == 0


def test_model_json_serialisation(sample_file):
    output = sample_file.model_dump_json()

    assert "sample.xlsx" in output


def test_unknown_fields_rejected():
    with pytest.raises(ValidationError):
        WorksheetProfile(
            name="Sheet1",
            unknown_parameter=True,
        )
