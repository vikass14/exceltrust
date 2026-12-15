"""Shared Microsoft Graph drive storage operations."""

from __future__ import annotations

import fnmatch
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests

from exceltrust.config import (
    SourceConfig,
    DestinationConfig,
    SecurityConfig,
)

from exceltrust.connectors.base import (
    BaseConnector,
    generate_output_folder_name,
)

from exceltrust.connectors.graph_client import GraphClient

from exceltrust.exceptions import (
    ConnectorError,
    DownloadError,
    UploadError,
    SourceChangedError,
)

from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.security import validate_filename

from exceltrust.models import FileMetadata


def encode(value: str) -> str:

    return quote(str(value), safe="")


class GraphDriveConnector(BaseConnector):
    """Common SharePoint and OneDrive storage operations."""

    def __init__(
        self,
        source: SourceConfig,
        destination: DestinationConfig,
        client: GraphClient,
        security: SecurityConfig | None = None,
    ):

        self.source_config = source
        self.destination_config = destination
        self.client = client
        self.security = security or SecurityConfig()

        self.drive_id = source.drive_id
        self.folder_id = source.folder_item_id

        self.output_drive_id = None
        self.output_parent_id = None

        self._connected = False
        self._output_folders: set[str] = set()

    def _require_connection(self) -> None:

        if not self._connected:
            raise ConnectorError(
                "Cloud connector is not connected."
            )

    def _item_endpoint(
        self,
        drive_id: str,
        item_id: str,
    ) -> str:

        return (
            f"/drives/{encode(drive_id)}"
            f"/items/{encode(item_id)}"
        )

    def _resolve_folder(
        self,
        drive_id: str,
        folder_path: str,
    ) -> str:

        path = folder_path.strip("/")

        if not path:

            endpoint = (
                f"/drives/{encode(drive_id)}/root"
            )

        else:

            segments = path.split("/")

            if any(
                segment in {"", ".", ".."}
                for segment in segments
            ):
                raise ConnectorError(
                    "Invalid cloud folder path."
                )

            encoded_path = "/".join(
                encode(segment)
                for segment in segments
            )

            endpoint = (
                f"/drives/{encode(drive_id)}"
                f"/root:/{encoded_path}"
            )

        item = self.client.get_json(endpoint)

        if "folder" not in item:
            raise ConnectorError(
                "Configured cloud path is not a folder."
            )

        return item["id"]

    def _configure_destination(self) -> None:

        if (
            self.destination_config.type
            != self.source_config.type
        ):
            raise ConnectorError(
                "Mixed storage connectors are not yet supported."
            )

        if self.destination_config.use_source_folder:

            self.output_drive_id = self.drive_id
            self.output_parent_id = self.folder_id

        else:

            self.output_drive_id = (
                self.destination_config.drive_id
            )

            self.output_parent_id = (
                self.destination_config.folder_item_id
            )

        if not (
            self.output_drive_id
            and self.output_parent_id
        ):
            raise ConnectorError(
                "Cloud destination is incomplete."
            )

        if self.source_config.recursive:
            raise ConnectorError(
                "Recursive cloud ingestion is disabled "
                "until destination ancestry checks exist."
            )

        for drive, folder in (
            (self.drive_id, self.folder_id),
            (
                self.output_drive_id,
                self.output_parent_id,
            ),
        ):

            item = self.client.get_json(
                self._item_endpoint(drive, folder)
            )

            if "folder" not in item:
                raise ConnectorError(
                    "Configured cloud item is not a folder."
                )

        self._connected = True

    def _metadata(
        self,
        item: dict,
        drive_id: str,
    ) -> FileMetadata:

        name = item["name"]

        validate_filename(name)

        return FileMetadata(
            name=name,
            extension=Path(name).suffix.lower(),
            size_bytes=item.get("size", 0),
            source_type=self.source_config.type,
            remote_item_id=item["id"],
            drive_id=drive_id,
            etag=item.get("eTag"),
            created_at=item.get("createdDateTime"),
            modified_at=item.get("lastModifiedDateTime"),
        )

    def list_files(self) -> list[FileMetadata]:

        self._require_connection()

        endpoint = (
            self._item_endpoint(
                self.drive_id,
                self.folder_id,
            )
            + "/children"
        )

        files = []

        for item in self.client.paginate(endpoint):

            if "file" not in item:
                continue

            if "remoteItem" in item:
                continue

            name = item["name"]

            if (
                Path(name).suffix.lower()
                not in self.source_config.extensions
            ):
                continue

            if any(
                fnmatch.fnmatch(
                    name.lower(),
                    pattern.lower(),
                )
                for pattern
                in self.source_config.exclude_patterns
            ):
                continue

            files.append(
                self._metadata(item, self.drive_id)
            )

        return sorted(
            files,
            key=lambda item: item.name.lower(),
        )

    def _stream_download(
        self,
        source: FileMetadata,
        destination: Path,
    ) -> None:

        endpoint = (
            self._item_endpoint(
                source.drive_id,
                source.remote_item_id,
            )
            + "/content"
        )

        maximum = (
            self.security.max_file_size_mb
            * 1024 * 1024
        )

        if source.size_bytes > maximum:
            raise DownloadError(
                "Remote file exceeds configured size limit."
            )

        response = self.client.request(
            "GET",
            endpoint,
            expected_status=(200, 302),
            stream=True,
        )

        created = False

        try:

            if response.status_code == 302:

                location = response.headers.get("Location")

                response.close()

                if not location:
                    raise DownloadError(
                        "Download location is missing."
                    )

                parsed = urlsplit(location)

                if (
                    parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                ):
                    raise DownloadError(
                        "Unsafe cloud download URL."
                    )

                # Do not forward the Graph bearer token.
                response = requests.get(
                    location,
                    stream=True,
                    timeout=self.client.network.timeout_seconds,
                    allow_redirects=False,
                )

            if response.status_code != 200:
                raise DownloadError(
                    "Cloud download was unsuccessful."
                )

            total = 0

            with destination.open("xb") as file:

                created = True

                for chunk in response.iter_content(
                    chunk_size=1024 * 1024
                ):

                    if not chunk:
                        continue

                    total += len(chunk)

                    if total > maximum:
                        raise DownloadError(
                            "Download exceeded size limit."
                        )

                    file.write(chunk)

            if total != source.size_bytes:
                raise DownloadError(
                    "Downloaded size differs from metadata."
                )

        except Exception:

            if created:
                destination.unlink(missing_ok=True)

            raise

        finally:

            response.close()

    def download(
        self,
        source: FileMetadata,
        destination: str | Path,
    ) -> Path:

        self._require_connection()

        destination = Path(destination)

        validate_filename(destination.name)

        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        if not self.verify_source(source):
            raise SourceChangedError(
                "Cloud source changed before download."
            )

        created = False

        try:

            self._stream_download(
                source,
                destination,
            )

            created = True

            if not self.verify_source(source):
                raise SourceChangedError(
                    "Cloud source changed during download."
                )

            source.sha256 = sha256_file(destination)

            return destination

        except Exception:

            if created:
                destination.unlink(missing_ok=True)

            raise DownloadError(
                "Cloud file retrieval failed."
            ) from None

    def create_output_folder(
        self,
        prefix: str = "EXCELTRUST_OUTPUT",
    ) -> str:

        self._require_connection()

        name = generate_output_folder_name(
            validate_filename(prefix)
        )

        endpoint = (
            self._item_endpoint(
                self.output_drive_id,
                self.output_parent_id,
            )
            + "/children"
        )

        with self.client.request(
            "POST",
            endpoint,
            expected_status=(201,),
            json={
                "name": name,
                "folder": {},
                "@microsoft.graph.conflictBehavior": "fail",
            },
        ) as response:

            item = response.json()

        folder_id = item["id"]

        self._output_folders.add(folder_id)

        return folder_id

    def upload(
        self,
        local_path: str | Path,
        folder_id: str,
        filename: str | None = None,
    ) -> FileMetadata:

        self._require_connection()

        if folder_id not in self._output_folders:
            raise UploadError(
                "Destination was not created by this connector."
            )

        local_path = Path(local_path)

        name = validate_filename(
            filename or local_path.name
        )

        size = local_path.stat().st_size

        maximum = (
            self.security.max_file_size_mb
            * 1024 * 1024
        )

        if size <= 0 or size > maximum:
            raise UploadError(
                "Invalid output file size."
            )

        original_checksum = sha256_file(local_path)

        endpoint = (
            self._item_endpoint(
                self.output_drive_id,
                folder_id,
            )
            + f":/{encode(name)}:/createUploadSession"
        )

        with self.client.request(
            "POST",
            endpoint,
            expected_status=(200, 201),
            json={
                "item": {
                    "@microsoft.graph.conflictBehavior": "fail",
                    "name": name,
                }
            },
        ) as response:

            upload_url = response.json()["uploadUrl"]

        parsed = urlsplit(upload_url)

        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise UploadError(
                "Unsafe upload session URL."
            )

        offset = 0
        item = None

        try:

            with local_path.open("rb") as file:

                while offset < size:

                    chunk = file.read(
                        self.client.network.upload_chunk_size
                    )

                    if not chunk:
                        raise UploadError(
                            "Output changed during upload."
                        )

                    end = offset + len(chunk) - 1

                    # The upload URL is preauthenticated.
                    # Never attach the Graph access token.
                    with requests.put(
                        upload_url,
                        data=chunk,
                        headers={
                            "Content-Length": str(len(chunk)),
                            "Content-Range": (
                                f"bytes {offset}-{end}/{size}"
                            ),
                        },
                        timeout=(
                            self.client.network.timeout_seconds
                        ),
                        allow_redirects=False,
                    ) as response:

                        if response.status_code in (200, 201):

                            if end + 1 != size:
                                raise UploadError(
                                    "Unexpected upload completion."
                                )

                            item = response.json()

                        elif response.status_code == 202:

                            ranges = response.json().get(
                                "nextExpectedRanges", []
                            )

                            if (
                                end + 1 >= size
                                or not ranges
                                or ranges[0].split("-")[0]
                                != str(end + 1)
                            ):
                                raise UploadError(
                                    "Unexpected upload offset."
                                )

                        else:

                            raise UploadError(
                                "Cloud upload failed."
                            )

                    offset = end + 1

            if item is None:
                raise UploadError(
                    "Upload completion was not confirmed."
                )

            if sha256_file(local_path) != original_checksum:
                raise UploadError(
                    "Local output changed during upload."
                )

            metadata = self._metadata(
                item,
                self.output_drive_id,
            )

            if metadata.size_bytes != size:
                raise UploadError(
                    "Uploaded size verification failed."
                )

            # Verify uploaded content by downloading it
            # into a separate temporary directory.
            import tempfile

            with tempfile.TemporaryDirectory() as directory:

                verification_path = (
                    Path(directory) / name
                )

                self._stream_download(
                    metadata,
                    verification_path,
                )

                remote_checksum = sha256_file(
                    verification_path
                )

                if remote_checksum != original_checksum:
                    raise UploadError(
                        "Uploaded checksum verification failed."
                    )

            metadata.sha256 = remote_checksum

            return metadata

        except Exception:

            # Cancel an unfinished session where possible.
            if item is None:

                try:

                    with requests.delete(
                        upload_url,
                        timeout=30,
                        allow_redirects=False,
                    ):
                        pass

                except requests.RequestException:
                    pass

            raise UploadError(
                "Cloud publication or verification failed. "
                "Inspect the destination before retrying."
            ) from None

    def verify_source(
        self,
        source: FileMetadata,
    ) -> bool:

        if not (
            source.drive_id
            and source.remote_item_id
            and source.etag
        ):
            return False

        try:

            current = self.client.get_json(
                self._item_endpoint(
                    source.drive_id,
                    source.remote_item_id,
                )
            )

            return (
                current.get("eTag") == source.etag
                and current.get("size") == source.size_bytes
            )

        except ConnectorError:
            return False

    def close(self) -> None:

        self.client.close()
        self._connected = False
