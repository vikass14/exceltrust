"""Tests for ExcelTrust configuration management."""

import pytest
from pydantic import ValidationError

from exceltrust.config import (
    AuthenticationMode,
    AuthenticationSettings,
    DestinationConfig,
    GovernanceConfig,
    NetworkConfig,
    OrchestrationConfig,
    PipelineConfig,
    ProcessingConfig,
    ReportingConfig,
    SourceConfig,
    load_authentication_settings,
    load_config,
    save_config,
)
from exceltrust.exceptions import ConfigurationError
from exceltrust.models import EngineType, SourceType


@pytest.fixture
def local_config(tmp_path):

    return PipelineConfig(
        source=SourceConfig(
            type=SourceType.LOCAL,
            local_path=tmp_path / "input",
        ),
        destination=DestinationConfig(
            type=SourceType.LOCAL,
            local_path=tmp_path / "output",
        ),
    )


def test_local_configuration(local_config):

    assert local_config.source.type == SourceType.LOCAL
    assert local_config.processing.values_only
    assert local_config.validation.checksum


def test_local_source_requires_path():

    with pytest.raises(ValidationError):
        SourceConfig(type=SourceType.LOCAL)


def test_sharepoint_requires_connection_information():

    with pytest.raises(ValidationError):
        SourceConfig(type=SourceType.SHAREPOINT)


def test_valid_sharepoint_source():

    source = SourceConfig(
        type=SourceType.SHAREPOINT,
        site_hostname="example.sharepoint.com",
        site_path="/sites/Research",
        document_library="Documents",
        folder_path="Incoming",
    )

    assert source.type == SourceType.SHAREPOINT


def test_sharepoint_source_using_ids():

    source = SourceConfig(
        type=SourceType.SHAREPOINT,
        drive_id="drive-001",
        folder_item_id="folder-001",
    )

    assert source.drive_id == "drive-001"


def test_onedrive_source():

    source = SourceConfig(
        type=SourceType.ONEDRIVE,
        drive_id="drive-001",
        folder_path="Incoming",
    )

    assert source.type == SourceType.ONEDRIVE


def test_extension_normalisation(tmp_path):

    source = SourceConfig(
        local_path=tmp_path,
        extensions=("XLSX", ".xlsm", ".xlsx"),
    )

    assert source.extensions == (".xlsx", ".xlsm")


def test_unsupported_extension(tmp_path):

    with pytest.raises(ValidationError):

        SourceConfig(
            local_path=tmp_path,
            extensions=(".exe",),
        )


def test_empty_extensions(tmp_path):

    with pytest.raises(ValidationError):

        SourceConfig(
            local_path=tmp_path,
            extensions=(),
        )


def test_destination_requires_path():

    with pytest.raises(ValidationError):
        DestinationConfig()


def test_invalid_folder_prefix(tmp_path):

    with pytest.raises(ValidationError):

        DestinationConfig(
            local_path=tmp_path,
            folder_prefix="../output",
        )


def test_openpyxl_recalculation_rejected():

    with pytest.raises(ValidationError):

        ProcessingConfig(
            engine=EngineType.OPENPYXL,
            recalculate_formulas=True,
        )


def test_openpyxl_cached_values_configuration():

    config = ProcessingConfig(
        engine=EngineType.OPENPYXL,
        recalculate_formulas=False,
        allow_cached_formula_values=True,
    )

    assert config.engine == EngineType.OPENPYXL


def test_pandas_formatting_rejected():

    with pytest.raises(ValidationError):

        ProcessingConfig(
            engine=EngineType.PANDAS,
            preserve_formatting=True,
        )


def test_values_only_requires_formula_strategy():

    with pytest.raises(ValidationError):

        ProcessingConfig(
            values_only=True,
            recalculate_formulas=False,
            allow_cached_formula_values=False,
        )


def test_xlwings_parallel_workers_rejected():

    with pytest.raises(ValidationError):

        ProcessingConfig(
            engine=EngineType.XLWINGS,
            max_workers=4,
        )


def test_invalid_worker_count():

    with pytest.raises(ValidationError):

        ProcessingConfig(max_workers=0)


def test_invalid_upload_chunk_size():

    with pytest.raises(ValidationError):

        NetworkConfig(upload_chunk_size=1000000)


def test_valid_upload_chunk_size():

    config = NetworkConfig(
        upload_chunk_size=5 * 1024 * 1024
    )

    assert config.upload_chunk_size == 5242880


def test_invalid_retry_limits():

    with pytest.raises(ValidationError):

        NetworkConfig(
            retry_min_seconds=100,
            retry_max_seconds=10,
        )


def test_hash_chain_requires_audit():

    with pytest.raises(ValidationError):

        GovernanceConfig(
            audit=False,
            hash_chain_audit=True,
        )


