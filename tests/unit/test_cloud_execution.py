
"""Cloud preview execution and failure-injection tests."""

from unittest.mock import Mock

import shutil

import pytest

from openpyxl import Workbook

from exceltrust.config import PipelineConfig

from exceltrust.exceptions import PipelineError

from exceltrust.models import (
    FileMetadata,
    SourceType,
)

from exceltrust.governance.checksum import (
    sha256_file,
)

from exceltrust.orchestration.cloud_execution import (
    CloudPreviewExecutor,
)


# ============================================================
# FIXTURES
# ============================================================

@pytest.fixture
def config(tmp_path):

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
            "orchestration": {
                "working_directory": (
                    tmp_path / "workspace"
                ),
            },
        }
    )


@pytest.fixture
def workbook(tmp_path):

    path = tmp_path / "synthetic.xlsx"

    wb = Workbook()

    sheet = wb.active

    sheet.title = "Data"

    sheet.append(["ID", "Score"])

    sheet.append([1, 80])

    sheet.append([2, 90])

    wb.save(path)

    wb.close()

    return path


@pytest.fixture
def metadata(workbook):

    return FileMetadata(
        name="synthetic.xlsx",
        extension=".xlsx",
        size_bytes=workbook.stat().st_size,
        source_type=SourceType.SHAREPOINT,
        drive_id="synthetic-drive",
        remote_item_id="synthetic-item",
        etag="version-1",
    )


@pytest.fixture(autouse=True)
def mock_preflight(monkeypatch):

    validator = Mock()

    validator.run.return_value = Mock(
        passed=True
    )

    monkeypatch.setattr(
        "exceltrust.orchestration.connector_runtime."
        "CloudPreflightValidator",
        Mock(return_value=validator),
    )


@pytest.fixture(autouse=True)
def mock_disk_capacity(monkeypatch):

    monkeypatch.setattr(
        "exceltrust.orchestration.cloud_execution."
        "shutil.disk_usage",
        Mock(
            return_value=Mock(
                free=10 * 1024**3
            )
        ),
    )


@pytest.fixture
def connector(workbook, metadata):

    instance = Mock()

    instance.list_files.return_value = [
        metadata
    ]

    instance.verify_source.return_value = True

    def download(source, destination):

        shutil.copyfile(
            workbook,
            destination,
        )

        source.sha256 = sha256_file(
            destination
        )

        return destination

    instance.download.side_effect = download

    return instance


@pytest.fixture
def executor(config, connector):

    return CloudPreviewExecutor(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    )


def assert_workspace_clean(config):

    root = config.orchestration.working_directory

    assert (
        not root.exists()
        or not list(root.iterdir())
    )


# ============================================================
# SUCCESSFUL EXECUTION
# ============================================================

def test_successful_cloud_preview(executor):

    summary = executor.run()

    assert summary["passed"]

    assert summary["discovered_files"] == 1

    assert summary["validated_files"] == 1

    assert summary["failed_files"] == 0

    assert summary["rejected_files"] == 0

    assert summary["published_files"] == 0

    assert not summary["publication_enabled"]


def test_original_workbook_unchanged(
    executor,
    workbook,
):

    checksum = sha256_file(workbook)

    executor.run()

    assert sha256_file(workbook) == checksum


def test_no_remote_publication(
    executor,
    connector,
):

    executor.run()

    connector.upload.assert_not_called()

    connector.create_output_folder.assert_not_called()


def test_connector_lifecycle(
    executor,
    connector,
):

    executor.run()

    connector.connect.assert_called_once()

    connector.close.assert_called_once()


def test_workspace_cleanup(
    executor,
    config,
):

    executor.run()

    assert_workspace_clean(config)


def test_source_verification(
    executor,
    connector,
):

    executor.run()

    assert (
        connector.verify_source.call_count
        == 3
    )


def test_preview_result_contains_checksums(
    executor,
):

    summary = executor.run()

    result = summary["results"][0]

    assert len(result["source_checksum"]) == 64

    assert len(
        result["destination_checksum"]
    ) == 64

    assert result["validation_checks"]

    assert (
        result["publication_state"]
        == "not_attempted"
    )


# ============================================================
# DISCOVERY
# ============================================================

def test_empty_source_folder(
    executor,
    connector,
):

    connector.list_files.return_value = []

    summary = executor.run()

    assert not summary["passed"]

    assert summary["discovered_files"] == 0

    connector.download.assert_not_called()


def test_multiple_workbooks(
    executor,
    connector,
    metadata,
    config,
):

    second = metadata.model_copy(
        update={
            "name": "second.xlsx",
            "remote_item_id": "second-item",
        }
    )

    connector.list_files.return_value = [
        metadata,
        second,
    ]

    summary = executor.run()

    assert summary["passed"]

    assert summary["validated_files"] == 2

    assert connector.download.call_count == 2

    assert_workspace_clean(config)


# ============================================================
# FAILURE INJECTION
# ============================================================

def test_download_failure(
    executor,
    connector,
    config,
):

    connector.download.side_effect = (
        RuntimeError("Synthetic download failure")
    )

    summary = executor.run()

    assert not summary["passed"]

    assert summary["failed_files"] == 1

    assert summary["published_files"] == 0

    assert_workspace_clean(config)


