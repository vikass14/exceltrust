"""Cloud upload integrity and failure-handling tests."""

from hashlib import sha256
from unittest.mock import Mock, MagicMock

import pytest
import requests

from exceltrust.config import (
    SourceConfig,
    DestinationConfig,
)

from exceltrust.models import SourceType

from exceltrust.connectors.onedrive import (
    OneDriveConnector,
)

from exceltrust.exceptions import (
    UploadError,
    UnsafeRemoteURLError,
    RemotePublicationUncertainError,
    RemoteVerificationError,
)


# ============================================================
# SYNTHETIC TEST DATA
# ============================================================

CONTENT = b"synthetic workbook content"

CHECKSUM = sha256(CONTENT).hexdigest()

UPLOAD_URL = (
    "https://tenant.sharepoint.com/upload"
    "?token=synthetic"
)

FOLDER_ID = "output-folder-1"

DRIVE_ID = "drive-1"

SOURCE_FOLDER_ID = "source-folder-1"

UPLOADED_ITEM_ID = "uploaded-item-1"


# ============================================================
# HELPERS
# ============================================================

def make_response(status_code, payload=None):

    response = MagicMock()

    response.status_code = status_code
    response.json.return_value = payload

    response.__enter__.return_value = response
    response.__exit__.return_value = False

    return response


def remote_item():

    return {
        "id": UPLOADED_ITEM_ID,
        "name": "output.xlsx",
        "size": len(CONTENT),
        "eTag": "version-1",
        "file": {},
        "parentReference": {
            "driveId": DRIVE_ID,
            "id": FOLDER_ID,
        },
    }


# ============================================================
# FIXTURES
# ============================================================

@pytest.fixture
def local_file(tmp_path):

    path = tmp_path / "output.xlsx"

    path.write_bytes(CONTENT)

    return path


@pytest.fixture
def connector():

    source = SourceConfig(
        type=SourceType.ONEDRIVE,
        drive_id=DRIVE_ID,
        folder_item_id=SOURCE_FOLDER_ID,
    )

    destination = DestinationConfig(
        type=SourceType.ONEDRIVE,
        use_source_folder=True,
    )

    client = Mock()

    client.network.timeout_seconds = 30

    client.network.upload_chunk_size = (
        5 * 1024 * 1024
    )

    # Keep folder evidence separate from uploaded-file metadata so that
    # file-specific fault injection cannot corrupt the folder checks.
    parent_endpoint = f"/drives/{DRIVE_ID}/items/{SOURCE_FOLDER_ID}"
    folder_endpoint = f"/drives/{DRIVE_ID}/items/{FOLDER_ID}"
    file_endpoint = f"/drives/{DRIVE_ID}/items/{UPLOADED_ITEM_ID}"

    folders = {
        parent_endpoint: {
            "id": SOURCE_FOLDER_ID,
            "name": "source",
            "folder": {},
            "parentReference": {
                "driveId": DRIVE_ID,
                "id": "drive-root",
            },
        },
    }

    client.file_get = Mock(return_value=remote_item())

    def get_json(endpoint):

        if endpoint in folders:
            return folders[endpoint]

        if endpoint == file_endpoint:
            return client.file_get(endpoint)

        raise AssertionError("Unexpected Graph GET endpoint")

    def create_folder(method, endpoint, **kwargs):

        assert method == "POST"
        assert endpoint == parent_endpoint + "/children"
        assert kwargs["expected_status"] == (201,)

        payload = kwargs["json"]
        assert payload["folder"] == {}
        assert payload["@microsoft.graph.conflictBehavior"] == "fail"

        folder = {
            "id": FOLDER_ID,
            "name": payload["name"],
            "folder": {},
            "parentReference": {
                "driveId": DRIVE_ID,
                "id": SOURCE_FOLDER_ID,
            },
        }

        folders[folder_endpoint] = folder

        return make_response(201, folder.copy())

    client.get_json.side_effect = get_json
    client.request.side_effect = create_folder

    instance = OneDriveConnector(
        source,
        destination,
        client,
    )

    instance._connected = True

    instance.output_drive_id = DRIVE_ID

    instance.output_parent_id = SOURCE_FOLDER_ID

    # Use the real public folder creation API. The production registry
    # is populated only after the mocked POST and independent GET checks.
    assert instance.create_output_folder("TEST") == FOLDER_ID

    # The upload tests must observe only requests made after setup.
    client.request.reset_mock()
    client.request.side_effect = None
    client.request.return_value = make_response(
        200,
        {"uploadUrl": UPLOAD_URL},
    )

    client.get_json.reset_mock()
    client.file_get.reset_mock()

    return instance


