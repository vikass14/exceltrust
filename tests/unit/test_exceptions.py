"""Tests for the ExcelTrust exception hierarchy."""

import pytest

from exceltrust.exceptions import (
    ExcelTrustError,
    ConfigurationError,
    AuthenticationError,
    ConnectorError,
    DownloadError,
    UploadError,
    FileIntegrityError,
    WorkbookError,
    WorkbookProcessingError,
    EngineError,
    EngineUnavailableError,
    ValidationError,
    DataLossError,
    GovernanceError,
    AuditError,
    PipelineError,
)


@pytest.mark.parametrize(
    "exception_class",
    [
        ConfigurationError,
        AuthenticationError,
        ConnectorError,
        DownloadError,
        UploadError,
        FileIntegrityError,
        WorkbookError,
        WorkbookProcessingError,
        EngineError,
        EngineUnavailableError,
        ValidationError,
        DataLossError,
        GovernanceError,
        AuditError,
        PipelineError,
    ],
)
def test_all_errors_inherit_from_base(exception_class):
    assert issubclass(exception_class, ExcelTrustError)


def test_download_error_hierarchy():
    assert issubclass(DownloadError, ConnectorError)


def test_upload_error_hierarchy():
    assert issubclass(UploadError, ConnectorError)


def test_engine_error_hierarchy():
    assert issubclass(EngineUnavailableError, EngineError)


def test_data_loss_error_hierarchy():
    assert issubclass(DataLossError, ValidationError)


def test_audit_error_hierarchy():
    assert issubclass(AuditError, GovernanceError)


def test_exception_message():
    with pytest.raises(
        FileIntegrityError,
        match="Checksum mismatch",
    ):
        raise FileIntegrityError("Checksum mismatch")


def test_base_exception_catches_specific_error():
    with pytest.raises(ExcelTrustError):
        raise DataLossError("Unexpected data loss")
