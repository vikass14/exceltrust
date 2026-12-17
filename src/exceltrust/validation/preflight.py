
"""Read-only cloud configuration and operational preflight."""

from __future__ import annotations

import re
import shutil

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from exceltrust.config import (
    PipelineConfig,
    load_authentication_settings,
)

from exceltrust.connectors.factory import create_connector

from exceltrust.models import (
    EngineType,
    SourceType,
)

from exceltrust.governance.security import validate_filename


MIB = 1024 * 1024

SUPPORTED_CLOUD_TYPES = {
    SourceType.SHAREPOINT,
    SourceType.ONEDRIVE,
}

SUPPORTED_ENGINES = {
    EngineType.AUTO,
    EngineType.OPENPYXL,
}


# ============================================================
# PREFLIGHT RESULT MODELS
# ============================================================

@dataclass(frozen=True)
class PreflightCheck:

    name: str
    status: str
    message: str


@dataclass
class PreflightResult:

    configuration_hash: str

    checked_at: str = field(
        default_factory=lambda: (
            datetime.now(timezone.utc).isoformat()
        )
    )

    checks: list[PreflightCheck] = field(
        default_factory=list
    )

    discovered_files: int = 0
    total_source_bytes: int = 0
    largest_source_bytes: int = 0

    remote_checked: bool = False

    write_permission_verified: bool = False

    @property
    def passed(self) -> bool:

        return bool(self.checks) and not any(
            check.status == "failed"
            for check in self.checks
        )

    def add(
        self,
        name: str,
        status: str,
        message: str,
    ) -> None:

        self.checks.append(
            PreflightCheck(
                name=name,
                status=status,
                message=message,
            )
        )

    def require(
        self,
        name: str,
        condition: bool,
        success: str,
        failure: str,
    ) -> None:

        self.add(
            name,
            "passed" if condition else "failed",
            success if condition else failure,
        )

    def to_dict(self) -> dict:

        payload = asdict(self)

        payload["passed"] = self.passed

        payload["failed_checks"] = sum(
            check.status == "failed"
            for check in self.checks
        )

        payload["warnings"] = sum(
            check.status == "warning"
            for check in self.checks
        )

        return payload


# ============================================================
# CLOUD PREFLIGHT VALIDATOR
# ============================================================

