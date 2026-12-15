"""Common storage connector interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from exceltrust.models import FileMetadata


def generate_output_folder_name(
    prefix: str = "EXCELTRUST_OUTPUT",
) -> str:
    """Generate a timestamped, collision-resistant folder name."""

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%d_%H%M%S_%f"
    )

    suffix = uuid4().hex[:8]

    return f"{prefix}_{timestamp}_{suffix}"


class BaseConnector(ABC):
    """Abstract interface for storage providers."""

    @abstractmethod
    def connect(self) -> None:
        """Initialise and validate the connection."""

    @abstractmethod
    def list_files(self) -> list[FileMetadata]:
        """Discover eligible source files."""

    @abstractmethod
    def download(
        self,
        source: FileMetadata,
        destination: str | Path,
    ) -> Path:
        """Retrieve a source file into a working directory."""

    @abstractmethod
    def create_output_folder(
        self,
        prefix: str = "EXCELTRUST_OUTPUT",
    ) -> str:
        """Create an isolated output folder."""

    @abstractmethod
    def upload(
        self,
        local_path: str | Path,
        folder_id: str,
        filename: str | None = None,
    ) -> FileMetadata:
        """Publish an output without overwriting existing data."""

    @abstractmethod
    def verify_source(
        self,
        source: FileMetadata,
    ) -> bool:
        """Verify that the original source has not changed."""

    def close(self) -> None:
        """Release connector resources."""

    def __enter__(self):
        self.connect()
        return self

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback,
    ) -> bool:

        self.close()

        return False
