
from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest
from openpyxl import Workbook

from exceltrust.config import PipelineConfig
from exceltrust.models import FileMetadata, SourceType
from exceltrust.pipeline import ExcelTrustPipeline
from exceltrust.governance.checksum import sha256_file
from exceltrust.orchestration.cloud_execution import (
    CloudPreviewExecutor,
)
from exceltrust.validation.preflight import (
    CloudPreflightValidator,
)


# ============================================================
# 1. SYNTHETIC WORKBOOK FIXTURES
# ============================================================


@pytest.fixture
def source_directory(tmp_path):
    directory = tmp_path / "remote_source"
    directory.mkdir()
    return directory


def create_workbook(path: Path) -> Path:
    workbook = Workbook()

    sheet = workbook.active
    sheet.title = "Data"

    sheet.append(["ID", "Name", "Score"])
    sheet.append([1, "Participant A", 80])
    sheet.append([2, "Participant B", 90])
    sheet.append([3, "Participant C", 75])

    metadata = workbook.create_sheet("Metadata")
    metadata.append(["Variable", "Description"])
    metadata.append(["ID", "Synthetic identifier"])
    metadata.append(["Score", "Synthetic score"])

    workbook.save(path)
    workbook.close()

    return path


@pytest.fixture
def source_workbook(source_directory):
    return create_workbook(
        source_directory / "synthetic.xlsx"
    )


# ============================================================
# 2. CLOUD CONFIGURATION
# ============================================================


@pytest.fixture
def cloud_config(tmp_path):

    def build(provider="sharepoint"):

        return PipelineConfig.model_validate({
            "project_name": "ExcelTrust Integration Test",

            "source": {
                "type": provider,
                "drive_id": "synthetic-drive",
                "folder_item_id": "synthetic-folder",
                "recursive": False,
                "extensions": [".xlsx"],
            },

            "destination": {
                "type": provider,
                "use_source_folder": True,
                "timestamped_folder": True,
                "overwrite": False,
            },

            "processing": {
                "engine": "openpyxl",
                "values_only": True,
                "recalculate_formulas": False,
                "allow_cached_formula_values": True,
                "max_workers": 1,
            },

            "security": {
                "cleanup_temporary_files": True,
                "retain_failed_files": False,
                "redact_sensitive_logs": True,
            },

            "orchestration": {
                "working_directory": str(
                    tmp_path / "workspace"
                ),
                "failure_policy": "quarantine",
            },
        })

    return build


# ============================================================
# 3. MOCK EXTERNAL DEPENDENCIES
# ============================================================


@pytest.fixture(autouse=True)
def mock_external_dependencies(monkeypatch):

    preflight_result = Mock()
    preflight_result.passed = True

    monkeypatch.setattr(
        CloudPreflightValidator,
        "run",
        lambda self, **kwargs: preflight_result,
    )

    disk_usage = shutil._ntuple_diskusage(
        total=20 * 1024**3,
        used=10 * 1024**3,
        free=10 * 1024**3,
    )

    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: disk_usage,
    )


def make_metadata(path, provider="sharepoint"):

    return FileMetadata(
        name=path.name,
        extension=".xlsx",
        size_bytes=path.stat().st_size,
        source_type=SourceType(provider),
        drive_id="synthetic-drive",
        remote_item_id=f"item-{path.stem}",
        etag="synthetic-etag-v1",
    )


@pytest.fixture
def connector_factory():

    def build(paths, provider="sharepoint"):

        files = {
            path.name: path
            for path in paths
        }

        connector = Mock()

        connector.list_files.return_value = [
            make_metadata(path, provider)
            for path in paths
        ]

        connector.verify_source.return_value = True

        def download(source, destination):

            original = files[source.name]

            shutil.copyfile(original, destination)

            source.sha256 = sha256_file(destination)

            return destination

        connector.download.side_effect = download

        return connector

    return build


def build_executor(config, connector):

    return CloudPreviewExecutor(
        config=config,
        connector_factory=lambda _: connector,
    )


# ============================================================
# 4. SHARED ASSERTIONS
# ============================================================


def assert_no_remote_publication(connector):

    connector.upload.assert_not_called()
    connector.create_output_folder.assert_not_called()


def assert_workspace_clean(config):

    workspace = Path(
        config.orchestration.working_directory
    )

    assert (
        not workspace.exists()
        or not list(workspace.iterdir())
    )


# ============================================================
# 5. SUCCESSFUL CLOUD EXECUTION
# ============================================================


@pytest.mark.parametrize(
    "provider",
    ["sharepoint", "onedrive"],
)
def test_cloud_preview_success(
    cloud_config,
    connector_factory,
    source_workbook,
    provider,
):

    config = cloud_config(provider)

    connector = connector_factory(
        [source_workbook],
        provider,
    )

    executor = build_executor(config, connector)

    result = executor.run()

    assert result["passed"] is True
    assert result["discovered_files"] == 1
    assert result["validated_files"] == 1
    assert result["rejected_files"] == 0
    assert result["failed_files"] == 0
    assert result["published_files"] == 0
    assert result["publication_enabled"] is False

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)

    connector.connect.assert_called_once()
    connector.close.assert_called_once()


# ============================================================
# 6. MULTIPLE WORKBOOKS
# ============================================================


def test_multiple_workbooks(
    cloud_config,
    connector_factory,
    source_directory,
):

    paths = [
        create_workbook(
            source_directory / f"workbook_{i}.xlsx"
        )
        for i in range(3)
    ]

    config = cloud_config()
    connector = connector_factory(paths)

    result = build_executor(
        config,
        connector,
    ).run()

    assert result["passed"] is True
    assert result["discovered_files"] == 3
    assert result["validated_files"] == 3
    assert result["failed_files"] == 0
    assert len(result["results"]) == 3

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)