class CloudPreflightValidator:

    def __init__(
        self,
        config: PipelineConfig,
        connector_factory: Callable = create_connector,
        minimum_free_mb: int = 512,
    ):

        if minimum_free_mb <= 0:
            raise ValueError(
                "Minimum free space must be positive."
            )

        self.config = config
        self.connector_factory = connector_factory
        self.minimum_free_mb = minimum_free_mb

    @staticmethod
    def _valid_identifier(value) -> bool:

        return (
            isinstance(value, str)
            and bool(value)
            and value == value.strip()
            and not any(
                ord(character) < 32
                or ord(character) == 127
                for character in value
            )
        )

    @staticmethod
    def _valid_sharepoint_hostname(
        hostname: str | None,
    ) -> bool:

        if not hostname:
            return False

        return bool(
            re.fullmatch(
                r"[a-zA-Z0-9]"
                r"[a-zA-Z0-9-]{0,62}"
                r"\.sharepoint\.com",
                hostname,
                flags=re.IGNORECASE,
            )
        )

    @staticmethod
    def _valid_folder_path(
        value: str | None,
    ) -> bool:

        if value is None:
            return False

        if value == "":
            return True

        if (
            "\\" in value
            or any(
                ord(character) < 32
                or ord(character) == 127
                for character in value
            )
        ):
            return False

        parts = value.strip("/").split("/")

        return all(
            part
            and part not in {".", ".."}
            and part == part.strip()
            for part in parts
        )

    def _check_storage(
        self,
        result: PreflightResult,
    ) -> None:

        source = self.config.source
        destination = self.config.destination

        result.require(
            "cloud_storage_type",
            source.type in SUPPORTED_CLOUD_TYPES,
            "Supported cloud storage provider.",
            "Cloud preflight requires SharePoint or OneDrive.",
        )

        result.require(
            "storage_compatibility",
            source.type == destination.type,
            "Source and destination providers match.",
            "Mixed storage providers are unsupported.",
        )

        result.require(
            "recursive_discovery",
            not source.recursive,
            "Direct-folder discovery enabled.",
            "Recursive cloud discovery is unsupported.",
        )

        result.require(
            "timestamped_output",
            destination.timestamped_folder,
            "Timestamped output folders enabled.",
            "Timestamped output folders are required.",
        )

        result.require(
            "overwrite_protection",
            not destination.overwrite,
            "Existing outputs are protected.",
            "Overwriting existing outputs is prohibited.",
        )

        try:

            validate_filename(
                destination.folder_prefix
            )

            validate_filename(
                "workbook"
                + destination.filename_suffix
                + ".xlsx"
            )

            result.add(
                "output_naming",
                "passed",
                "Output naming configuration is valid.",
            )

        except Exception:

            result.add(
                "output_naming",
                "failed",
                "Invalid output filename configuration.",
            )

    def _check_source_location(
        self,
        result: PreflightResult,
    ) -> None:

        source = self.config.source

        if source.type == SourceType.SHAREPOINT:

            has_ids = (
                self._valid_identifier(source.drive_id)
                and self._valid_identifier(
                    source.folder_item_id
                )
            )

            has_path = (
                self._valid_sharepoint_hostname(
                    source.site_hostname
                )
                and self._valid_folder_path(
                    source.site_path
                )
                and self._valid_identifier(
                    source.document_library
                )
                and self._valid_folder_path(
                    source.folder_path
                )
            )

            # Require one unambiguous addressing method.

            ids_supplied = (
                source.drive_id is not None
                or source.folder_item_id is not None
            )

            paths_supplied = any(
                value is not None
                for value in (
                    source.site_hostname,
                    source.site_path,
                    source.document_library,
                    source.folder_path,
                )
            )

            valid = (
                has_ids and not paths_supplied
            ) or (
                has_path and not ids_supplied
            )

            result.require(
                "sharepoint_source_location",
                valid,
                "SharePoint addressing is valid.",
                "Provide complete IDs or complete "
                "SharePoint path information, not both.",
            )

        elif source.type == SourceType.ONEDRIVE:

            valid_drive = self._valid_identifier(
                source.drive_id
            )

            valid_folder_id = (
                self._valid_identifier(
                    source.folder_item_id
                )
                and source.folder_path is None
            )

            valid_folder_path = (
                source.folder_item_id is None
                and self._valid_folder_path(
                    source.folder_path
                )
            )

            result.require(
                "onedrive_source_location",
                valid_drive and (
                    valid_folder_id or valid_folder_path
                ),
                "OneDrive addressing is valid.",
                "Provide a drive ID and exactly one "
                "folder addressing method.",
            )

        result.require(
            "cloud_source_no_local_path",
            source.local_path is None,
            "No conflicting local source path.",
            "Remove local_path from cloud source.",
        )

    def _check_destination_location(
        self,
        result: PreflightResult,
    ) -> None:

        destination = self.config.destination

        if destination.use_source_folder:

            valid = (
                destination.drive_id is None
                and destination.folder_item_id is None
            )

        else:

            valid = (
                self._valid_identifier(
                    destination.drive_id
                )
                and self._valid_identifier(
                    destination.folder_item_id
                )
            )

        result.require(
            "destination_location",
            valid and destination.local_path is None,
            "Destination addressing is valid.",
            "Destination addressing is incomplete "
            "or ambiguous.",
        )

    def _check_processing(
        self,
        result: PreflightResult,
    ) -> None:

        processing = self.config.processing

        result.require(
            "processing_engine",
            processing.engine in SUPPORTED_ENGINES,
            "Supported processing engine selected.",
            "Only AUTO and OPENPYXL are currently supported.",
        )

        result.require(
            "workbook_extensions",
            set(self.config.source.extensions)
            == {".xlsx"},
            "Supported workbook format selected.",
            "Current cloud processing supports .xlsx only.",
        )

        result.require(
            "values_only_processing",
            processing.values_only,
            "Values-only processing enabled.",
            "Current pipeline requires values-only processing.",
        )

        result.require(
            "formula_recalculation",
            not processing.recalculate_formulas,
            "No unsupported recalculation requested.",
            "OpenPyXL cannot recalculate Excel formulas.",
        )

        result.require(
            "cached_formula_policy",
            processing.allow_cached_formula_values,
            "Cached formula values explicitly permitted.",
            "Explicit cached-value permission is required.",
        )

        result.require(
            "worker_count",
            processing.max_workers == 1,
            "Single-worker processing enabled.",
            "Parallel cloud processing is not supported yet.",
        )

        result.require(
            "macro_policy",
            not processing.preserve_macros,
            "Macro preservation disabled.",
            "Macro preservation is unsupported.",
        )

        result.require(
            "external_link_policy",
            not processing.allow_external_links,
            "External-link processing disabled.",
            "External-link processing is prohibited.",
        )

        result.require(
            "protected_sheet_policy",
            processing.fail_on_protected_sheets,
            "Protected workbooks fail safely.",
            "Protected-sheet failure policy is required.",
        )

        if processing.allow_cached_formula_values:

            result.add(
                "formula_cache_freshness",
                "warning",
                "Cached formula values may be stale. "
                "Preflight cannot establish freshness.",
            )

    def _check_validation(
        self,
        result: PreflightResult,
    ) -> None:

        validation = self.config.validation

        required = (
            "checksum",
            "verify_source_unchanged",
            "verify_upload",
            "verify_sheet_count",
            "verify_sheet_names",
            "verify_cell_values",
            "verify_formula_removal",
            "verify_data_types",
            "detect_data_loss",
            "fail_on_excel_errors",
            "fail_on_validation_error",
        )

        for name in required:

            result.require(
                f"validation_{name}",
                bool(getattr(validation, name)),
                f"{name} enabled.",
                f"{name} must be enabled.",
            )

    def _check_security(
        self,
        result: PreflightResult,
    ) -> None:

        security = self.config.security

        required = (
            "disable_macros",
            "disable_external_links",
            "cleanup_temporary_files",
            "redact_sensitive_logs",
        )

        for name in required:

            result.require(
                f"security_{name}",
                bool(getattr(security, name)),
                f"{name} enabled.",
                f"{name} must be enabled.",
            )

        result.require(
            "failed_file_retention",
            not security.retain_failed_files,
            "Failed temporary files will not be retained.",
            "Cloud preflight requires failed-file cleanup.",
        )

    def _check_governance(
        self,
        result: PreflightResult,
    ) -> None:

        governance = self.config.governance

        required = (
            "audit",
            "hash_chain_audit",
            "provenance",
            "lineage",
            "record_configuration_hash",
        )

        for name in required:

            result.require(
                f"governance_{name}",
                bool(getattr(governance, name)),
                f"{name} enabled.",
                f"{name} must be enabled.",
            )

        result.require(
            "sensitive_cell_logging",
            not governance.include_cell_values_in_logs,
            "Cell values excluded from governance logs.",
            "Sensitive cell-value logging is prohibited.",
        )

        result.require(
            "checkpointing",
            self.config.orchestration.checkpoints,
            "Checkpointing enabled.",
            "Cloud processing requires checkpointing.",
        )

    def _check_authentication(
        self,
        result: PreflightResult,
    ) -> None:

        try:

            settings = load_authentication_settings(
                self.config
            )

            if settings is None:
                raise ValueError(
                    "Missing authentication settings."
                )

            result.add(
                "authentication_configuration",
                "passed",
                "Required authentication settings are present.",
            )

        except Exception:

            result.add(
                "authentication_configuration",
                "failed",
                "Authentication settings are missing "
                "or invalid.",
            )

    def _check_workspace(
        self,
        result: PreflightResult,
        largest_file_bytes: int = 0,
    ) -> None:

        try:

            configured = Path(
                self.config.orchestration.working_directory
            ).absolute()

            candidate = configured

            # Reject symbolic links in the configured
            # workspace and its ancestor directories.

            for path in (
                configured,
                *configured.parents,
            ):

                if path.is_symlink():

                    result.add(
                        "workspace_path",
                        "failed",
                        "Workspace contains a symbolic link.",
                    )

                    return

            # Inspect the nearest existing directory.
            # Preflight does not create workspace folders.

            while not candidate.exists():

                parent = candidate.parent

                if parent == candidate:
                    break

                candidate = parent

            if not candidate.is_dir():

                result.add(
                    "workspace_path",
                    "failed",
                    "Workspace parent is not a directory.",
                )

                return

            free_bytes = shutil.disk_usage(
                candidate
            ).free

            required_bytes = max(
                self.minimum_free_mb * MIB,
                largest_file_bytes * 4,
            )

            result.require(
                "workspace_capacity",
                free_bytes >= required_bytes,
                "Estimated staging capacity is available.",
                "Insufficient estimated staging capacity.",
            )

        except OSError:

            result.add(
                "workspace_capacity",
                "failed",
                "Unable to inspect workspace capacity.",
            )

    def _check_remote(
        self,
        result: PreflightResult,
    ) -> None:

        connector = None

        try:

            connector = self.connector_factory(
                self.config
            )

            connector.connect()

            result.add(
                "remote_connection",
                "passed",
                "Source and destination parent "
                "folders are accessible.",
            )

            files = connector.list_files()

            result.remote_checked = True

            result.discovered_files = len(files)

            result.total_source_bytes = sum(
                item.size_bytes for item in files
            )

            result.largest_source_bytes = max(
                (
                    item.size_bytes
                    for item in files
                ),
                default=0,
            )

            result.require(
                "eligible_source_files",
                bool(files),
                "Eligible source files discovered.",
                "No eligible source files discovered.",
            )

            max_bytes = (
                self.config.security.max_file_size_mb
                * MIB
            )

            valid_sizes = all(
                0 < item.size_bytes <= max_bytes
                for item in files
            )

            result.require(
                "source_file_sizes",
                valid_sizes,
                "Discovered files meet size restrictions.",
                "One or more source files are empty "
                "or exceed the size limit.",
            )

            valid_metadata = all(
                self._valid_identifier(
                    item.remote_item_id
                )
                and self._valid_identifier(
                    item.drive_id
                )
                and self._valid_identifier(
                    item.etag
                )
                and item.source_type
                == self.config.source.type
                and item.extension.lower()
                in self.config.source.extensions
                for item in files
            )

            result.require(
                "source_file_metadata",
                valid_metadata,
                "Required remote file metadata is present.",
                "One or more files have incomplete "
                "or incompatible remote metadata.",
            )

            identities = [
                (item.drive_id, item.remote_item_id)
                for item in files
            ]

            result.require(
                "unique_remote_identity",
                len(identities) == len(set(identities)),
                "Discovered remote identities are unique.",
                "Duplicate remote file identities detected.",
            )

            self._check_workspace(
                result,
                largest_file_bytes=(
                    result.largest_source_bytes
                ),
            )

            result.add(
                "destination_write_permission",
                "warning",
                "Write permission has not been tested. "
                "Preflight performs no remote writes.",
            )

        except Exception:

            result.add(
                "remote_preflight",
                "failed",
                "Remote connection or discovery failed. "
                "Check authentication and folder access.",
            )

        finally:

            if connector is not None:

                try:

                    connector.close()

                except Exception:

                    result.add(
                        "connector_cleanup",
                        "failed",
                        "Unable to close the cloud connector.",
                    )

    def run(
        self,
        check_remote: bool = False,
    ) -> PreflightResult:

        result = PreflightResult(
            configuration_hash=(
                self.config.configuration_hash()
            )
        )

        self._check_storage(result)
        self._check_source_location(result)
        self._check_destination_location(result)
        self._check_processing(result)
        self._check_validation(result)
        self._check_security(result)
        self._check_governance(result)
        self._check_workspace(result)

        if result.passed:

            self._check_authentication(result)

        if check_remote and result.passed:

            self._check_remote(result)

        elif check_remote:

            result.add(
                "remote_preflight",
                "skipped",
                "Remote checks skipped because "
                "static validation failed.",
            )

        else:

            result.add(
                "remote_preflight",
                "skipped",
                "Offline validation only. "
                "Remote access has not been tested.",
            )

        return result