def test_recovery_requires_checkpoints():

    with pytest.raises(ValidationError):

        OrchestrationConfig(
            checkpoints=False,
            resume_interrupted_runs=True,
        )


def test_empty_report_formats():

    with pytest.raises(ValidationError):

        ReportingConfig(formats=())


def test_source_destination_same_path(tmp_path):

    with pytest.raises(ValidationError):

        PipelineConfig(
            source=SourceConfig(
                local_path=tmp_path,
            ),
            destination=DestinationConfig(
                local_path=tmp_path,
            ),
        )


def test_recursive_nested_output(tmp_path):

    with pytest.raises(ValidationError):

        PipelineConfig(
            source=SourceConfig(
                local_path=tmp_path,
                recursive=True,
            ),
            destination=DestinationConfig(
                local_path=tmp_path / "output",
            ),
        )


def test_overwrite_rejected(tmp_path):

    with pytest.raises(ValidationError):

        PipelineConfig(
            source=SourceConfig(
                local_path=tmp_path / "input",
            ),
            destination=DestinationConfig(
                local_path=tmp_path / "output",
                overwrite=True,
            ),
        )


def test_same_source_folder_requires_timestamp(tmp_path):

    with pytest.raises(ValidationError):

        PipelineConfig(
            source=SourceConfig(
                local_path=tmp_path,
            ),
            destination=DestinationConfig(
                use_source_folder=True,
                timestamped_folder=False,
            ),
        )


def test_configuration_hash(local_config):

    first = local_config.configuration_hash()
    second = local_config.configuration_hash()

    assert len(first) == 64
    assert first == second


def test_configuration_hash_changes(local_config):

    payload = local_config.model_dump()

    payload["project_name"] = "Modified Project"

    modified = PipelineConfig.model_validate(payload)

    assert (
        modified.configuration_hash()
        != local_config.configuration_hash()
    )


def test_configuration_is_frozen(local_config):

    with pytest.raises(ValidationError):

        local_config.project_name = "Changed"


def test_save_and_load_config(local_config, tmp_path):

    path = tmp_path / "config.yaml"

    save_config(local_config, path)

    restored = load_config(path)

    assert (
        restored.configuration_hash()
        == local_config.configuration_hash()
    )


def test_save_does_not_overwrite(local_config, tmp_path):

    path = tmp_path / "config.yaml"

    save_config(local_config, path)

    with pytest.raises(ConfigurationError):

        save_config(local_config, path)


def test_missing_configuration(tmp_path):

    with pytest.raises(ConfigurationError):

        load_config(tmp_path / "missing.yaml")


def test_invalid_yaml(tmp_path):

    path = tmp_path / "invalid.yaml"

    path.write_text(
        "source: [invalid",
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError):

        load_config(path)


def test_empty_yaml(tmp_path):

    path = tmp_path / "empty.yaml"

    path.write_text("", encoding="utf-8")

    with pytest.raises(ConfigurationError):

        load_config(path)


def test_local_authentication_not_required(local_config):

    assert not local_config.requires_cloud_authentication()

    assert load_authentication_settings(local_config) is None


def test_missing_authentication_credentials(monkeypatch):

    for key in (
        "EXCELTRUST_TENANT_ID",
        "EXCELTRUST_CLIENT_ID",
        "EXCELTRUST_CLIENT_SECRET",
        "EXCELTRUST_MODE",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = AuthenticationSettings(
        _env_file=None,
    )

    with pytest.raises(ConfigurationError):

        settings.validate_credentials()


def test_valid_device_code_authentication():

    settings = AuthenticationSettings(
        _env_file=None,
        tenant_id="test-tenant",
        client_id="test-client",
        mode=AuthenticationMode.DEVICE_CODE,
    )

    settings.validate_credentials()


def test_client_credentials_requires_secret():

    settings = AuthenticationSettings(
        _env_file=None,
        tenant_id="test-tenant",
        client_id="test-client",
        mode=AuthenticationMode.CLIENT_CREDENTIALS,
        client_secret=None,
    )

    with pytest.raises(ConfigurationError):

        settings.validate_credentials()


def test_secret_is_masked():

    settings = AuthenticationSettings(
        _env_file=None,
        tenant_id="test-tenant",
        client_id="test-client",
        client_secret="synthetic-test-secret",
        mode=AuthenticationMode.CLIENT_CREDENTIALS,
    )

    settings.validate_credentials()

    assert "synthetic-test-secret" not in repr(settings)


def test_unknown_configuration_field(tmp_path):

    with pytest.raises(ValidationError):

        SourceConfig(
            local_path=tmp_path,
            unknown_field=True,
        )


@pytest.mark.parametrize(
    "path",
    [
        "configs/default.yaml",
        "configs/codespaces.yaml",
        "configs/sharepoint.example.yaml",
    ],
)
def test_example_configurations(path):

    config = load_config(path)

    assert config.configuration_hash()
