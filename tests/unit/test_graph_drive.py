"""Microsoft Graph drive connector tests against a mocked Graph API."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
import responses

from exceltrust.authentication.token_manager import TokenManager
from exceltrust.config import (
    DestinationConfig,
    NetworkConfig,
    SourceConfig,
)
from exceltrust.connectors.graph_client import GraphClient
from exceltrust.connectors.onedrive import OneDriveConnector
from exceltrust.exceptions import (
    ConnectorError,
    DownloadError,
    SourceChangedError,
    UploadError,
)
from exceltrust.governance.checksum import sha256_bytes
from exceltrust.models import SourceType

GRAPH = "https://graph.microsoft.com/v1.0"
ITEM = f"{GRAPH}/drives/drive-1/items"
CDN = "https://cdn.example.net/file"
UPLOAD_URL = "https://upload.example.net/session-1"
CONTENT = b"PK" + b"x" * 998
CONTENT_SIZE = len(CONTENT)


@pytest.fixture
def client():

    authenticator = Mock()
    authenticator.acquire_token.return_value = {
        "access_token": "synthetic-token",
        "expires_in": 3600,
    }

    graph = GraphClient(
        TokenManager(authenticator),
        NetworkConfig(max_retries=0, retry_min_seconds=0.001),
    )

    yield graph

    graph.close()


def make_connector(client, folder_item_id="folder-in", folder_path=None):

    return OneDriveConnector(
        SourceConfig(
            type=SourceType.ONEDRIVE,
            drive_id="drive-1",
            folder_item_id=folder_item_id,
            folder_path=folder_path,
            extensions=[".xlsx"],
        ),
        DestinationConfig(
            type=SourceType.ONEDRIVE,
            drive_id="drive-1",
            folder_item_id="folder-out",
        ),
        client,
    )


def add_folders(mock=responses):

    for folder in ("folder-in", "folder-out"):
        mock.get(f"{ITEM}/{folder}", json={"id": folder, "folder": {}})


@pytest.fixture
def connector(client):

    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        add_folders(mock)
        connector = make_connector(client)
        connector.connect()
        yield connector, mock


def file_item(name="data.xlsx", etag="e1", size=CONTENT_SIZE, item_id="f1"):

    return {
        "id": item_id,
        "name": name,
        "size": size,
        "eTag": etag,
        "file": {},
    }


# ---------------------------------------------------------------- connect


@responses.activate
def test_connect_resolves_folder_path(client):

    responses.get(
        f"{GRAPH}/drives/drive-1/root:/Reports/2025%20Q1",
        json={"id": "folder-in", "folder": {}},
    )
    add_folders()

    connector = make_connector(
        client,
        folder_item_id=None,
        folder_path="/Reports/2025 Q1/",
    )
    connector.connect()

    assert connector.folder_id == "folder-in"


@responses.activate
def test_connect_with_root_folder(client):

    responses.get(f"{GRAPH}/drives/drive-1/root", json={"id": "folder-in", "folder": {}})
    add_folders()

    connector = make_connector(client, folder_item_id=None, folder_path="")
    connector.connect()

    assert connector.folder_id == "folder-in"


@pytest.mark.parametrize("path", ["a/../b", "a//b", "./a"])
def test_connect_rejects_traversal_in_folder_path(client, path):

    connector = make_connector(client, folder_item_id=None, folder_path=path)

    with pytest.raises(ConnectorError):
        connector.connect()


@responses.activate
def test_connect_rejects_file_as_folder(client):

    responses.get(f"{ITEM}/folder-in", json={"id": "folder-in", "file": {}})
    responses.get(f"{ITEM}/folder-out", json={"id": "folder-out", "folder": {}})

    with pytest.raises(ConnectorError):
        make_connector(client).connect()


def test_operations_require_connection(client):

    connector = make_connector(client)

    with pytest.raises(ConnectorError):
        connector.list_files()


# ---------------------------------------------------------------- listing


def test_list_files_filters_and_sorts(connector):

    connector, mock = connector

    mock.get(
        f"{ITEM}/folder-in/children",
        json={
            "value": [
                file_item("b.xlsx", item_id="2"),
                file_item("A.xlsx", item_id="1"),
                file_item("notes.docx", item_id="3"),
                file_item("~$lock.xlsx", item_id="4"),
                {"id": "5", "name": "sub", "folder": {}},
                {**file_item("shared.xlsx", item_id="6"), "remoteItem": {}},
            ]
        },
    )

    names = [item.name for item in connector.list_files()]

    assert names == ["A.xlsx", "b.xlsx"]


# --------------------------------------------------------------- download


def metadata(connector, etag="e1"):

    return connector._metadata(file_item(etag=etag), "drive-1")


def test_download_follows_redirect_without_bearer_token(connector, tmp_path):

    connector, mock = connector

    mock.get(f"{ITEM}/f1", json=file_item())
    mock.get(f"{ITEM}/f1/content", status=302, headers={"Location": CDN})
    mock.get(CDN, body=CONTENT)

    source = metadata(connector)
    path = connector.download(source, tmp_path / "data.xlsx")

    assert path.read_bytes() == CONTENT
    assert source.sha256 == sha256_bytes(CONTENT)

    cdn_call = next(call for call in mock.calls if call.request.url == CDN)

    assert "Authorization" not in cdn_call.request.headers


def test_download_refuses_changed_source(connector, tmp_path):

    connector, mock = connector

    mock.get(f"{ITEM}/f1", json=file_item(etag="e2"))

    with pytest.raises(SourceChangedError):
        connector.download(metadata(connector), tmp_path / "data.xlsx")

    assert not (tmp_path / "data.xlsx").exists()


@pytest.mark.parametrize(
    "location",
    ["http://cdn.example.net/file", "https://user:pw@cdn.example.net/f", None],
)
def test_download_refuses_unsafe_redirect(connector, tmp_path, location):

    connector, mock = connector

    mock.get(f"{ITEM}/f1", json=file_item())
    headers = {"Location": location} if location else {}
    mock.get(f"{ITEM}/f1/content", status=302, headers=headers)

    with pytest.raises(DownloadError):
        connector.download(metadata(connector), tmp_path / "data.xlsx")

    assert not (tmp_path / "data.xlsx").exists()


def test_download_detects_truncated_content(connector, tmp_path):

    connector, mock = connector

    mock.get(f"{ITEM}/f1", json=file_item())
    mock.get(f"{ITEM}/f1/content", body=CONTENT[:-10])

    with pytest.raises(DownloadError):
        connector.download(metadata(connector), tmp_path / "data.xlsx")

    assert not (tmp_path / "data.xlsx").exists()


def test_download_enforces_size_limit(connector, tmp_path):

    connector, _ = connector

    source = connector._metadata(
        file_item(size=10 * 1024**3),
        "drive-1",
    )

    with pytest.raises(DownloadError):
        connector._stream_download(source, tmp_path / "big.xlsx")


def test_verify_source_without_etag_is_false(connector):

    connector, _ = connector

    source = metadata(connector)
    source.etag = None

    assert not connector.verify_source(source)


# ----------------------------------------------------------------- upload


@pytest.fixture
def output_file(tmp_path):

    path = tmp_path / "out.xlsx"
    path.write_bytes(CONTENT)

    return path


def add_output_folder(mock):

    mock.post(
        f"{ITEM}/folder-out/children",
        status=201,
        json={"id": "run-folder", "folder": {}},
    )


def add_upload_session(mock):

    mock.post(
        f"{ITEM}/run-folder:/out.xlsx:/createUploadSession",
        json={"uploadUrl": UPLOAD_URL},
    )


def test_create_output_folder_fails_on_conflict(connector):

    connector, mock = connector
    add_output_folder(mock)

    folder_id = connector.create_output_folder()

    body = json.loads(mock.calls[-1].request.body)

    assert folder_id == "run-folder"
    assert body["@microsoft.graph.conflictBehavior"] == "fail"
    assert body["name"].startswith("EXCELTRUST_OUTPUT")


def test_upload_verifies_by_downloading_again(connector, output_file):

    connector, mock = connector
    add_output_folder(mock)
    add_upload_session(mock)

    uploaded = file_item("out.xlsx", item_id="u1")
    mock.put(UPLOAD_URL, status=201, json=uploaded)
    mock.get(f"{ITEM}/u1/content", body=CONTENT)

    folder = connector.create_output_folder()
    result = connector.upload(output_file, folder)

    assert result.sha256 == sha256_bytes(CONTENT)

    put = next(call for call in mock.calls if call.request.url == UPLOAD_URL)

    assert "Authorization" not in put.request.headers
    assert put.request.headers["Content-Range"] == (
        f"bytes 0-{len(CONTENT) - 1}/{len(CONTENT)}"
    )


def test_upload_detects_corrupted_remote_copy(connector, output_file):

    connector, mock = connector
    add_output_folder(mock)
    add_upload_session(mock)

    mock.put(UPLOAD_URL, status=201, json=file_item("out.xlsx", item_id="u1"))
    mock.get(f"{ITEM}/u1/content", body=b"PK" + b"y" * 998)
    mock.delete(UPLOAD_URL)

    folder = connector.create_output_folder()

    with pytest.raises(UploadError):
        connector.upload(output_file, folder)


def test_upload_cancels_session_on_failure(connector, output_file):

    connector, mock = connector
    add_output_folder(mock)
    add_upload_session(mock)

    mock.put(UPLOAD_URL, status=500)
    cancel = mock.delete(UPLOAD_URL)

    folder = connector.create_output_folder()

    with pytest.raises(UploadError):
        connector.upload(output_file, folder)

    assert cancel.call_count == 1


def test_upload_rejects_unsafe_session_url(connector, output_file):

    connector, mock = connector
    add_output_folder(mock)
    mock.post(
        f"{ITEM}/run-folder:/out.xlsx:/createUploadSession",
        json={"uploadUrl": "http://upload.example.net/s"},
    )

    folder = connector.create_output_folder()

    with pytest.raises(UploadError):
        connector.upload(output_file, folder)


def test_upload_only_into_own_folders(connector, output_file):

    connector, _ = connector

    with pytest.raises(UploadError):
        connector.upload(output_file, "someone-elses-folder")


def test_upload_rejects_empty_file(connector, tmp_path):

    connector, mock = connector
    add_output_folder(mock)

    empty = tmp_path / "empty.xlsx"
    empty.write_bytes(b"")

    folder = connector.create_output_folder()

    with pytest.raises(UploadError):
        connector.upload(empty, folder)
