"""Custom exception hierarchy for ExcelTrust."""

from __future__ import annotations


class ExcelTrustError(Exception):
    """Base exception for all ExcelTrust errors."""


class ConfigurationError(ExcelTrustError):
    """Invalid or incomplete pipeline configuration."""


class AuthenticationError(ExcelTrustError):
    """Authentication or token acquisition failure."""


class AuthorizationError(ExcelTrustError):
    """Insufficient permissions to access a resource."""


class ConnectorError(ExcelTrustError):
    """Failure while communicating with a data source."""


class FileDiscoveryError(ConnectorError):
    """Failure while discovering source files."""


class DownloadError(ConnectorError):
    """Failure while downloading a source file."""


class UploadError(ConnectorError):
    """Failure while uploading an output file."""


class SourceChangedError(ConnectorError):
    """Source file changed during processing."""


class FileIntegrityError(ExcelTrustError):
    """File integrity or checksum verification failure."""


class UnsupportedFileError(ExcelTrustError):
    """Unsupported file type or workbook format."""


class WorkbookError(ExcelTrustError):
    """Base exception for workbook-related failures."""


class WorkbookProfilingError(WorkbookError):
    """Failure while inspecting workbook characteristics."""


class WorkbookProcessingError(WorkbookError):
    """Failure during workbook processing."""


class ProtectedWorkbookError(WorkbookError):
    """Workbook or worksheet protection prevents processing."""


class EngineError(WorkbookError):
    """Base exception for processing-engine failures."""


class EngineUnavailableError(EngineError):
    """Requested processing engine is unavailable."""


class EngineSelectionError(EngineError):
    """No suitable processing engine could be selected."""


class TransformationError(ExcelTrustError):
    """Failure during a data transformation."""


class ValidationError(ExcelTrustError):
    """Base exception for data validation failures."""


class SchemaValidationError(ValidationError):
    """Dataset does not satisfy its expected schema."""


class FormulaValidationError(ValidationError):
    """Formula conversion or verification failure."""


class DataLossError(ValidationError):
    """Unexpected data loss detected during processing."""


class ConsistencyError(ValidationError):
    """Data consistency requirements were not satisfied."""


class GovernanceError(ExcelTrustError):
    """Base exception for data governance failures."""


class AuditError(GovernanceError):
    """Failure while recording an audit event."""


class ProvenanceError(GovernanceError):
    """Failure while recording data provenance."""


class LineageError(GovernanceError):
    """Failure while recording data lineage."""


class SecurityError(GovernanceError):
    """Security policy violation."""


class RetentionError(GovernanceError):
    """Failure while applying data retention policies."""


class CheckpointError(ExcelTrustError):
    """Failure while managing pipeline checkpoints."""


class RecoveryError(ExcelTrustError):
    """Failure while recovering interrupted processing."""


class ReportingError(ExcelTrustError):
    """Failure while generating processing reports."""


class PipelineError(ExcelTrustError):
    """Pipeline execution failure."""
class RemotePublicationUncertainError(UploadError):
    """Remote publication may have occurred but is unconfirmed."""


class RemoteVerificationError(UploadError):
    """Remote output failed post-publication verification."""


class UnsafeRemoteURLError(ConnectorError):
    """Remote URL failed security validation."""


class RemoteIdentityError(ConnectorError):
    """Remote item identity differs from expected metadata."""


class RemoteFolderCreationUncertainError(ConnectorError):
    """Remote folder creation may have occurred but was not verified."""
