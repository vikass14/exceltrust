
"""Cloud configuration and read-only preflight tests."""

from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from exceltrust.config import PipelineConfig

from exceltrust.models import (
    FileMetadata,
    SourceType,
)

from exceltrust.validation.preflight import (
    CloudPreflightValidator,
)


# ============================================================
# FIXTURES
# ============================================================

@pytest.fixture
def config():

    return PipelineConfig.model_validate(
        {
            "source": {
                "type": "sharepoint",
                "drive_id": "synthetic-drive",
                "folder_item_id": "synthetic-folder",
                "extensions": [".xlsx"],
            },
            "destination": {
                "type": "sharepoint",
                "use_source_folder": True,
            },
            "processing": {
                "engine": "openpyxl",
                "recalculate_formulas": False,
                "allow_cached_formula_values": True,
            },
        }
    )


@pytest.fixture(autouse=True)
def mock_environment(monkeypatch):

    monkeypatch.setattr(
        "exceltrust.validation.preflight."
        "load_authentication_settings",
        Mock(return_value=Mock()),
    )

    monkeypatch.setattr(
        "exceltrust.validation.preflight.shutil.disk_usage",
        Mock(
            return_value=Mock(
                free=10 * 1024**3
            )
        ),
    )


@pytest.fixture
def remote_file():

    return FileMetadata(
        name="synthetic.xlsx",
        extension=".xlsx",
        size_bytes=1024,
        source_type=SourceType.SHAREPOINT,
        drive_id="synthetic-drive",
        remote_item_id="synthetic-file",
        etag="version-1",
    )


@pytest.fixture
def connector(remote_file):

    instance = Mock()

    instance.list_files.return_value = [
        remote_file
    ]

    return instance


def modify(config, section, **changes):

    payload = config.model_dump(
        mode="python"
    )

    payload[section].update(changes)

    return PipelineConfig.model_validate(
        payload
    )


def failed_checks(result):

    return {
        check.name
        for check in result.checks
        if check.status == "failed"
    }


# ============================================================
# STATIC PREFLIGHT
# ============================================================

def test_valid_static_preflight(config):

    factory = Mock()

    result = CloudPreflightValidator(
        config,
        connector_factory=factory,
    ).run()

    assert result.passed

    assert not result.remote_checked

    assert not result.write_permission_verified

    factory.assert_not_called()


def test_configuration_hash(config):

    result = CloudPreflightValidator(
        config
    ).run()

    assert (
        result.configuration_hash
        == config.configuration_hash()
    )


def test_result_serialisation(config):

    result = CloudPreflightValidator(
        config
    ).run()

    payload = result.to_dict()

    assert payload["passed"]

    assert payload["failed_checks"] == 0

    assert isinstance(
        payload["checks"],
        list,
    )


def test_unsupported_extension(config):

    config = modify(
        config,
        "source",
        extensions=[".xlsx", ".xlsm"],
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "workbook_extensions"
        in failed_checks(result)
    )


def test_unsupported_recalculation(config):

    config = modify(
        config,
        "processing",
        engine="auto",
        recalculate_formulas=True,
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "formula_recalculation"
        in failed_checks(result)
    )


def test_parallel_processing_rejected(config):

    config = modify(
        config,
        "processing",
        max_workers=2,
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "worker_count"
        in failed_checks(result)
    )


@pytest.mark.parametrize(
    "setting",
    [
        "checksum",
        "verify_source_unchanged",
        "verify_upload",
        "detect_data_loss",
        "fail_on_validation_error",
    ],
)
def test_required_validation_settings(
    config,
    setting,
):

    config = modify(
        config,
        "validation",
        **{setting: False},
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        f"validation_{setting}"
        in failed_checks(result)
    )


@pytest.mark.parametrize(
    "setting",
    [
        "disable_macros",
        "disable_external_links",
        "cleanup_temporary_files",
        "redact_sensitive_logs",
    ],
)
def test_required_security_settings(
    config,
    setting,
):

    config = modify(
        config,
        "security",
        **{setting: False},
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        f"security_{setting}"
        in failed_checks(result)
    )


def test_sensitive_cell_logging(config):

    config = modify(
        config,
        "governance",
        include_cell_values_in_logs=True,
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "sensitive_cell_logging"
        in failed_checks(result)
    )


def test_ambiguous_destination(config):

    config = modify(
        config,
        "destination",
        drive_id="another-drive",
        folder_item_id="another-folder",
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "destination_location"
        in failed_checks(result)
    )



def test_timestamped_folder_required(config):

    with pytest.raises(
        ValidationError,
        match="A timestamped output folder is required",
    ):

        modify(
            config,
            "destination",
            timestamped_folder=False,
        )


def test_preflight_requires_timestamped_external_folder(
    config,
):

    config = modify(
        config,
        "destination",
        use_source_folder=False,
        drive_id="destination-drive",
        folder_item_id="destination-folder",
        timestamped_folder=False,
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "timestamped_output"
        in failed_checks(result)
    )



# ============================================================
# SOURCE ADDRESSING
# ============================================================

@pytest.mark.parametrize(
    "hostname",
    [
        "evil.example",
        "sharepoint.com.evil.example",
        "https://tenant.sharepoint.com",
        "tenant.sharepoint.com:8080",
        "user@tenant.sharepoint.com",
    ],
)
def test_invalid_sharepoint_hostname(
    config,
    hostname,
):

    config = modify(
        config,
        "source",
        drive_id=None,
        folder_item_id=None,
        site_hostname=hostname,
        site_path="/sites/Test",
        document_library="Documents",
        folder_path="Incoming",
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "sharepoint_source_location"
        in failed_checks(result)
    )


