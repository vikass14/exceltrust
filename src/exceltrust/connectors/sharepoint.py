"""SharePoint storage connector."""

from __future__ import annotations

from exceltrust.connectors.graph_drive import (
    GraphDriveConnector,
    encode,
)

from exceltrust.exceptions import ConnectorError
from exceltrust.models import SourceType


class SharePointConnector(GraphDriveConnector):
    """Access SharePoint document libraries."""

    def connect(self) -> None:

        config = self.source_config

        if config.type != SourceType.SHAREPOINT:
            raise ConnectorError(
                "SharePoint configuration is required."
            )

        if not self.drive_id:

            hostname = config.site_hostname

            if (
                not hostname
                or "/" in hostname
                or ":" in hostname
                or "@" in hostname
            ):
                raise ConnectorError(
                    "Invalid SharePoint hostname."
                )

            site_path = config.site_path.strip("/")

            encoded_path = "/".join(
                encode(part)
                for part in site_path.split("/")
                if part
            )

            endpoint = (
                f"/sites/{hostname}:/{encoded_path}"
            )

            site = self.client.get_json(endpoint)

            site_id = site["id"]

            libraries = list(
                self.client.paginate(
                    f"/sites/{encode(site_id)}/drives"
                )
            )

            matches = [
                library
                for library in libraries
                if library.get("name", "").casefold()
                == config.document_library.casefold()
            ]

            if len(matches) != 1:
                raise ConnectorError(
                    "Document library could not be "
                    "uniquely identified."
                )

            self.drive_id = matches[0]["id"]

        if not self.folder_id:

            self.folder_id = self._resolve_folder(
                self.drive_id,
                config.folder_path or "",
            )

        self._configure_destination()
