from __future__ import annotations

import hmac
import os
import shutil
import tempfile

from dataclasses import dataclass
from pathlib import Path

from exceltrust.exceptions import GovernanceError
from exceltrust.governance.checksum import sha256_file


class PublicationError(GovernanceError):
    """Raised when secure file publication fails."""


@dataclass(frozen=True)
class PublicationResult:

    destination: Path
    sha256: str
    size_bytes: int
    directory_synced: bool


class AtomicPublisher:
    """Publish verified files without overwriting."""

    def __init__(
        self,
        chunk_size: int = 1024 * 1024,
    ):

        if chunk_size <= 0:
            raise ValueError(
                "Chunk size must be positive."
            )

        self.chunk_size = chunk_size

    @staticmethod
    def _validate_checksum(checksum: str) -> str:

        checksum = checksum.lower()

        if len(checksum) != 64:
            raise PublicationError(
                "Invalid SHA-256 checksum."
            )

        if any(
            character not in "0123456789abcdef"
            for character in checksum
        ):
            raise PublicationError(
                "Invalid SHA-256 checksum."
            )

        return checksum

    @staticmethod
    def _sync_directory(directory: Path) -> bool:

        if os.name != "posix":
            return False

        descriptor = None

        try:

            descriptor = os.open(
                directory,
                os.O_RDONLY | os.O_DIRECTORY,
            )

            os.fsync(descriptor)

            return True

        except OSError:

            return False

        finally:

            if descriptor is not None:
                os.close(descriptor)

    def publish(
        self,
        source: str | Path,
        destination: str | Path,
        expected_checksum: str,
    ) -> PublicationResult:

        source = Path(source)
        destination = Path(destination)

        expected_checksum = self._validate_checksum(
            expected_checksum
        )

        if source.is_symlink():
            raise PublicationError(
                "Symbolic link sources are prohibited."
            )

        if not source.is_file():
            raise PublicationError(
                "Source file does not exist."
            )

        if destination.exists() or destination.is_symlink():
            raise PublicationError(
                "Destination already exists."
            )

        if not destination.parent.is_dir():
            raise PublicationError(
                "Destination directory does not exist."
            )

        if destination.parent.is_symlink():
            raise PublicationError(
                "Symbolic link destination directories "
                "are prohibited."
            )

        temporary_path = None

        try:

            # Verify the source before copying.

            source_checksum = sha256_file(source)

            if not hmac.compare_digest(
                source_checksum,
                expected_checksum,
            ):
                raise PublicationError(
                    "Source checksum does not match."
                )

            # Create a temporary file on the same
            # filesystem as the destination.

            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".exceltrust_",
                suffix=".tmp",
                dir=destination.parent,
                delete=False,
            ) as temporary_file:

                temporary_path = Path(
                    temporary_file.name
                )

                with source.open("rb") as source_file:

                    shutil.copyfileobj(
                        source_file,
                        temporary_file,
                        length=self.chunk_size,
                    )

                temporary_file.flush()

                os.fsync(
                    temporary_file.fileno()
                )

            # Verify the temporary file.

            temporary_checksum = sha256_file(
                temporary_path
            )

            if not hmac.compare_digest(
                temporary_checksum,
                expected_checksum,
            ):
                raise PublicationError(
                    "Temporary file checksum mismatch."
                )

            # Confirm the source has not changed.

            if not hmac.compare_digest(
                sha256_file(source),
                expected_checksum,
            ):
                raise PublicationError(
                    "Source changed during publication."
                )

            size_bytes = temporary_path.stat().st_size

            # Atomically publish without overwriting
            # an existing destination.

            os.link(
                temporary_path,
                destination,
            )

            directory_synced = self._sync_directory(
                destination.parent
            )

            return PublicationResult(
                destination=destination,
                sha256=temporary_checksum,
                size_bytes=size_bytes,
                directory_synced=directory_synced,
            )

        except PublicationError:

            raise

        except FileExistsError as exc:

            raise PublicationError(
                "Destination already exists."
            ) from exc

        except Exception as exc:

            raise PublicationError(
                f"Publication failed: "
                f"{type(exc).__name__}"
            ) from exc

        finally:

            if temporary_path is not None:

                temporary_path.unlink(
                    missing_ok=True
                )