@pytest.fixture
def storage(monkeypatch):

    session = MagicMock()

    session.__enter__.return_value = session
    session.__exit__.return_value = False

    session.put.return_value = make_response(
        201,
        remote_item(),
    )

    session.delete.return_value = make_response(
        204
    )

    factory = Mock(return_value=session)

    monkeypatch.setattr(
        "exceltrust.connectors.graph_drive.requests.Session",
        factory,
    )

    return session


@pytest.fixture
def verified_download(connector, monkeypatch):

    def download(metadata, destination):

        destination.write_bytes(CONTENT)

    mocked_download = Mock(side_effect=download)

    monkeypatch.setattr(
        connector,
        "_stream_download",
        mocked_download,
    )

    return mocked_download


# ============================================================
# SUCCESSFUL PUBLICATION
# ============================================================

def test_successful_upload(
    connector,
    local_file,
    storage,
    verified_download,
):

    result = connector.upload(
        local_file,
        FOLDER_ID,
        expected_checksum=CHECKSUM,
    )

    assert result.name == "output.xlsx"

    assert result.size_bytes == len(CONTENT)

    assert result.sha256 == CHECKSUM

    assert result.remote_item_id == "uploaded-item-1"

    assert result.drive_id == DRIVE_ID

    assert result.etag == "version-1"

    # Uploaded-file checks remain exactly two. Folder and parent checks
    # are performed before upload and both before and after read-back.
    assert connector.client.file_get.call_count == 2

    folder_endpoint = f"/drives/{DRIVE_ID}/items/{FOLDER_ID}"
    parent_endpoint = f"/drives/{DRIVE_ID}/items/{SOURCE_FOLDER_ID}"
    file_endpoint = f"/drives/{DRIVE_ID}/items/{UPLOADED_ITEM_ID}"

    assert [
        call.args[0]
        for call in connector.client.get_json.call_args_list
    ] == [
        folder_endpoint,
        parent_endpoint,
        folder_endpoint,
        parent_endpoint,
        file_endpoint,
        file_endpoint,
        folder_endpoint,
        parent_endpoint,
    ]

    verified_download.assert_called_once()

    verification_path = verified_download.call_args.args[1]
    assert not verification_path.parent.exists()

    storage.delete.assert_not_called()


def test_multiple_upload_chunks(
    connector,
    local_file,
    storage,
    verified_download,
):

    # Small chunks are used only to exercise the loop.
    # Real Graph chunks must follow its size requirements.

    connector.client.network.upload_chunk_size = 10

    storage.put.side_effect = [
        make_response(
            202,
            {"nextExpectedRanges": ["10-"]},
        ),
        make_response(
            202,
            {"nextExpectedRanges": ["20-"]},
        ),
        make_response(
            201,
            remote_item(),
        ),
    ]

    result = connector.upload(
        local_file,
        FOLDER_ID,
    )

    assert result.sha256 == CHECKSUM

    assert storage.put.call_count == 3

    calls = storage.put.call_args_list

    expected_ranges = [
        f"bytes 0-9/{len(CONTENT)}",
        f"bytes 10-19/{len(CONTENT)}",
        f"bytes 20-{len(CONTENT)-1}/{len(CONTENT)}",
    ]

    actual_ranges = [
        call.kwargs["headers"]["Content-Range"]
        for call in calls
    ]

    assert actual_ranges == expected_ranges

    uploaded_bytes = b"".join(
        call.kwargs["data"]
        for call in calls
    )

    assert uploaded_bytes == CONTENT

    storage.delete.assert_not_called()


# ============================================================
# LOCAL FILE VALIDATION
# ============================================================