def test_valid_sharepoint_path(config):

    config = modify(
        config,
        "source",
        drive_id=None,
        folder_item_id=None,
        site_hostname="tenant.sharepoint.com",
        site_path="/sites/Test",
        document_library="Documents",
        folder_path="Incoming",
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert result.passed


def test_ambiguous_sharepoint_source(config):

    config = modify(
        config,
        "source",
        site_hostname="tenant.sharepoint.com",
        site_path="/sites/Test",
        document_library="Documents",
        folder_path="Incoming",
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "sharepoint_source_location"
        in failed_checks(result)
    )


def test_parent_path_rejected(config):

    config = modify(
        config,
        "source",
        drive_id=None,
        folder_item_id=None,
        site_hostname="tenant.sharepoint.com",
        site_path="/sites/Test",
        document_library="Documents",
        folder_path="Incoming/../Other",
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed


# ============================================================
# AUTHENTICATION AND WORKSPACE
# ============================================================

def test_missing_credentials(
    config,
    monkeypatch,
):

    monkeypatch.setattr(
        "exceltrust.validation.preflight."
        "load_authentication_settings",
        Mock(
            side_effect=RuntimeError(
                "synthetic credential failure"
            )
        ),
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "authentication_configuration"
        in failed_checks(result)
    )


def test_insufficient_disk_space(
    config,
    monkeypatch,
):

    monkeypatch.setattr(
        "exceltrust.validation.preflight.shutil.disk_usage",
        Mock(
            return_value=Mock(
                free=1024
            )
        ),
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "workspace_capacity"
        in failed_checks(result)
    )


def test_workspace_not_created(
    config,
    tmp_path,
):

    workspace = tmp_path / "not-created"

    config = modify(
        config,
        "orchestration",
        working_directory=workspace,
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert result.passed

    assert not workspace.exists()


def test_symbolic_link_workspace(
    config,
    tmp_path,
):

    target = tmp_path / "target"
    target.mkdir()

    link = tmp_path / "linked-workspace"
    link.symlink_to(target, target_is_directory=True)

    config = modify(
        config,
        "orchestration",
        working_directory=link,
    )

    result = CloudPreflightValidator(
        config
    ).run()

    assert not result.passed

    assert (
        "workspace_path"
        in failed_checks(result)
    )


# ============================================================
# REMOTE PREFLIGHT
# ============================================================

def test_successful_remote_preflight(
    config,
    connector,
):

    factory = Mock(
        return_value=connector
    )

    result = CloudPreflightValidator(
        config,
        connector_factory=factory,
    ).run(check_remote=True)

    assert result.passed

    assert result.remote_checked

    assert result.discovered_files == 1

    assert result.total_source_bytes == 1024

    assert result.largest_source_bytes == 1024

    assert not result.write_permission_verified

    connector.connect.assert_called_once()

    connector.list_files.assert_called_once()

    connector.close.assert_called_once()


def test_preflight_performs_no_remote_writes(
    config,
    connector,
):

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert result.passed

    connector.create_output_folder.assert_not_called()

    connector.upload.assert_not_called()

    connector.download.assert_not_called()


def test_remote_connection_failure(
    config,
    connector,
):

    connector.connect.side_effect = RuntimeError(
        "synthetic connection failure"
    )

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert not result.remote_checked

    connector.close.assert_called_once()

    connector.list_files.assert_not_called()


def test_no_eligible_files(
    config,
    connector,
):

    connector.list_files.return_value = []

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert (
        "eligible_source_files"
        in failed_checks(result)
    )


def test_oversized_source_file(
    config,
    connector,
    remote_file,
):

    remote_file.size_bytes = (
        251 * 1024**2
    )

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert (
        "source_file_sizes"
        in failed_checks(result)
    )


def test_missing_remote_etag(
    config,
    connector,
    remote_file,
):

    remote_file.etag = None

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert (
        "source_file_metadata"
        in failed_checks(result)
    )


def test_duplicate_remote_identity(
    config,
    connector,
    remote_file,
):

    connector.list_files.return_value = [
        remote_file,
        remote_file.model_copy(),
    ]

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert (
        "unique_remote_identity"
        in failed_checks(result)
    )


def test_static_failure_prevents_remote_access(
    config,
):

    config = modify(
        config,
        "validation",
        checksum=False,
    )

    factory = Mock()

    result = CloudPreflightValidator(
        config,
        connector_factory=factory,
    ).run(check_remote=True)

    assert not result.passed

    factory.assert_not_called()


def test_connector_cleanup_failure(
    config,
    connector,
):

    connector.close.side_effect = RuntimeError(
        "synthetic cleanup failure"
    )

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert (
        "connector_cleanup"
        in failed_checks(result)
    )


def test_sensitive_error_redaction(
    config,
    connector,
):

    connector.connect.side_effect = RuntimeError(
        "token=private-synthetic-secret"
    )

    result = CloudPreflightValidator(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    ).run(check_remote=True)

    assert not result.passed

    assert (
        "private-synthetic-secret"
        not in str(result.to_dict())
    )
