
"""Unified storage connector lifecycle and source discovery."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterator

from exceltrust.config import PipelineConfig

from exceltrust.connectors.base import BaseConnector
from exceltrust.connectors.factory import create_connector

from exceltrust.exceptions import (
    PipelineError,
    SourceChangedError,
)

from exceltrust.models import (
    FileMetadata,
    SourceType,
)

from exceltrust.governance.security import (
    validate_filename,
)

from exceltrust.validation.preflight import (
    CloudPreflightValidator,
)


CLOUD_TYPES = {
    SourceType.SHAREPOINT,
    SourceType.ONEDRIVE,
}


class ConnectorRuntime:
    """Manage storage-independent connector operations."""

    def __init__(
        self,
        config: PipelineConfig,
        connector_factory: Callable[
            [PipelineConfig],
            BaseConnector,
        ] = create_connector,
    ):

        self.config = config

        self.connector_factory = connector_factory

        self._connector: BaseConnector | None = None

    @property
    def is_cloud(self) -> bool:

        return self.config.source.type in CLOUD_TYPES

    @property
    def connector(self) -> BaseConnector:

        if self._connector is None:

            raise PipelineError(
                "Storage connector is not connected."
            )

        return self._connector

    def validate_configuration(self) -> None:

        if (
            self.config.source.type
            != self.config.destination.type
        ):

            raise PipelineError(
                "Mixed storage providers are unsupported."
            )

        if self.is_cloud:

            result = CloudPreflightValidator(
                self.config,
                connector_factory=self.connector_factory,
            ).run(
                check_remote=False
            )

            if not result.passed:

                failed = [
                    check.name
                    for check in result.checks
                    if check.status == "failed"
                ]

                raise PipelineError(
                    "Cloud configuration preflight failed: "
                    + ", ".join(failed)
                )

    @contextmanager
    def session(self) -> Iterator[ConnectorRuntime]:
        """Connect once and guarantee cleanup attempts."""

        if self._connector is not None:

            raise PipelineError(
                "A connector session is already active."
            )

        self.validate_configuration()

        connector = None

        operation_failed = False

        try:

            connector = self.connector_factory(
                self.config
            )

            connector.connect()

            self._connector = connector

            yield self

        except BaseException:

            operation_failed = True

            raise

        finally:

            self._connector = None

            if connector is not None:

                try:

                    connector.close()

                except Exception:

                    if not operation_failed:

                        raise PipelineError(
                            "Unable to close storage connector."
                        ) from None

    def source_identity(
        self,
        source: FileMetadata,
    ) -> tuple[str, ...]:
        """Return stable provider-specific source identity."""

        if source.source_type != self.config.source.type:

            raise PipelineError(
                "Source metadata provider mismatch."
            )

        if source.source_type == SourceType.LOCAL:

            if not source.source_path:

                raise PipelineError(
                    "Local source path is missing."
                )

            return (
                source.source_type.value,
                str(source.source_path),
            )

        if source.source_type in CLOUD_TYPES:

            if (
                not source.drive_id
                or not source.remote_item_id
                or not source.etag
            ):

                raise PipelineError(
                    "Required cloud source identity is missing."
                )

            return (
                source.source_type.value,
                source.drive_id,
                source.remote_item_id,
            )

        raise PipelineError(
            "Unsupported source identity."
        )

    def discover(self) -> list[FileMetadata]:
        """Discover and validate source metadata."""

        connector = self.connector

        files = connector.list_files()

        if not isinstance(files, list):

            raise PipelineError(
                "Invalid connector discovery response."
            )

        identities = set()

        validated = []

        max_bytes = (
            self.config.security.max_file_size_mb
            * 1024
            * 1024
        )

        allowed_extensions = {
            extension.lower()
            for extension in self.config.source.extensions
        }

        for source in files:

            if not isinstance(source, FileMetadata):

                raise PipelineError(
                    "Invalid source metadata."
                )

            validate_filename(source.name)

            if (
                source.extension.lower()
                not in allowed_extensions
            ):

                raise PipelineError(
                    "Unsupported discovered file extension."
                )

            if (
                not source.name.lower().endswith(
                    source.extension.lower()
                )
            ):

                raise PipelineError(
                    "Source filename and extension disagree."
                )

            if not (
                0 < source.size_bytes <= max_bytes
            ):

                raise PipelineError(
                    "Source file violates size restrictions."
                )

            identity = self.source_identity(
                source
            )

            if identity in identities:

                raise PipelineError(
                    "Duplicate source identity detected."
                )

            identities.add(identity)

            validated.append(source)

        return sorted(
            validated,
            key=lambda source: (
                source.name.casefold(),
                self.source_identity(source),
            ),
        )

    def verify_source(
        self,
        source: FileMetadata,
    ) -> None:
        """Reject changed or unverifiable source files."""

        self.source_identity(source)

        if not self.connector.verify_source(source):

            raise SourceChangedError(
                "Source identity or version could not be verified."
            )
