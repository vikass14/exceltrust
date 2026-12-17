"""Tests for storage connectors and token management."""

from pathlib import Path
from unittest.mock import Mock

import pytest
import responses

from exceltrust.authentication.token_manager import (
    TokenManager,
)

from exceltrust.config import (
    SourceConfig,
    DestinationConfig,
    PipelineConfig,
    NetworkConfig,
    load_config,
)

from exceltrust.connectors.base import (
    generate_output_folder_name,
)

from exceltrust.connectors.local import LocalConnector

from exceltrust.connectors.graph_client import (
    GraphClient,
)

from exceltrust.connectors.sharepoint import (
    SharePointConnector,
)

from exceltrust.connectors.onedrive import (
    OneDriveConnector,
)

from exceltrust.connectors.factory import create_connector

from exceltrust.exceptions import (
    ConnectorError,
    DownloadError,
    UploadError,
    SourceChangedError,
    AuthorizationError,
    AuthenticationError,
)

from exceltrust.models import SourceType


# ============================================================
# LOCAL CONNECTOR
# ============================================================


@pytest.fixture
def local_connector(tmp_path):

    source = tmp_path / "source"
    output = tmp_path / "output"

    source.mkdir()

    (source / "sample.xlsx").write_bytes(
        b"synthetic workbook"
    )

    connector = LocalConnector(
        SourceConfig(local_path=source),
        DestinationConfig(local_path=output),
    )

    connector.connect()

    yield connector

    connector.close()


def test_unique_folder_names():

    first = generate_output_folder_name()
    second = generate_output_folder_name()

    assert first != second


def test_local_discovery(local_connector):

    files = local_connector.list_files()

    assert len(files) == 1
    assert files[0].name == "sample.xlsx"
    assert len(files[0].sha256) == 64


def test_extension_filter(local_connector):

    (
        local_connector.source_root / "notes.txt"
    ).write_text("Synthetic notes")

    assert len(local_connector.list_files()) == 1


def test_lock_file_exclusion(local_connector):

    (
        local_connector.source_root / "~$locked.xlsx"
    ).write_bytes(b"locked")

    assert len(local_connector.list_files()) == 1


def test_values_only_exclusion(local_connector):

    (
        local_connector.source_root
        / "sample_values_only.xlsx"
    ).write_bytes(b"output")

    assert len(local_connector.list_files()) == 1


def test_local_download(local_connector, tmp_path):

    source = local_connector.list_files()[0]

    destination = tmp_path / "working.xlsx"

    local_connector.download(source, destination)

    assert destination.read_bytes() == (
        source.local_path.read_bytes()
    )


def test_download_no_overwrite(
    local_connector,
    tmp_path,
):

    source = local_connector.list_files()[0]

    destination = tmp_path / "existing.xlsx"

    destination.write_bytes(b"keep this")

    with pytest.raises(DownloadError):

        local_connector.download(
            source,
            destination,
        )

    assert destination.read_bytes() == b"keep this"


def test_source_unchanged(local_connector):

    source = local_connector.list_files()[0]

    assert local_connector.verify_source(source)


def test_source_changed(local_connector):

    source = local_connector.list_files()[0]

    source.local_path.write_bytes(b"changed")

    assert not local_connector.verify_source(source)


def test_changed_source_rejected(
    local_connector,
    tmp_path,
):

    source = local_connector.list_files()[0]

    source.local_path.write_bytes(b"changed")

    with pytest.raises(SourceChangedError):

        local_connector.download(
            source,
            tmp_path / "working.xlsx",
        )


def test_create_output_folder(local_connector):

    folder = Path(
        local_connector.create_output_folder()
    )

    assert folder.is_dir()
    assert folder.name.startswith("EXCELTRUST_OUTPUT")


def test_local_upload(local_connector, tmp_path):

    processed = tmp_path / "processed.xlsx"

    processed.write_bytes(b"processed data")

    folder = local_connector.create_output_folder()

    metadata = local_connector.upload(
        processed,
        folder,
    )

    assert metadata.local_path.exists()
    assert metadata.sha256


