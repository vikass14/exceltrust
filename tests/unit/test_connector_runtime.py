
"""Unified connector lifecycle and discovery tests."""

from unittest.mock import Mock

import pytest

from exceltrust.config import PipelineConfig

from exceltrust.models import (
    FileMetadata,
    SourceType,
)

from exceltrust.exceptions import (
    PipelineError,
    SourceChangedError,
)

from exceltrust.orchestration.connector_runtime import (
    ConnectorRuntime,
)


@pytest.fixture
def config(tmp_path):

    source = tmp_path / "source"
    destination = tmp_path / "destination"

    source.mkdir()
    destination.mkdir()

    return PipelineConfig.model_validate(
        {
            "source": {
                "type": "local",
                "local_path": source,
                "extensions": [".xlsx"],
            },
            "destination": {
                "type": "local",
                "local_path": destination,
            },
            "processing": {
                "engine": "openpyxl",
                "recalculate_formulas": False,
                "allow_cached_formula_values": True,
            },
        }
    )


@pytest.fixture
def metadata(config):

    return FileMetadata(
        name="synthetic.xlsx",
        extension=".xlsx",
        size_bytes=1024,
        source_type=SourceType.LOCAL,
        source_path=str(
            config.source.local_path / "synthetic.xlsx"
        ),
    )


@pytest.fixture
def connector(metadata):

    instance = Mock()

    instance.list_files.return_value = [
        metadata
    ]

    instance.verify_source.return_value = True

    return instance


@pytest.fixture
def runtime(config, connector):

    return ConnectorRuntime(
        config,
        connector_factory=Mock(
            return_value=connector
        ),
    )


# ============================================================
# CONNECTOR LIFECYCLE
# ============================================================

def test_connector_session(runtime, connector):

    with runtime.session() as active:

        assert active.connector is connector

        connector.connect.assert_called_once()

        connector.close.assert_not_called()

    connector.close.assert_called_once()


def test_connector_unavailable_before_session(runtime):

    with pytest.raises(PipelineError):

        _ = runtime.connector


def test_connector_unavailable_after_session(runtime):

    with runtime.session():
        pass

    with pytest.raises(PipelineError):

        _ = runtime.connector


def test_cleanup_after_processing_failure(
    runtime,
    connector,
):

    with pytest.raises(RuntimeError):

        with runtime.session():

            raise RuntimeError(
                "Synthetic processing failure"
            )

    connector.close.assert_called_once()


def test_cleanup_after_connection_failure(
    runtime,
    connector,
):

    connector.connect.side_effect = RuntimeError(
        "Synthetic connection failure"
    )

    with pytest.raises(RuntimeError):

        with runtime.session():
            pass

    connector.close.assert_called_once()


def test_cleanup_failure(runtime, connector):

    connector.close.side_effect = RuntimeError(
        "Synthetic cleanup failure"
    )

    with pytest.raises(
        PipelineError,
        match="Unable to close",
    ):

        with runtime.session():
            pass


def test_cleanup_preserves_original_error(
    runtime,
    connector,
):

    connector.close.side_effect = RuntimeError(
        "Synthetic cleanup failure"
    )

    with pytest.raises(
        ValueError,
        match="Original error",
    ):

        with runtime.session():

            raise ValueError(
                "Original error"
            )


def test_nested_session_rejected(runtime):

    with runtime.session():

        with pytest.raises(PipelineError):

            with runtime.session():
                pass


def test_session_can_be_reopened(
    runtime,
    connector,
):

    with runtime.session():
        pass

    with runtime.session():
        pass

    assert connector.connect.call_count == 2

    assert connector.close.call_count == 2


# ============================================================
# SOURCE DISCOVERY
# ============================================================

def test_discover_sources(
    runtime,
    metadata,
    connector,
):

    with runtime.session():

        files = runtime.discover()

    assert files == [metadata]

    connector.list_files.assert_called_once()


def test_discovery_requires_connection(runtime):

    with pytest.raises(PipelineError):

        runtime.discover()


def test_empty_discovery(runtime, connector):

    connector.list_files.return_value = []

    with runtime.session():

        assert runtime.discover() == []


def test_invalid_discovery_response(
    runtime,
    connector,
):

    connector.list_files.return_value = None

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_invalid_metadata(runtime, connector):

    connector.list_files.return_value = [
        {"name": "synthetic.xlsx"}
    ]

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_duplicate_source_identity(
    runtime,
    connector,
    metadata,
):

    connector.list_files.return_value = [
        metadata,
        metadata.model_copy(),
    ]

    with runtime.session():

        with pytest.raises(
            PipelineError,
            match="Duplicate source identity",
        ):

            runtime.discover()


