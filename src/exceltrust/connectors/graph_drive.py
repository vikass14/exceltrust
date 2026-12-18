"""Shared Microsoft Graph drive storage operations."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from urllib.parse import quote

from exceltrust.connectors.remote_url import (
    validate_remote_url,
)

import requests

from exceltrust.config import (
    SourceConfig,
    DestinationConfig,
    SecurityConfig,
)

from exceltrust.connectors.base import BaseConnector

from exceltrust.connectors.graph_client import GraphClient
from exceltrust.connectors.remote_folders import (
    RemoteFolderIdentity,
    RemoteFolderManager,
    plan_output_folder_name,
)

from exceltrust.connectors.remote_verification import (
    RemoteFileExpectation,
    RemotePublicationVerifier,
    RemoteVerificationEvidence,
    check_verification_capacity,
)

from exceltrust.exceptions import (
    ConnectorError,
    DownloadError,
    UploadError,
    SourceChangedError,
    UnsafeRemoteURLError,
    RemoteIdentityError,
    RemotePublicationUncertainError,
    RemoteVerificationError,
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
        self._folder_manager: RemoteFolderManager | None = None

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

    def _stream_download(self, source: FileMetadata, destination: Path) -> None:
        """Download into a new file, enforcing the expected byte count."""
        if not source.drive_id or not source.remote_item_id:
            raise RemoteIdentityError("Remote identity is incomplete.")
        if destination.exists() or destination.is_symlink():
            raise DownloadError("Download destination already exists.")
        maximum = self.security.max_file_size_mb * 1024 * 1024
        if not 0 < source.size_bytes <= maximum:
            raise DownloadError("Remote file size is outside permitted limits.")
        endpoint = self._item_endpoint(source.drive_id, source.remote_item_id) + "/content"
        response = None
        created = False
        try:
            response = self.client.request(
                "GET", endpoint, expected_status=(200, 302), stream=True,
            )
            if response.status_code == 302:
                location = response.headers.get("Location")
                response.close()
                response = None
                validate_remote_url(location)
                # Use a separate session without ambient netrc credentials.
                with requests.Session() as storage:
                    storage.trust_env = False
                    with storage.get(
                        location, stream=True,
                        timeout=self.client.network.timeout_seconds,
                        allow_redirects=False, verify=True,
                    ) as redirected:
                        created = self._write_download(redirected, source, destination)
            else:
                created = self._write_download(response, source, destination)
        except (DownloadError, UnsafeRemoteURLError, RemoteIdentityError):
            if created:
                destination.unlink(missing_ok=True)
            raise
        except Exception:
            if created:
                destination.unlink(missing_ok=True)
            raise DownloadError("Remote file transfer failed.") from None
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _write_download(response, source: FileMetadata, destination: Path) -> bool:
        if response.status_code != 200:
            raise DownloadError("Cloud download was unsuccessful.")
        created = False
        total = 0
        try:
            with destination.open("xb") as file:
                created = True
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > source.size_bytes:
                        raise DownloadError("Download exceeded expected size.")
                    file.write(chunk)
            if total != source.size_bytes:
                raise DownloadError("Downloaded size differs from metadata.")
            return True
        except Exception:
            if created:
                destination.unlink(missing_ok=True)
            raise

    def download(self, source: FileMetadata, destination: str | Path) -> Path:
        """Retrieve a source and verify its identity before and after transfer."""
        self._require_connection()
        destination = Path(destination)
        validate_filename(destination.name)
        if destination.exists() or destination.is_symlink():
            raise DownloadError("Download destination already exists.")
        if (source.drive_id != self.drive_id
                or source.source_type != self.source_config.type
                or not source.remote_item_id or not source.etag):
            raise RemoteIdentityError("Source does not belong to this connector.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not self.verify_source(source):
            raise SourceChangedError("Cloud source could not be verified before download.")
        created = False
        try:
            self._stream_download(source, destination)
            created = True
            checksum = sha256_file(destination)
            if source.sha256 is not None and source.sha256 != checksum:
                raise SourceChangedError("Downloaded content differs from known checksum.")
            if not self.verify_source(source):
                raise SourceChangedError("Cloud source could not be verified after download.")
            source.sha256 = checksum
            return destination
        except (DownloadError, SourceChangedError, RemoteIdentityError, UnsafeRemoteURLError):
            if created:
                destination.unlink(missing_ok=True)
            raise
        except Exception:
            if created:
                destination.unlink(missing_ok=True)
            raise DownloadError("Cloud file retrieval failed.") from None

    def _get_folder_manager(self) -> RemoteFolderManager:
        self._require_connection()
        if self._folder_manager is None:
            self._folder_manager = RemoteFolderManager(
                self.client, self.output_drive_id, self.output_parent_id,
                self.drive_id, self.folder_id,
            )
        elif (
            self._folder_manager.drive_id != self.output_drive_id
            or self._folder_manager.parent_id != self.output_parent_id
            or self._folder_manager.source_drive_id != self.drive_id
            or self._folder_manager.source_folder_id != self.folder_id
        ):
            raise ConnectorError("Cloud destination changed during the session.")
        return self._folder_manager

    def create_output_folder(
        self,
        prefix: str = "EXCELTRUST_OUTPUT",
    ) -> str:
        """Create a unique, independently verified output root."""
        name = plan_output_folder_name(prefix)
        return self.create_named_output_folder(name)

    def create_named_output_folder(self, name: str) -> str:
        """Create the exact timestamped root recorded in a durable intent."""
        if not isinstance(name, str) or not re.fullmatch(
            r".+_\d{8}_\d{6}_\d{6}_[0-9a-f]{8}", name
        ):
            raise ConnectorError("Output root name must be a planned timestamped name.")
        return self._get_folder_manager().create_root(name).item_id

    def create_output_subfolder(self, parent_id: str, name: str) -> str:
        """Create a child only beneath a verified session-owned folder."""
        return self._get_folder_manager().create_subfolder(parent_id, name).item_id

    def verify_output_folder(self, folder_id: str) -> RemoteFolderIdentity:
        """Return independently verified metadata for a session-owned folder."""
        return self._get_folder_manager().verify(folder_id)

    def upload(
        self, local_path: str | Path, folder_id: str,
        filename: str | None = None, *, expected_checksum: str | None = None,
    ) -> FileMetadata:
        """Publish without overwrite; verify remote bytes and version."""
        import hashlib

        self._require_connection()
        local_path = Path(local_path)
        name = validate_filename(filename or local_path.name)
        if local_path.is_symlink() or not local_path.is_file():
            raise UploadError("Output must be a regular file.")
        size = local_path.stat().st_size
        maximum = self.security.max_file_size_mb * 1024 * 1024
        if not 0 < size <= maximum:
            raise UploadError("Invalid output file size.")
        original_checksum = sha256_file(local_path)
        if expected_checksum is not None and original_checksum != expected_checksum:
            raise UploadError("Output differs from validated checksum.")
        endpoint = (
            self._item_endpoint(self.output_drive_id, folder_id)
            + f":/{encode(name)}:/createUploadSession"
        )
        try:
            folder = self._get_folder_manager().require_destination(folder_id)
        except RemoteIdentityError:
            raise UploadError("Destination folder could not be verified.") from None
        # Reserve no space, but fail before a mutation if read-back space is
        # already insufficient. The verifier reassesses immediately before GET.
        try:
            check_verification_capacity(size, max_bytes=maximum)
        except RemoteVerificationError:
            raise UploadError("Insufficient or unavailable verification storage.") from None
        with self.client.request(
            "POST", endpoint, expected_status=(200, 201),
            json={"item": {"@microsoft.graph.conflictBehavior": "fail", "name": name}},
        ) as response:
            upload_url = validate_remote_url(response.json()["uploadUrl"])

        offset = 0
        item = None
        completion_possible = False
        confirmed = False
        digest = hashlib.sha256()
        with requests.Session() as storage:
            storage.trust_env = False
            try:
                with local_path.open("rb") as file:
                    while offset < size:
                        chunk = file.read(min(self.client.network.upload_chunk_size, size - offset))
                        if not chunk:
                            raise UploadError("Output changed during upload.")
                        end = offset + len(chunk) - 1
                        digest.update(chunk)
                        if end + 1 == size:
                            if file.read(1) or digest.hexdigest() != original_checksum:
                                raise UploadError("Output changed before final upload chunk.")
                            completion_possible = True
                        with storage.put(
                            upload_url, data=chunk,
                            headers={"Content-Length": str(len(chunk)),
                                     "Content-Range": f"bytes {offset}-{end}/{size}"},
                            timeout=self.client.network.timeout_seconds,
                            allow_redirects=False, verify=True,
                        ) as response:
                            if response.status_code in (200, 201):
                                completion_possible = True
                                if end + 1 != size:
                                    raise RemotePublicationUncertainError("Unexpected early upload completion.")
                                confirmed = True
                                item = response.json()
                            elif response.status_code == 202:
                                ranges = response.json().get("nextExpectedRanges", [])
                                if (end + 1 >= size or not isinstance(ranges, list)
                                        or not ranges or not isinstance(ranges[0], str)
                                        or ranges[0].split("-")[0] != str(end + 1)):
                                    raise UploadError("Unexpected upload offset.")
                            else:
                                raise UploadError("Cloud upload failed.")
                        offset = end + 1
                if not confirmed or not isinstance(item, dict):
                    raise RemotePublicationUncertainError("Upload completion was not confirmed.")
                if sha256_file(local_path) != original_checksum:
                    raise RemoteVerificationError("Local output changed during upload.")
                metadata = self._metadata(item, self.output_drive_id)
                evidence = self.verify_published_file(
                    metadata,
                    folder,
                    expected_filename=name,
                    expected_size=size,
                    expected_checksum=original_checksum,
                )
                metadata.sha256 = evidence.sha256
                return metadata
            except Exception:
                if confirmed:
                    raise RemoteVerificationError(
                        "Remote publication reported success but verification failed; inspect destination."
                    ) from None
                if completion_possible:
                    raise RemotePublicationUncertainError(
                        "Remote publication may have occurred; inspect destination before retrying."
                    ) from None
                try:
                    with storage.delete(upload_url, timeout=30, allow_redirects=False, verify=True):
                        pass
                except requests.RequestException:
                    pass
                raise UploadError("Cloud upload failed before final chunk.") from None

    def _publication_verifier(
        self,
        max_bytes: int,
        download,
    ) -> RemotePublicationVerifier:
        return RemotePublicationVerifier(
            read_item=lambda drive, item: self.client.get_json(
                self._item_endpoint(drive, item)
            ),
            download=download,
            verify_folder=self._get_folder_manager().require_destination,
            max_bytes=max_bytes,
        )

    def verify_published_file(
        self,
        metadata: FileMetadata,
        folder: RemoteFolderIdentity,
        *,
        expected_filename: str,
        expected_size: int,
        expected_checksum: str,
    ) -> RemoteVerificationEvidence:
        """Independently read a session-owned output and verify exact bytes."""
        self._require_connection()
        if (
            not isinstance(folder, RemoteFolderIdentity)
            or metadata.drive_id != folder.drive_id
            or metadata.drive_id != self.output_drive_id
            or metadata.name != expected_filename
            or type(metadata.size_bytes) is not int
            or metadata.size_bytes != expected_size
            or metadata.source_type != self.source_config.type
            or (metadata.drive_id == self.drive_id and metadata.remote_item_id == self.folder_id)
        ):
            raise RemoteVerificationError("Uploaded identity differs from expected evidence.")
        expectation = RemoteFileExpectation(
            folder=folder, item_id=metadata.remote_item_id,
            filename=expected_filename, etag=metadata.etag,
            size_bytes=expected_size, sha256=expected_checksum,
        )
        verifier = self._publication_verifier(
            self.security.max_file_size_mb * 1024 * 1024,
            lambda path: self._stream_download(metadata, path),
        )
        evidence = verifier.verify(expectation)
        if (
            metadata.drive_id != expectation.folder.drive_id
            or metadata.remote_item_id != expectation.item_id
            or metadata.etag != expectation.etag
            or metadata.name != expectation.filename
            or metadata.size_bytes != expectation.size_bytes
            or metadata.source_type != self.source_config.type
        ):
            raise RemoteVerificationError("Upload metadata changed during verification.")
        return evidence

    def _verify_remote_item(self, source: FileMetadata, folder_id: str) -> bool:
        if not (source.drive_id and source.remote_item_id and source.etag):
            return False
        try:
            current = self.client.get_json(
                self._item_endpoint(source.drive_id, source.remote_item_id)
            )
            parent = current.get("parentReference")
            return (
                isinstance(parent, dict)
                and current.get("id") == source.remote_item_id
                and current.get("name") == source.name
                and current.get("eTag") == source.etag
                and current.get("size") == source.size_bytes
                and isinstance(current.get("file"), dict)
                and "remoteItem" not in current
                and parent.get("driveId") == source.drive_id
                and parent.get("id") == folder_id
            )
        except ConnectorError:
            return False

    def verify_source(self, source: FileMetadata) -> bool:
        if (source.drive_id != self.drive_id
                or source.source_type != self.source_config.type):
            return False
        return self._verify_remote_item(source, self.folder_id)

    def close(self) -> None:

        try:
            self.client.close()
        finally:
            self._connected = False
            self._folder_manager = None
