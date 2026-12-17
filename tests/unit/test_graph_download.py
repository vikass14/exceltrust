
from unittest.mock import Mock

import pytest

from exceltrust.config import (
    SourceConfig,
    DestinationConfig,
)

from exceltrust.connectors.onedrive import (
    OneDriveConnector,
)

from exceltrust.models import (
    FileMetadata,
    SourceType,
)

from exceltrust.exceptions import (
    DownloadError,
    SourceChangedError,
    RemoteIdentityError,
)

from exceltrust.governance.checksum import sha256_file


CONTENT = b"synthetic workbook content"


@pytest.fixture
def connector():

    source = SourceConfig(
        type=SourceType.ONEDRIVE,
        drive_id="drive-1",
        folder_item_id="folder-1",
    )

    destination = DestinationConfig(
        type=SourceType.ONEDRIVE,
        use_source_folder=True,
    )

    client = Mock()
    client.network.timeout_seconds = 30

    connector = OneDriveConnector(
        source,
        destination,
        client,
    )

    connector._connected = True

    return connector


@pytest.fixture
def metadata():

    return FileMetadata(
        name="test.xlsx",
        extension=".xlsx",
        size_bytes=len(CONTENT),
        source_type=SourceType.ONEDRIVE,
        drive_id="drive-1",
        remote_item_id="item-1",
        etag="version-1",
    )


@pytest.fixture
def remote_item():

    return {
        "id": "item-1",
        "name": "test.xlsx",
        "size": len(CONTENT),
        "eTag": "version-1",
        "file": {},
        "parentReference": {
            "driveId": "drive-1",
            "id": "folder-1",
        },
    }


def test_source_identity(
    connector,
    metadata,
    remote_item,
):

    connector.client.get_json.return_value = remote_item

    assert connector.verify_source(metadata)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "different-item"),
        ("name", "renamed.xlsx"),
        ("eTag", "version-2"),
        ("size", 999),
        ("file", None),
        ("parentReference", {}),
        ("remoteItem", {}),
    ],
)
def test_changed_source(
    connector,
    metadata,
    remote_item,
    field,
    value,
):

    remote_item[field] = value

    connector.client.get_json.return_value = remote_item

    assert not connector.verify_source(metadata)


def test_successful_download(
    connector,
    metadata,
    remote_item,
    tmp_path,
):

    connector.client.get_json.return_value = remote_item

    response = Mock()
    response.status_code = 200
    response.iter_content.return_value = [CONTENT]

    connector.client.request.return_value = response

    destination = tmp_path / "test.xlsx"

    result = connector.download(
        metadata,
        destination,
    )

    assert result == destination
    assert destination.read_bytes() == CONTENT
    assert metadata.sha256 == sha256_file(destination)

    response.close.assert_called_once()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"short",
        CONTENT + b"unexpected",
    ],
)
def test_invalid_download_size(
    connector,
    metadata,
    tmp_path,
    content,
):

    response = Mock()
    response.status_code = 200
    response.iter_content.return_value = [content]

    connector.client.request.return_value = response

    destination = tmp_path / "test.xlsx"

    with pytest.raises(DownloadError):

        connector._stream_download(
            metadata,
            destination,
        )

    assert not destination.exists()


def test_existing_destination_preserved(
    connector,
    metadata,
    tmp_path,
):

    destination = tmp_path / "test.xlsx"

    destination.write_bytes(b"existing content")

    with pytest.raises(DownloadError):

        connector.download(
            metadata,
            destination,
        )

    assert destination.read_bytes() == b"existing content"

    connector.client.request.assert_not_called()


def test_wrong_drive_rejected(
    connector,
    metadata,
    tmp_path,
):

    metadata.drive_id = "different-drive"

    with pytest.raises(RemoteIdentityError):

        connector.download(
            metadata,
            tmp_path / "test.xlsx",
        )

    connector.client.request.assert_not_called()


def test_source_changed_during_download(
    connector,
    metadata,
    remote_item,
    tmp_path,
):

    changed_item = {
        **remote_item,
        "eTag": "version-2",
    }

    connector.client.get_json.side_effect = [
        remote_item,
        changed_item,
    ]

    response = Mock()
    response.status_code = 200
    response.iter_content.return_value = [CONTENT]

    connector.client.request.return_value = response

    destination = tmp_path / "test.xlsx"

    with pytest.raises(SourceChangedError):

        connector.download(
            metadata,
            destination,
        )

    assert not destination.exists()
    assert metadata.sha256 is None


def test_known_checksum_mismatch(
    connector,
    metadata,
    remote_item,
    tmp_path,
):

    metadata.sha256 = "0" * 64

    connector.client.get_json.return_value = remote_item

    response = Mock()
    response.status_code = 200
    response.iter_content.return_value = [CONTENT]

    connector.client.request.return_value = response

    destination = tmp_path / "test.xlsx"

    with pytest.raises(SourceChangedError):

        connector.download(
            metadata,
            destination,
        )

    assert not destination.exists()
    assert metadata.sha256 == "0" * 64
