"""Configuration management for the ExcelTrust framework."""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from pathlib import Path, PurePosixPath

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from exceltrust.exceptions import ConfigurationError
from exceltrust.models import EngineType, SourceType


# ============================================================
# BASE CONFIGURATION
# ============================================================


class BaseConfig(BaseModel):
    """Common configuration behaviour."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
    )


# ============================================================
# ENUMERATIONS
# ============================================================


class ReportFormat(str, Enum):
    CSV = "csv"
    EXCEL = "excel"
    JSON = "json"
    HTML = "html"


class FailurePolicy(str, Enum):
    CONTINUE = "continue"
    STOP = "stop"
    QUARANTINE = "quarantine"


class AuthenticationMode(str, Enum):
    DEVICE_CODE = "device_code"
    CLIENT_CREDENTIALS = "client_credentials"


class LogLevel(str, Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


# ============================================================
# AUTHENTICATION
# ============================================================


class AuthenticationSettings(BaseSettings):
    """Microsoft credentials loaded separately from YAML."""

    model_config = SettingsConfigDict(
        env_prefix="EXCELTRUST_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    tenant_id: str | None = None
    client_id: str | None = None
    client_secret: SecretStr | None = None

    mode: AuthenticationMode = AuthenticationMode.DEVICE_CODE

    def validate_credentials(self) -> None:
        """Validate credentials when cloud access is required."""

        if not self.tenant_id or not self.client_id:
            raise ConfigurationError(
                "Microsoft tenant ID and client ID are required."
            )

        if self.mode == AuthenticationMode.CLIENT_CREDENTIALS:
            if (
                self.client_secret is None
                or not self.client_secret.get_secret_value()
            ):
                raise ConfigurationError(
                    "Client credentials authentication "
                    "requires a client secret."
                )


# ============================================================
# SOURCE CONFIGURATION
# ============================================================


class SourceConfig(BaseConfig):
    """Input data source configuration."""

    type: SourceType = SourceType.LOCAL

    local_path: Path | None = None

    site_hostname: str | None = None
    site_path: str | None = None
    document_library: str | None = None
    folder_path: str | None = None

    drive_id: str | None = None
    folder_item_id: str | None = None

    recursive: bool = False

    extensions: tuple[str, ...] = (
        ".xlsx",
        ".xlsm",
        ".xlsb",
        ".xls",
    )

    exclude_patterns: tuple[str, ...] = (
        "~$*",
        "*_values_only.*",
    )

    @field_validator("extensions")
    @classmethod
    def normalise_extensions(
        cls,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:

        supported = {".xlsx", ".xlsm", ".xlsb", ".xls"}
        normalised = []

        for value in values:
            value = value.strip().lower()

            if not value.startswith("."):
                value = "." + value

            if value not in supported:
                raise ValueError(
                    f"Unsupported Excel extension: {value}"
                )

            normalised.append(value)

        if not normalised:
            raise ValueError(
                "At least one extension is required."
            )

        return tuple(dict.fromkeys(normalised))

    @model_validator(mode="after")
    def validate_source(self):

        if self.type == SourceType.LOCAL:
            if self.local_path is None:
                raise ValueError(
                    "Local source requires local_path."
                )

        elif self.type == SourceType.SHAREPOINT:

            has_ids = bool(
                self.drive_id and self.folder_item_id
            )

            has_path = bool(
                self.site_hostname
                and self.site_path
                and self.document_library
                and self.folder_path is not None
            )

            if not (has_ids or has_path):
                raise ValueError(
                    "SharePoint requires drive and folder IDs "
                    "or complete site and folder information."
                )

        elif self.type == SourceType.ONEDRIVE:

            if not self.drive_id:
                raise ValueError(
                    "OneDrive requires a drive_id."
                )

            if (
                self.folder_item_id is None
                and self.folder_path is None
            ):
                raise ValueError(
                    "OneDrive requires a folder ID or path."
                )

        return self


# ============================================================
# DESTINATION CONFIGURATION
# ============================================================


class DestinationConfig(BaseConfig):
    """Output storage configuration."""

    type: SourceType = SourceType.LOCAL

    local_path: Path | None = None

    drive_id: str | None = None
    folder_item_id: str | None = None

    use_source_folder: bool = False

    timestamped_folder: bool = True

    folder_prefix: str = Field(
        default="EXCELTRUST_OUTPUT",
        min_length=1,
        max_length=80,
    )

    filename_suffix: str = Field(
        default="_values_only",
        min_length=1,
        max_length=50,
    )

    overwrite: bool = False

    @field_validator("folder_prefix", "filename_suffix")
    @classmethod
    def validate_filename_component(cls, value: str) -> str:

        forbidden = '<>:"/\\|?*'

        if (
            any(char in value for char in forbidden)
            or any(ord(char) < 32 for char in value)
            or value in {".", ".."}
            or value.endswith((" ", "."))
            or not value.strip()
        ):
            raise ValueError(
                "Invalid filename or folder component."
            )

        return value

    @model_validator(mode="after")
    def validate_destination(self):

        if self.use_source_folder:
            return self

        if self.type == SourceType.LOCAL:
            if self.local_path is None:
                raise ValueError(
                    "Local destination requires local_path."
                )

        else:
            if not (
                self.drive_id and self.folder_item_id
            ):
                raise ValueError(
                    "Cloud destination requires drive_id "
                    "and folder_item_id."
                )

        return self


# ============================================================
# PROCESSING CONFIGURATION
# ============================================================


class ProcessingConfig(BaseConfig):
    """Workbook processing requirements."""

    engine: EngineType = EngineType.AUTO

    values_only: bool = True

    recalculate_formulas: bool = True

    allow_cached_formula_values: bool = False

    unhide_sheets: bool = True
    unhide_rows: bool = True
    unhide_columns: bool = True

    remove_freeze_panes: bool = True

    preserve_formatting: bool = True

    preserve_macros: bool = False

    fail_on_protected_sheets: bool = True

    allow_external_links: bool = False

    max_workers: int = Field(
        default=1,
        ge=1,
        le=16,
    )

    timeout_seconds: int = Field(
        default=600,
        ge=30,
        le=7200,
    )

    @model_validator(mode="after")
    def validate_engine_requirements(self):

        if (
            self.engine == EngineType.OPENPYXL
            and self.recalculate_formulas
        ):
            raise ValueError(
                "OpenPyXL cannot recalculate Excel formulas."
            )

        if self.engine == EngineType.PANDAS:

            if self.preserve_formatting:
                raise ValueError(
                    "Pandas cannot guarantee workbook "
                    "formatting preservation."
                )

            if self.recalculate_formulas:
                raise ValueError(
                    "Pandas cannot recalculate Excel formulas."
                )

            if self.preserve_macros:
                raise ValueError(
                    "Pandas cannot preserve VBA projects."
                )

        if (
            self.values_only
            and not self.recalculate_formulas
            and not self.allow_cached_formula_values
        ):
            raise ValueError(
                "Values-only processing requires recalculation "
                "or explicit permission to use cached values."
            )

        if (
            self.engine == EngineType.XLWINGS
            and self.max_workers != 1
        ):
            raise ValueError(
                "Native Excel processing requires one worker "
                "in the initial implementation."
            )

        return self


# ============================================================
# VALIDATION CONFIGURATION
# ============================================================


class ValidationConfig(BaseConfig):
    """Data quality and integrity requirements."""

    checksum: bool = True

    verify_source_unchanged: bool = True

    verify_upload: bool = True

    verify_sheet_count: bool = True

    verify_sheet_names: bool = True

    verify_cell_values: bool = True

    verify_formula_removal: bool = True

    verify_data_types: bool = True

    detect_data_loss: bool = True

    verify_formatting: bool = True

    fail_on_excel_errors: bool = True

    fail_on_validation_error: bool = True

    numeric_absolute_tolerance: float = Field(
        default=1e-10,
        ge=0,
        allow_inf_nan=False,
    )

    numeric_relative_tolerance: float = Field(
        default=1e-9,
        ge=0,
        allow_inf_nan=False,
    )


# ============================================================
# GOVERNANCE CONFIGURATION
# ============================================================


class GovernanceConfig(BaseConfig):
    """Audit, provenance and lineage requirements."""

    audit: bool = True

    provenance: bool = True

    lineage: bool = True

    hash_chain_audit: bool = True

    record_software_versions: bool = True

    record_configuration_hash: bool = True

    include_cell_values_in_logs: bool = False

    @model_validator(mode="after")
    def validate_governance(self):

        if self.hash_chain_audit and not self.audit:
            raise ValueError(
                "Hash-chain auditing requires audit logging."
            )

        return self


# ============================================================
# SECURITY CONFIGURATION
# ============================================================


class SecurityConfig(BaseConfig):
    """Security and temporary data retention policies."""

    disable_macros: bool = True

    disable_external_links: bool = True

    cleanup_temporary_files: bool = True

    retain_failed_files: bool = False

    redact_sensitive_logs: bool = True

    max_file_size_mb: int = Field(
        default=250,
        ge=1,
        le=4096,
    )

    max_uncompressed_size_mb: int = Field(
        default=1024,
        ge=1,
        le=16384,
    )

    max_zip_compression_ratio: float = Field(
        default=1000,
        ge=1,
        allow_inf_nan=False,
    )


# ============================================================
# NETWORK CONFIGURATION
# ============================================================


class NetworkConfig(BaseConfig):
    """Network timeout and retry configuration."""

    timeout_seconds: int = Field(
        default=120,
        ge=5,
        le=600,
    )

    max_retries: int = Field(
        default=5,
        ge=0,
        le=10,
    )

    retry_min_seconds: float = Field(
        default=1.0,
        gt=0,
        allow_inf_nan=False,
    )

    retry_max_seconds: float = Field(
        default=60.0,
        gt=0,
        allow_inf_nan=False,
    )

    upload_chunk_size: int = Field(
        default=5 * 1024 * 1024,
        ge=320 * 1024,
        lt=60 * 1024 * 1024,
    )

    @field_validator("upload_chunk_size")
    @classmethod
    def validate_chunk_size(cls, value: int) -> int:

        if value % (320 * 1024) != 0:
            raise ValueError(
                "Upload chunk size must be a multiple "
                "of 320 KiB."
            )

        return value

    @model_validator(mode="after")
    def validate_retry_limits(self):

        if self.retry_min_seconds > self.retry_max_seconds:
            raise ValueError(
                "Minimum retry delay exceeds maximum delay."
            )

        return self


# ============================================================
# ORCHESTRATION CONFIGURATION
# ============================================================


class OrchestrationConfig(BaseConfig):
    """Pipeline execution and recovery policies."""

    failure_policy: FailurePolicy = FailurePolicy.QUARANTINE

    checkpoints: bool = True

    resume_interrupted_runs: bool = True

    skip_duplicate_content: bool = False

    working_directory: Path = Path(".exceltrust")

    @model_validator(mode="after")
    def validate_recovery(self):

        if (
            self.resume_interrupted_runs
            and not self.checkpoints
        ):
            raise ValueError(
                "Recovery requires checkpointing."
            )

        return self


# ============================================================
# REPORTING CONFIGURATION
# ============================================================


class ReportingConfig(BaseConfig):
    """Processing report configuration."""

    formats: tuple[ReportFormat, ...] = (
        ReportFormat.CSV,
        ReportFormat.EXCEL,
        ReportFormat.JSON,
        ReportFormat.HTML,
    )

    include_processing_summary: bool = True

    include_validation_report: bool = True

    include_provenance_report: bool = True

    include_lineage_report: bool = True

    include_error_report: bool = True

    include_audit_trail: bool = True

    log_level: LogLevel = LogLevel.INFO

    @field_validator("formats")
    @classmethod
    def validate_formats(
        cls,
        values: tuple[ReportFormat, ...],
    ) -> tuple[ReportFormat, ...]:

        if not values:
            raise ValueError(
                "At least one report format is required."
            )

        return tuple(dict.fromkeys(values))


# ============================================================
# MAIN PIPELINE CONFIGURATION
# ============================================================


class PipelineConfig(BaseConfig):
    """Complete ExcelTrust pipeline configuration."""

    project_name: str = Field(
        default="ExcelTrust",
        min_length=1,
    )

    configuration_version: str = "1.0"

    source: SourceConfig

    destination: DestinationConfig

    processing: ProcessingConfig = Field(
        default_factory=ProcessingConfig
    )

    validation: ValidationConfig = Field(
        default_factory=ValidationConfig
    )

    governance: GovernanceConfig = Field(
        default_factory=GovernanceConfig
    )

    security: SecurityConfig = Field(
        default_factory=SecurityConfig
    )

    network: NetworkConfig = Field(
        default_factory=NetworkConfig
    )

    orchestration: OrchestrationConfig = Field(
        default_factory=OrchestrationConfig
    )

    reporting: ReportingConfig = Field(
        default_factory=ReportingConfig
    )

    @model_validator(mode="after")
    def validate_pipeline(self):

        if self.destination.use_source_folder:

            if self.source.type != self.destination.type:
                raise ValueError(
                    "Source and destination types must match "
                    "when using the source folder."
                )

            if not self.destination.timestamped_folder:
                raise ValueError(
                    "A timestamped output folder is required "
                    "when using the source folder."
                )

        if self.destination.overwrite:
            raise ValueError(
                "Overwriting existing outputs is disabled "
                "in the initial release."
            )

        if (
            self.source.type == SourceType.LOCAL
            and self.destination.type == SourceType.LOCAL
            and not self.destination.use_source_folder
            and self.source.local_path is not None
            and self.destination.local_path is not None
        ):

            source_path = self.source.local_path.resolve()
            destination_path = (
                self.destination.local_path.resolve()
            )

            if source_path == destination_path:
                raise ValueError(
                    "Source and destination directories "
                    "must be different."
                )

            if (
                self.source.recursive
                and destination_path.is_relative_to(source_path)
            ):
                raise ValueError(
                    "Recursive ingestion cannot use an output "
                    "directory inside the source directory."
                )

        if (
            self.source.recursive
            and self.destination.use_source_folder
        ):
            raise ValueError(
                "Recursive ingestion with same-folder output "
                "is not supported in the initial release."
            )

        if (
            self.processing.allow_external_links
            and self.security.disable_external_links
        ):
            raise ValueError(
                "External-link processing conflicts with "
                "the security configuration."
            )

        if (
            self.processing.values_only
            and not self.validation.verify_formula_removal
        ):
            raise ValueError(
                "Values-only processing requires "
                "formula-removal validation."
            )

        return self

    def configuration_hash(self) -> str:
        """Return a deterministic SHA-256 configuration hash."""

        payload = self.model_dump(mode="json")

        canonical = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )

        return hashlib.sha256(
            canonical.encode("utf-8")
        ).hexdigest()

    def requires_cloud_authentication(self) -> bool:
        """Determine whether Microsoft authentication is needed."""

        return (
            self.source.type != SourceType.LOCAL
            or self.destination.type != SourceType.LOCAL
        )


# ============================================================
# CONFIGURATION LOADING
# ============================================================


def load_config(
    config_path: str | Path,
) -> PipelineConfig:
    """Load and validate a YAML configuration file."""

    path = Path(config_path)

    if not path.is_file():
        raise ConfigurationError(
            f"Configuration file not found: {path}"
        )

    try:

        with path.open(
            "r",
            encoding="utf-8",
        ) as file:

            raw_config = yaml.safe_load(file)

        if not isinstance(raw_config, dict):
            raise ConfigurationError(
                "Configuration must contain a YAML mapping."
            )

        return PipelineConfig.model_validate(raw_config)

    except (
        OSError,
        UnicodeError,
        yaml.YAMLError,
        ValidationError,
    ) as exc:

        raise ConfigurationError(
            f"Invalid configuration file: {path}"
        ) from exc


def load_authentication_settings(
    config: PipelineConfig,
) -> AuthenticationSettings | None:
    """Load credentials only when cloud access is needed."""

    if not config.requires_cloud_authentication():
        return None

    try:
        settings = AuthenticationSettings()

    except ValidationError as exc:
        raise ConfigurationError(
            "Invalid authentication settings."
        ) from exc

    settings.validate_credentials()

    return settings


def save_config(
    config: PipelineConfig,
    output_path: str | Path,
) -> Path:
    """Save configuration without authentication secrets."""

    path = Path(output_path)

    try:

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        payload = config.model_dump(mode="json")

        with path.open(
            "x",
            encoding="utf-8",
        ) as file:

            yaml.safe_dump(
                payload,
                file,
                sort_keys=False,
                allow_unicode=True,
            )

    except OSError as exc:

        raise ConfigurationError(
            f"Unable to save configuration: {path}"
        ) from exc

    return path