def test_upload_no_overwrite(
    local_connector,
    tmp_path,
):

    processed = tmp_path / "processed.xlsx"

    processed.write_bytes(b"first")

    folder = local_connector.create_output_folder()

    metadata = local_connector.upload(
        processed,
        folder,
    )

    processed.write_bytes(b"second")

    with pytest.raises(UploadError):

        local_connector.upload(
            processed,
            folder,
        )

    assert metadata.local_path.read_bytes() == b"first"


def test_unregistered_output_folder(
    local_connector,
    tmp_path,
):

    processed = tmp_path / "processed.xlsx"
    processed.write_bytes(b"synthetic")

    with pytest.raises(UploadError):

        local_connector.upload(
            processed,
            str(local_connector.output_root),
        )


def test_local_factory(tmp_path):

    config = PipelineConfig(
        source=SourceConfig(
            local_path=tmp_path / "source",
        ),
        destination=DestinationConfig(
            local_path=tmp_path / "output",
        ),
    )

    assert isinstance(
        create_connector(config),
        LocalConnector,
    )


# ============================================================
# TOKEN MANAGEMENT
# ============================================================


@pytest.fixture
def authenticator():

    auth = Mock()

    auth.acquire_token.return_value = {
        "access_token": "synthetic-token",
        "expires_in": 3600,
    }

    return auth


def test_token_acquisition(authenticator):

    manager = TokenManager(authenticator)

    assert manager.get_token() == "synthetic-token"


def test_token_reuse(authenticator):

    manager = TokenManager(authenticator)

    manager.get_token()
    manager.get_token()

    assert authenticator.acquire_token.call_count == 1


def test_forced_token_refresh(authenticator):

    manager = TokenManager(authenticator)

    manager.get_token()
    manager.get_token(force_refresh=True)

    assert authenticator.acquire_token.call_count == 2


def test_token_invalidation(authenticator):

    manager = TokenManager(authenticator)

    manager.get_token()
    manager.invalidate()
    manager.get_token()

    assert authenticator.acquire_token.call_count == 2


def test_missing_token(authenticator):

    authenticator.acquire_token.return_value = {}

    manager = TokenManager(authenticator)

    with pytest.raises(AuthenticationError):

        manager.get_token()


def test_authorization_headers(authenticator):

    manager = TokenManager(authenticator)

    headers = manager.authorization_headers()

    assert headers["Authorization"] == (
        "Bearer synthetic-token"
    )


# ============================================================
# MICROSOFT GRAPH
# ============================================================


@pytest.fixture
def graph_client(authenticator):

    manager = TokenManager(authenticator)

    client = GraphClient(
        manager,
        NetworkConfig(
            max_retries=1,
            retry_min_seconds=0.001,
        ),
    )

    yield client

    client.close()


@responses.activate
def test_graph_get(graph_client):

    responses.get(
        "https://graph.microsoft.com/v1.0/test",
        json={"id": "synthetic-id"},
        status=200,
    )

    result = graph_client.get_json("/test")

    assert result["id"] == "synthetic-id"


def test_untrusted_graph_url(graph_client):

    with pytest.raises(ConnectorError):

        graph_client.get_json(
            "https://example.com/test"
        )


@responses.activate
def test_graph_permission_denied(graph_client):

    responses.get(
        "https://graph.microsoft.com/v1.0/test",
        status=403,
    )

    with pytest.raises(AuthorizationError):

        graph_client.get_json("/test")


@responses.activate
def test_graph_retry(graph_client):

    url = "https://graph.microsoft.com/v1.0/test"

    responses.get(url, status=503)

    responses.get(
        url,
        json={"id": "success"},
        status=200,
    )

    assert (
        graph_client.get_json("/test")["id"]
        == "success"
    )


@responses.activate
def test_graph_pagination(graph_client):

    first = (
        "https://graph.microsoft.com/v1.0/items"
    )

    second = (
        "https://graph.microsoft.com/v1.0/items?page=2"
    )

    responses.get(
        first,
        json={
            "value": [{"id": "1"}],
            "@odata.nextLink": second,
        },
    )

    responses.get(
        second,
        json={
            "value": [{"id": "2"}],
        },
    )

    result = list(
        graph_client.paginate("/items")
    )

    assert len(result) == 2


@responses.activate
def test_graph_token_renewal(
    graph_client,
    authenticator,
):

    url = "https://graph.microsoft.com/v1.0/test"

    responses.get(url, status=401)

    responses.get(
        url,
        json={"id": "success"},
        status=200,
    )

    assert (
        graph_client.get_json("/test")["id"]
        == "success"
    )

    assert authenticator.acquire_token.call_count == 2