def test_partial_download_cleanup(
    executor,
    connector,
    config,
):

    def partial_download(source, destination):

        destination.write_bytes(
            b"partial synthetic workbook"
        )

        raise RuntimeError(
            "Synthetic interrupted download"
        )

    connector.download.side_effect = (
        partial_download
    )

    summary = executor.run()

    assert summary["failed_files"] == 1

    assert_workspace_clean(config)


def test_download_size_mismatch(
    executor,
    connector,
):

    def invalid_download(source, destination):

        destination.write_bytes(b"invalid")

        source.sha256 = sha256_file(
            destination
        )

    connector.download.side_effect = (
        invalid_download
    )

    summary = executor.run()

    assert summary["failed_files"] == 1

    assert (
        summary["results"][0]["error_type"]
        == "FileIntegrityError"
    )


def test_download_checksum_mismatch(
    executor,
    connector,
    workbook,
):

    def invalid_checksum(source, destination):

        shutil.copyfile(
            workbook,
            destination,
        )

        source.sha256 = "0" * 64

    connector.download.side_effect = (
        invalid_checksum
    )

    summary = executor.run()

    assert summary["failed_files"] == 1

    assert summary["validated_files"] == 0


def test_missing_download_checksum(
    executor,
    connector,
    workbook,
):

    def missing_checksum(source, destination):

        shutil.copyfile(
            workbook,
            destination,
        )

        source.sha256 = None

    connector.download.side_effect = (
        missing_checksum
    )

    summary = executor.run()

    assert summary["failed_files"] == 1


@pytest.mark.parametrize(
    "verification_results",
    [
        [False],
        [True, False],
        [True, True, False],
    ],
)
def test_changed_remote_source(
    executor,
    connector,
    verification_results,
    config,
):

    connector.verify_source.side_effect = (
        verification_results
    )

    summary = executor.run()

    assert not summary["passed"]

    assert summary["failed_files"] == 1

    assert summary["validated_files"] == 0

    connector.upload.assert_not_called()

    assert_workspace_clean(config)


def test_processing_failure(
    executor,
    monkeypatch,
    config,
):

    monkeypatch.setattr(
        executor.processor,
        "process",
        Mock(
            side_effect=RuntimeError(
                "Synthetic processing failure"
            )
        ),
    )

    summary = executor.run()

    assert summary["failed_files"] == 1

    assert_workspace_clean(config)


def test_rejected_candidate(
    executor,
    monkeypatch,
    config,
):

    outcome = Mock()

    outcome.can_publish = False

    outcome.destination_checksum = "0" * 64

    outcome.destination_size_bytes = 1024

    outcome.validation_results = []

    monkeypatch.setattr(
        executor.processor,
        "process",
        Mock(return_value=outcome),
    )

    summary = executor.run()

    assert not summary["passed"]

    assert summary["rejected_files"] == 1

    assert summary["validated_files"] == 0

    assert_workspace_clean(config)


def test_insufficient_disk_capacity(
    executor,
    connector,
    monkeypatch,
):

    monkeypatch.setattr(
        "exceltrust.orchestration.cloud_execution."
        "shutil.disk_usage",
        Mock(
            return_value=Mock(free=1024)
        ),
    )

    summary = executor.run()

    assert summary["failed_files"] == 1

    connector.download.assert_not_called()


def test_connection_failure(
    executor,
    connector,
):

    connector.connect.side_effect = RuntimeError(
        "Synthetic connection failure"
    )

    with pytest.raises(RuntimeError):

        executor.run()

    connector.close.assert_called_once()


def test_sensitive_error_not_exposed(
    executor,
    connector,
):

    connector.download.side_effect = RuntimeError(
        "token=private-synthetic-secret"
    )

    summary = executor.run()

    assert (
        "private-synthetic-secret"
        not in str(summary)
    )


def test_local_source_rejected(
    config,
    tmp_path,
):

    payload = config.model_dump(
        mode="python"
    )

    payload["source"] = {
        "type": "local",
        "local_path": tmp_path / "source",
        "extensions": [".xlsx"],
    }

    payload["destination"] = {
        "type": "local",
        "local_path": tmp_path / "destination",
    }

    local_config = PipelineConfig.model_validate(
        payload
    )

    factory = Mock()

    executor = CloudPreviewExecutor(
        local_config,
        connector_factory=factory,
    )

    with pytest.raises(PipelineError):

        executor.run()

    factory.assert_not_called()


def test_onedrive_preview(
    config,
    connector,
    metadata,
):

    payload = config.model_dump(
        mode="python"
    )

    payload["source"]["type"] = "onedrive"

    payload["destination"]["type"] = "onedrive"

    onedrive_config = PipelineConfig.model_validate(
        payload
    )

    metadata.source_type = SourceType.ONEDRIVE

    executor = CloudPreviewExecutor(
        onedrive_config,
        connector_factory=Mock(
            return_value=connector
        ),
    )

    summary = executor.run()

    assert summary["passed"]

    assert summary["source_type"] == "onedrive"

    assert summary["published_files"] == 0
