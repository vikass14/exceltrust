"""OneDrive storage connector."""

from __future__ import annotations

from exceltrust.connectors.graph_drive import (
    GraphDriveConnector,
)

from exceltrust.exceptions import ConnectorError
from exceltrust.models import SourceType


class OneDriveConnector(GraphDriveConnector):
    """Access OneDrive through Microsoft Graph."""

    def connect(self) -> None:

        config = self.source_config

        if config.type != SourceType.ONEDRIVE:
            raise ConnectorError(
                "OneDrive configuration is required."
            )

        if not self.drive_id:
            raise ConnectorError(
                "OneDrive drive ID is required."
            )

        if not self.folder_id:

            self.folder_id = self._resolve_folder(
                self.drive_id,
                config.folder_path or "",
            )

        self._configure_destination()