# ============================================================
# SHAREPOINT AND ONEDRIVE
# ============================================================


@pytest.fixture
def sharepoint_connector():

    source = SourceConfig(
        type=SourceType.SHAREPOINT,
        drive_id="drive-001",
        folder_item_id="folder-001",
    )

    destination = DestinationConfig(
        type=SourceType.SHAREPOINT,
        use_source_folder=True,
    )

    client = Mock()

    client.get_json.return_value = {
        "id": "folder-001",
        "folder": {},
    }

    connector = SharePointConnector(
        source,
        destination,
        client,
    )

    connector.connect()

    return connector


def test_sharepoint_connection(
    sharepoint_connector,
):

    assert (
        sharepoint_connector.drive_id
        == "drive-001"
    )

    assert (
        sharepoint_connector.output_parent_id
        == "folder-001"
    )


def test_sharepoint_discovery(
    sharepoint_connector,
):

    sharepoint_connector.client.paginate.return_value = [
        {
            "id": "file-001",
            "name": "sample.xlsx",
            "size": 100,
            "eTag": "version-001",
            "file": {},
        },
        {
            "id": "file-002",
            "name": "notes.txt",
            "size": 50,
            "file": {},
        },
        {
            "id": "folder-002",
            "name": "Archive",
            "folder": {},
        },
    ]

    files = sharepoint_connector.list_files()

    assert len(files) == 1
    assert files[0].name == "sample.xlsx"
    assert files[0].etag == "version-001"



def test_sharepoint_source_verification(
    sharepoint_connector,
):

    item = {
        "id": "file-001",
        "name": "sample.xlsx",
        "size": 100,
        "eTag": "version-001",
        "file": {},
        "parentReference": {
            "driveId": sharepoint_connector.drive_id,
            "id": sharepoint_connector.folder_id,
        },
    }

    sharepoint_connector.client.paginate.return_value = [
        item
    ]

    source = sharepoint_connector.list_files()[0]

    sharepoint_connector.client.get_json.return_value = (
        item
    )

    assert sharepoint_connector.verify_source(source)

    # Verify that a changed remote version is rejected.
    changed_item = {
        **item,
        "eTag": "version-002",
    }

    sharepoint_connector.client.get_json.return_value = (
        changed_item
    )

    assert not sharepoint_connector.verify_source(source)

    # Verify that a moved file is rejected.
    moved_item = {
        **item,
        "parentReference": {
            "driveId": sharepoint_connector.drive_id,
            "id": "different-folder",
        },
    }

    sharepoint_connector.client.get_json.return_value = (
        moved_item
    )

    assert not sharepoint_connector.verify_source(source)

    # Verify that missing parent metadata is rejected.
    incomplete_item = {
        key: value
        for key, value in item.items()
        if key != "parentReference"
    }

    sharepoint_connector.client.get_json.return_value = (
        incomplete_item
    )

    assert not sharepoint_connector.verify_source(source)



def test_sharepoint_changed_etag(
    sharepoint_connector,
):

    item = {
        "id": "file-001",
        "name": "sample.xlsx",
        "size": 100,
        "eTag": "version-001",
        "file": {},
    }

    sharepoint_connector.client.paginate.return_value = [
        item
    ]

    source = sharepoint_connector.list_files()[0]

    sharepoint_connector.client.get_json.return_value = {
        **item,
        "eTag": "version-002",
    }

    assert not sharepoint_connector.verify_source(
        source
    )


def test_onedrive_connection():

    client = Mock()

    client.get_json.return_value = {
        "id": "folder-001",
        "folder": {},
    }

    connector = OneDriveConnector(
        SourceConfig(
            type=SourceType.ONEDRIVE,
            drive_id="drive-001",
            folder_item_id="folder-001",
        ),
        DestinationConfig(
            type=SourceType.ONEDRIVE,
            use_source_folder=True,
        ),
        client,
    )

    connector.connect()

    assert connector.folder_id == "folder-001"


def test_onedrive_configuration():

    config = load_config(
        "configs/onedrive.example.yaml"
    )

    assert config.source.type == SourceType.ONEDRIVE
