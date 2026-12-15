"""Create storage connectors from pipeline configuration."""

from exceltrust.authentication.msal_auth import (
    MicrosoftAuthenticator,
)

from exceltrust.authentication.token_manager import (
    TokenManager,
)

from exceltrust.config import (
    PipelineConfig,
    load_authentication_settings,
)

from exceltrust.connectors.base import BaseConnector
from exceltrust.connectors.local import LocalConnector
from exceltrust.connectors.graph_client import GraphClient

from exceltrust.connectors.sharepoint import (
    SharePointConnector,
)

from exceltrust.connectors.onedrive import (
    OneDriveConnector,
)

from exceltrust.exceptions import ConfigurationError
from exceltrust.models import SourceType


def create_connector(
    config: PipelineConfig,
) -> BaseConnector:

    if config.source.type != config.destination.type:
        raise ConfigurationError(
            "Mixed source and destination storage types "
            "are not supported in this release."
        )

    if config.source.type == SourceType.LOCAL:

        return LocalConnector(
            source=config.source,
            destination=config.destination,
            security=config.security,
        )

    settings = load_authentication_settings(config)

    if settings is None:
        raise ConfigurationError(
            "Cloud authentication settings are missing."
        )

    authenticator = MicrosoftAuthenticator(settings)

    token_manager = TokenManager(authenticator)

    client = GraphClient(
        token_manager,
        config.network,
    )

    if config.source.type == SourceType.SHAREPOINT:

        return SharePointConnector(
            source=config.source,
            destination=config.destination,
            client=client,
            security=config.security,
        )

    if config.source.type == SourceType.ONEDRIVE:

        return OneDriveConnector(
            source=config.source,
            destination=config.destination,
            client=client,
            security=config.security,
        )

    client.close()

    raise ConfigurationError(
        "Unsupported storage connector."
    )