def test_expected_checksum_mismatch(
    connector,
    local_file,
    storage,
):

    with pytest.raises(UploadError):

        connector.upload(
            local_file,
            FOLDER_ID,
            expected_checksum="0" * 64,
        )

    connector.client.request.assert_not_called()

    storage.put.assert_not_called()


def test_empty_file_rejected(
    connector,
    local_file,
    storage,
):

    local_file.write_bytes(b"")

    with pytest.raises(UploadError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    connector.client.request.assert_not_called()


def test_missing_file_rejected(
    connector,
    tmp_path,
    storage,
):

    with pytest.raises(UploadError):

        connector.upload(
            tmp_path / "missing.xlsx",
            FOLDER_ID,
        )

    connector.client.request.assert_not_called()


def test_unregistered_folder_rejected(
    connector,
    local_file,
    storage,
):

    with pytest.raises(UploadError):

        connector.upload(
            local_file,
            "unregistered-folder",
        )

    connector.client.request.assert_not_called()


def test_symbolic_link_rejected(
    connector,
    local_file,
    tmp_path,
    storage,
):

    link = tmp_path / "linked.xlsx"

    link.symlink_to(local_file)

    with pytest.raises(UploadError):

        connector.upload(
            link,
            FOLDER_ID,
        )

    connector.client.request.assert_not_called()


# ============================================================
# REMOTE URL SECURITY
# ============================================================

def test_untrusted_upload_url(
    connector,
    local_file,
    storage,
):

    connector.client.request.return_value = (
        make_response(
            200,
            {
                "uploadUrl": (
                    "https://evil.example/upload"
                )
            },
        )
    )

    with pytest.raises(UnsafeRemoteURLError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.put.assert_not_called()

    storage.delete.assert_not_called()


def test_secure_storage_connection(
    connector,
    local_file,
    storage,
    verified_download,
):

    connector.upload(
        local_file,
        FOLDER_ID,
    )

    assert storage.trust_env is False

    kwargs = storage.put.call_args.kwargs

    assert kwargs["verify"] is True

    assert kwargs["allow_redirects"] is False

    assert kwargs["timeout"] == 30

    assert "Authorization" not in kwargs["headers"]

    assert "Cookie" not in kwargs["headers"]


# ============================================================
# UPLOAD OFFSET VALIDATION
# ============================================================

@pytest.mark.parametrize(
    "ranges",
    [
        [],
        ["0-"],
        ["999-"],
        None,
        [123],
    ],
)
def test_invalid_upload_offset(
    connector,
    local_file,
    storage,
    ranges,
):

    connector.client.network.upload_chunk_size = 10

    storage.put.return_value = make_response(
        202,
        {"nextExpectedRanges": ranges},
    )

    with pytest.raises(UploadError) as error:

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    assert type(error.value) is UploadError

    storage.put.assert_called_once()

    storage.delete.assert_called_once()


# ============================================================
# NETWORK FAILURE AND PUBLICATION UNCERTAINTY
# ============================================================

def test_nonfinal_chunk_timeout(
    connector,
    local_file,
    storage,
):

    connector.client.network.upload_chunk_size = 10

    storage.put.side_effect = requests.Timeout(
        "Synthetic network timeout"
    )

    with pytest.raises(UploadError) as error:

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    assert type(error.value) is UploadError

    storage.put.assert_called_once()

    storage.delete.assert_called_once()


def test_final_chunk_timeout(
    connector,
    local_file,
    storage,
):

    storage.put.side_effect = requests.Timeout(
        "Synthetic final chunk timeout"
    )

    with pytest.raises(
        RemotePublicationUncertainError
    ):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.put.assert_called_once()

    storage.delete.assert_not_called()


def test_unexpected_early_completion(
    connector,
    local_file,
    storage,
):

    connector.client.network.upload_chunk_size = 10

    storage.put.return_value = make_response(
        201,
        remote_item(),
    )

    with pytest.raises(
        RemotePublicationUncertainError
    ):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.delete.assert_not_called()


def test_final_chunk_not_confirmed(
    connector,
    local_file,
    storage,
):

    storage.put.return_value = make_response(
        202,
        {"nextExpectedRanges": ["0-"]},
    )

    with pytest.raises(
        RemotePublicationUncertainError
    ):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.delete.assert_not_called()


def test_malformed_completion_response(
    connector,
    local_file,
    storage,
):

    response = make_response(201)

    response.json.side_effect = ValueError(
        "Invalid JSON"
    )

    storage.put.return_value = response

    with pytest.raises(RemoteVerificationError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.delete.assert_not_called()


# ============================================================
# REMOTE IDENTITY AND CHECKSUM VERIFICATION
# ============================================================

def test_remote_checksum_mismatch(
    connector,
    local_file,
    storage,
    monkeypatch,
):

    def corrupted_download(metadata, destination):

        destination.write_bytes(
            b"x" * len(CONTENT)
        )

    monkeypatch.setattr(
        connector,
        "_stream_download",
        corrupted_download,
    )

    with pytest.raises(RemoteVerificationError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.delete.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "different-item"),
        ("name", "different.xlsx"),
        ("size", 999),
        ("eTag", "different-version"),
        ("file", None),
        (
            "parentReference",
            {
                "driveId": DRIVE_ID,
                "id": "different-folder",
            },
        ),
        (
            "parentReference",
            {
                "driveId": "different-drive",
                "id": FOLDER_ID,
            },
        ),
    ],
)
def test_remote_identity_mismatch(
    connector,
    local_file,
    storage,
    verified_download,
    field,
    value,
):

    changed = remote_item()

    changed[field] = value

    connector.client.file_get.return_value = changed

    with pytest.raises(RemoteVerificationError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    verified_download.assert_not_called()

    storage.delete.assert_not_called()


def test_remote_version_changes_after_download(
    connector,
    local_file,
    storage,
    verified_download,
):

    changed = remote_item()

    changed["eTag"] = "version-2"

    connector.client.file_get.side_effect = [
        remote_item(),
        changed,
    ]

    with pytest.raises(RemoteVerificationError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    verified_download.assert_called_once()

    storage.delete.assert_not_called()


def test_remote_verification_download_failure(
    connector,
    local_file,
    storage,
    verified_download,
):

    verified_download.side_effect = requests.Timeout(
        "Synthetic verification timeout"
    )

    with pytest.raises(RemoteVerificationError):

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    storage.delete.assert_not_called()


# ============================================================
# OVERWRITE PROTECTION
# ============================================================

def test_upload_requests_no_overwrite(
    connector,
    local_file,
    storage,
    verified_download,
):

    connector.upload(
        local_file,
        FOLDER_ID,
    )

    call = connector.client.request.call_args

    assert call.args[0] == "POST"

    assert call.args[1].endswith(
        "/createUploadSession"
    )

    assert (
        call.kwargs["json"]["item"][
            "@microsoft.graph.conflictBehavior"
        ]
        == "fail"
    )


# ============================================================
# SENSITIVE INFORMATION PROTECTION
# ============================================================

def test_upload_error_does_not_expose_token(
    connector,
    local_file,
    storage,
):

    storage.put.side_effect = requests.Timeout(
        "https://tenant.sharepoint.com/upload"
        "?token=private-synthetic-secret"
    )

    with pytest.raises(
        RemotePublicationUncertainError
    ) as error:

        connector.upload(
            local_file,
            FOLDER_ID,
        )

    assert (
        "private-synthetic-secret"
        not in str(error.value)
    )


def test_verification_capacity_shortage_prevents_upload(
    connector,
    local_file,
    storage,
    monkeypatch,
):

    monkeypatch.setattr(
        "exceltrust.connectors.remote_verification.shutil.disk_usage",
        Mock(return_value=Mock(free=0)),
    )

    with pytest.raises(UploadError):

        connector.upload(local_file, FOLDER_ID)

    connector.client.request.assert_not_called()
    storage.put.assert_not_called()


def test_verification_capacity_shortage_after_confirmed_upload(
    connector,
    local_file,
    storage,
    verified_download,
    monkeypatch,
):

    monkeypatch.setattr(
        "exceltrust.connectors.remote_verification.shutil.disk_usage",
        Mock(side_effect=[Mock(free=1024 ** 3), Mock(free=0)]),
    )

    with pytest.raises(RemoteVerificationError):

        connector.upload(local_file, FOLDER_ID)

    storage.put.assert_called_once()
    verified_download.assert_not_called()
    storage.delete.assert_not_called()
