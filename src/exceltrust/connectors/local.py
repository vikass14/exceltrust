"""Local filesystem storage connector."""

from __future__ import annotations

import fnmatch
import shutil
from datetime import datetime, timezone
from pathlib import Path

from exceltrust.config import (
    SourceConfig,
    DestinationConfig,
    SecurityConfig,
)

from exceltrust.connectors.base import (
    BaseConnector,
    generate_output_folder_name,
)

from exceltrust.exceptions import (
    ConnectorError,
    DownloadError,
    UploadError,
    SourceChangedError,
)

from exceltrust.governance.checksum import sha256_file

from exceltrust.governance.security import (
    ensure_within_directory,
    safe_join,
    validate_filename,
)

from exceltrust.models import FileMetadata, SourceType


class LocalConnector(BaseConnector):
    """Read and publish files using the local filesystem."""

    def __init__(
        self,
        source: SourceConfig,
        destination: DestinationConfig,
        security: SecurityConfig | None = None,
    ):

        if (
            source.type != SourceType.LOCAL
            or destination.type != SourceType.LOCAL
        ):
            raise ConnectorError(
                "Local connector requires local configuration."
            )

        self.source_config = source
        self.destination_config = destination
        self.security = security or SecurityConfig()

        self.source_root = Path(
            source.local_path
        ).resolve()

        self.output_root = (
            self.source_root
            if destination.use_source_folder
            else Path(destination.local_path).resolve()
        )

        self._connected = False
        self._output_folders: set[Path] = set()

    def connect(self) -> None:

        if not self.source_root.is_dir():
            raise ConnectorError(
                "Local source directory does not exist."
            )

        if (
            self.source_root == self.output_root
            and not self.destination_config.use_source_folder
        ):
            raise ConnectorError(
                "Source and destination must be isolated."
            )

        if (
            self.source_config.recursive
            and self.output_root.is_relative_to(
                self.source_root
            )
        ):
            raise ConnectorError(
                "Recursive discovery cannot include outputs."
            )

        self.output_root.mkdir(
            parents=True,
            exist_ok=True,
        )

        self._connected = True

    def _require_connection(self) -> None:

        if not self._connected:
            raise ConnectorError(
                "Connector is not connected."
            )

    def _metadata(self, path: Path) -> FileMetadata:

        checksum = sha256_file(path)
        stat = path.stat()

        return FileMetadata(
            name=path.name,
            extension=path.suffix.lower(),
            size_bytes=stat.st_size,
            source_type=SourceType.LOCAL,
            source_path=str(path),
            local_path=path,
            sha256=checksum,
            modified_at=datetime.fromtimestamp(
                stat.st_mtime,
                tz=timezone.utc,
            ),
        )

    def list_files(self) -> list[FileMetadata]:

        self._require_connection()

        iterator = (
            self.source_root.rglob("*")
            if self.source_config.recursive
            else self.source_root.iterdir()
        )

        files = []

        for path in sorted(iterator):

            if path.is_symlink() or not path.is_file():
                continue

            ensure_within_directory(
                path,
                self.source_root,
            )

            if (
                path.suffix.lower()
                not in self.source_config.extensions
            ):
                continue

            if any(
                fnmatch.fnmatch(
                    path.name.lower(),
                    pattern.lower(),
                )
                for pattern
                in self.source_config.exclude_patterns
            ):
                continue

            if (
                path.stat().st_size
                > self.security.max_file_size_mb
                * 1024 * 1024
            ):
                raise ConnectorError(
                    "Source exceeds configured size limit."
                )

            files.append(self._metadata(path))

        return files

    def _copy_exclusive(
        self,
        source: Path,
        destination: Path,
    ) -> None:

        created = False

        try:

            with source.open("rb") as reader:

                with destination.open("xb") as writer:

                    created = True

                    shutil.copyfileobj(
                        reader,
                        writer,
                        length=1024 * 1024,
                    )

            if (
                sha256_file(source)
                != sha256_file(destination)
            ):
                raise ConnectorError(
                    "Copied file failed checksum verification."
                )

        except Exception:

            if created:
                destination.unlink(missing_ok=True)

            raise

    def download(
        self,
        source: FileMetadata,
        destination: str | Path,
    ) -> Path:

        self._require_connection()

        if source.local_path is None:
            raise DownloadError(
                "Source path is unavailable."
            )

        original = ensure_within_directory(
            source.local_path,
            self.source_root,
        )

        target = Path(destination)

        target.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        validate_filename(target.name)

        if not self.verify_source(source):
            raise SourceChangedError(
                "Original changed before retrieval."
            )

        created = False

        try:

            self._copy_exclusive(original, target)
            created = True

            if sha256_file(target) != source.sha256:
                raise SourceChangedError(
                    "Retrieved file differs from discovery."
                )

            if not self.verify_source(source):
                raise SourceChangedError(
                    "Original changed during retrieval."
                )

        except Exception as exc:

            if created:
                target.unlink(missing_ok=True)

            raise DownloadError(
                "Local file retrieval failed."
            ) from exc

        return target

    def create_output_folder(
        self,
        prefix: str = "EXCELTRUST_OUTPUT",
    ) -> str:

        self._require_connection()

        name = generate_output_folder_name(
            validate_filename(prefix)
        )

        folder = safe_join(
            self.output_root,
            name,
        )

        folder.mkdir(exist_ok=False)

        self._output_folders.add(folder.resolve())

        return str(folder)

    def upload(
        self,
        local_path: str | Path,
        folder_id: str,
        filename: str | None = None,
    ) -> FileMetadata:

        self._require_connection()

        local_path = Path(local_path)

        folder = ensure_within_directory(
            folder_id,
            self.output_root,
        )

        if folder not in self._output_folders:
            raise UploadError(
                "Destination is not a run-created folder."
            )

        target = safe_join(
            folder,
            filename or local_path.name,
        )

        created = False

        try:

            self._copy_exclusive(
                local_path,
                target,
            )

            created = True

            return self._metadata(target)

        except Exception as exc:

            if created:
                target.unlink(missing_ok=True)

            raise UploadError(
                "Local publication failed."
            ) from exc

    def verify_source(
        self,
        source: FileMetadata,
    ) -> bool:

        if source.local_path is None:
            return False

        if source.sha256 is None:
            return False

        try:

            path = ensure_within_directory(
                source.local_path,
                self.source_root,
            )

            return (
                sha256_file(path)
                == source.sha256
            )

        except Exception:
            return False

    def close(self) -> None:

        self._connected = False