# ============================================================
# 7. ORIGINAL WORKBOOK INTEGRITY
# ============================================================


def test_original_workbook_unchanged(
    cloud_config,
    connector_factory,
    source_workbook,
):

    before_hash = sha256_file(source_workbook)
    before_size = source_workbook.stat().st_size

    config = cloud_config()
    connector = connector_factory([source_workbook])

    result = build_executor(
        config,
        connector,
    ).run()

    assert result["passed"] is True

    assert sha256_file(source_workbook) == before_hash

    assert (
        source_workbook.stat().st_size
        == before_size
    )

    assert_no_remote_publication(connector)


# ============================================================
# 8. DOWNLOAD CORRUPTION
# ============================================================


def test_corrupted_download_rejected(
    cloud_config,
    connector_factory,
    source_workbook,
):

    config = cloud_config()
    connector = connector_factory([source_workbook])

    def corrupted_download(source, destination):

        destination.write_bytes(
            b"Corrupted workbook content"
        )

        source.sha256 = sha256_file(destination)

        return destination

    connector.download.side_effect = corrupted_download

    result = build_executor(
        config,
        connector,
    ).run()

    assert result["passed"] is False
    assert result["validated_files"] == 0
    assert result["failed_files"] == 1

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)

    connector.close.assert_called_once()


# ============================================================
# 9. SOURCE MODIFICATION
# ============================================================


def test_source_modification_detected(
    cloud_config,
    connector_factory,
    source_workbook,
):

    config = cloud_config()
    connector = connector_factory([source_workbook])

    connector.verify_source.side_effect = [
        True,
        False,
    ]

    result = build_executor(
        config,
        connector,
    ).run()

    assert result["passed"] is False
    assert result["validated_files"] == 0
    assert result["failed_files"] == 1

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)


# ============================================================
# 10. EMPTY SOURCE
# ============================================================


def test_empty_source_is_not_success(
    cloud_config,
    connector_factory,
):

    config = cloud_config()
    connector = connector_factory([])

    result = build_executor(
        config,
        connector,
    ).run()

    assert result["passed"] is False
    assert result["discovered_files"] == 0
    assert result["validated_files"] == 0
    assert result["published_files"] == 0

    connector.download.assert_not_called()
    connector.close.assert_called_once()

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)


# ============================================================
# 11. FAILURE ISOLATION
# ============================================================


def test_failure_isolated_from_other_workbooks(
    cloud_config,
    connector_factory,
    source_directory,
):

    bad = create_workbook(
        source_directory / "a_bad.xlsx"
    )

    good = create_workbook(
        source_directory / "b_good.xlsx"
    )

    config = cloud_config()
    connector = connector_factory([bad, good])

    original_download = connector.download.side_effect

    def selective_download(source, destination):

        if source.name == "a_bad.xlsx":

            destination.write_bytes(b"Partial file")

            raise OSError(
                "Simulated interrupted download"
            )

        return original_download(source, destination)

    connector.download.side_effect = selective_download

    result = build_executor(
        config,
        connector,
    ).run()

    assert result["passed"] is False
    assert result["discovered_files"] == 2
    assert result["failed_files"] == 1
    assert result["validated_files"] == 1

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)


# ============================================================
# 12. SENSITIVE INFORMATION PROTECTION
# ============================================================


def test_sensitive_error_not_exposed(
    cloud_config,
    connector_factory,
    source_workbook,
):

    config = cloud_config()
    connector = connector_factory([source_workbook])

    sensitive_marker = "SYNTHETIC_PRIVATE_TOKEN"

    connector.download.side_effect = RuntimeError(
        f"Simulated error: {sensitive_marker}"
    )

    result = build_executor(
        config,
        connector,
    ).run()

    serialised = json.dumps(result, default=str)

    assert sensitive_marker not in serialised
    assert result["failed_files"] == 1

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)


# ============================================================
# 13. PIPELINE ENTRY POINT
# ============================================================


def test_pipeline_cloud_preview_entrypoint(
    cloud_config,
    connector_factory,
    source_workbook,
    monkeypatch,
):

    config = cloud_config()
    connector = connector_factory([source_workbook])

    pipeline = ExcelTrustPipeline(config)

    def executor_factory(config, processor=None):

        return CloudPreviewExecutor(
            config=config,
            connector_factory=lambda _: connector,
            processor=processor,
        )

    monkeypatch.setattr(
        "exceltrust.pipeline.CloudPreviewExecutor",
        executor_factory,
    )

    result = pipeline.preview_cloud()

    assert result["passed"] is True
    assert result["validated_files"] == 1
    assert result["published_files"] == 0

    assert_no_remote_publication(connector)
    assert_workspace_clean(config)


# ============================================================
# 14. EXECUTION SUMMARY ACCOUNTING
# ============================================================


def test_execution_summary_accounting(
    cloud_config,
    connector_factory,
    source_workbook,
):

    config = cloud_config()
    connector = connector_factory([source_workbook])

    result = build_executor(
        config,
        connector,
    ).run()

    accounted_files = (
        result["validated_files"]
        + result["rejected_files"]
        + result["failed_files"]
        + result["unprocessed_files"]
    )

    assert accounted_files == result["discovered_files"]

    assert result["configuration_hash"] == (
        config.configuration_hash()
    )

    assert result["execution_mode"] == "cloud_preview"
    assert result["run_id"]

    json.dumps(result)