@pytest.mark.parametrize(
    "size",
    [
        0,
        251 * 1024**2,
    ],
)
def test_invalid_file_size(
    runtime,
    metadata,
    size,
):

    metadata.size_bytes = size

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_unsupported_extension(
    runtime,
    metadata,
):

    metadata.extension = ".xlsm"

    metadata.name = "synthetic.xlsm"

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_filename_extension_mismatch(
    runtime,
    metadata,
):

    metadata.name = "synthetic.csv"

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_missing_local_source_path(
    runtime,
    metadata,
):

    metadata.source_path = None

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_provider_mismatch(
    runtime,
    metadata,
):

    metadata.source_type = SourceType.SHAREPOINT

    with runtime.session():

        with pytest.raises(PipelineError):

            runtime.discover()


def test_deterministic_discovery(
    runtime,
    connector,
    metadata,
    config,
):

    second = metadata.model_copy(
        update={
            "name": "another.xlsx",
            "source_path": str(
                config.source.local_path
                / "another.xlsx"
            ),
        }
    )

    connector.list_files.return_value = [
        metadata,
        second,
    ]

    with runtime.session():

        files = runtime.discover()

    assert [
        source.name
        for source in files
    ] == [
        "another.xlsx",
        "synthetic.xlsx",
    ]


# ============================================================
# SOURCE VERIFICATION
# ============================================================

def test_verify_source(
    runtime,
    metadata,
    connector,
):

    with runtime.session():

        runtime.verify_source(metadata)

    connector.verify_source.assert_called_once_with(
        metadata
    )


def test_changed_source_rejected(
    runtime,
    metadata,
    connector,
):

    connector.verify_source.return_value = False

    with runtime.session():

        with pytest.raises(SourceChangedError):

            runtime.verify_source(metadata)


def test_discovery_performs_no_publication(
    runtime,
    connector,
):

    with runtime.session():

        runtime.discover()

    connector.upload.assert_not_called()

    connector.create_output_folder.assert_not_called()

    connector.download.assert_not_called()


# ============================================================
# CLOUD CONNECTOR RUNTIME
# ============================================================

@pytest.fixture
def cloud_config():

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


@pytest.fixture
def cloud_runtime(cloud_config, monkeypatch):

    preflight = Mock()

    preflight.run.return_value = Mock(
        passed=True
    )

    monkeypatch.setattr(
        "exceltrust.orchestration.connector_runtime."
        "CloudPreflightValidator",
        Mock(return_value=preflight),
    )

    connector = Mock()

    connector.list_files.return_value = [
        FileMetadata(
            name="synthetic.xlsx",
            extension=".xlsx",
            size_bytes=1024,
            source_type=SourceType.SHAREPOINT,
            drive_id="synthetic-drive",
            remote_item_id="synthetic-item",
            etag="version-1",
        )
    ]

    connector.verify_source.return_value = True

    return ConnectorRuntime(
        cloud_config,
        connector_factory=Mock(
            return_value=connector
        ),
    )


def test_cloud_source_discovery(cloud_runtime):

    assert cloud_runtime.is_cloud

    with cloud_runtime.session():

        files = cloud_runtime.discover()

    assert len(files) == 1

    assert files[0].etag == "version-1"

    assert files[0].remote_item_id == "synthetic-item"


@pytest.mark.parametrize(
    "field",
    [
        "drive_id",
        "remote_item_id",
        "etag",
    ],
)
def test_missing_cloud_identity(
    cloud_runtime,
    field,
):

    with cloud_runtime.session():

        source = (
            cloud_runtime.connector
            .list_files.return_value[0]
        )

        setattr(
            source,
            field,
            None,
        )

        with pytest.raises(PipelineError):

            cloud_runtime.discover()


def test_cloud_identity_independent_of_version(
    cloud_runtime,
):

    with cloud_runtime.session():

        source = cloud_runtime.discover()[0]

        identity_before = (
            cloud_runtime.source_identity(source)
        )

        source.etag = "version-2"

        identity_after = (
            cloud_runtime.source_identity(source)
        )

        assert identity_before == identity_after


def test_cloud_preflight_failure_blocks_connection(
    cloud_config,
    monkeypatch,
):

    preflight = Mock()

    preflight.run.return_value = Mock(
        passed=False,
        checks=[
            Mock(
                name="authentication_configuration",
                status="failed",
            )
        ],
    )

    # Mock.name is reserved by unittest.mock.
    preflight.run.return_value.checks[0].name = (
        "authentication_configuration"
    )

    monkeypatch.setattr(
        "exceltrust.orchestration.connector_runtime."
        "CloudPreflightValidator",
        Mock(return_value=preflight),
    )

    factory = Mock()

    runtime = ConnectorRuntime(
        cloud_config,
        connector_factory=factory,
    )

    with pytest.raises(
        PipelineError,
        match="Cloud configuration preflight failed",
    ):

        with runtime.session():
            pass

    factory.assert_not_called()
