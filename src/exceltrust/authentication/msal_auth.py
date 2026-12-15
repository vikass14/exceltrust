"""Microsoft Entra authentication using MSAL."""

from __future__ import annotations

from collections.abc import Callable

import msal

from exceltrust.config import (
    AuthenticationSettings,
    AuthenticationMode,
)

from exceltrust.exceptions import AuthenticationError


DELEGATED_SCOPES = (
    "https://graph.microsoft.com/Files.ReadWrite.All",
)

APPLICATION_SCOPES = (
    "https://graph.microsoft.com/.default",
)


class MicrosoftAuthenticator:
    """Acquire Microsoft Graph access tokens."""

    def __init__(
        self,
        settings: AuthenticationSettings,
        device_prompt: Callable[[str], None] = print,
        delegated_scopes: tuple[str, ...] = DELEGATED_SCOPES,
    ):

        settings.validate_credentials()

        self.settings = settings
        self.device_prompt = device_prompt

        authority = (
            "https://login.microsoftonline.com/"
            f"{settings.tenant_id}"
        )

        if settings.mode == AuthenticationMode.DEVICE_CODE:

            self.scopes = list(delegated_scopes)

            self.app = msal.PublicClientApplication(
                client_id=settings.client_id,
                authority=authority,
            )

        else:

            self.scopes = list(APPLICATION_SCOPES)

            self.app = msal.ConfidentialClientApplication(
                client_id=settings.client_id,
                authority=authority,
                client_credential=(
                    settings.client_secret.get_secret_value()
                ),
            )

    def acquire_token(
        self,
        force_refresh: bool = False,
    ) -> dict:

        try:

            if (
                self.settings.mode
                == AuthenticationMode.CLIENT_CREDENTIALS
            ):

                result = self.app.acquire_token_for_client(
                    scopes=self.scopes,
                )

            else:

                result = None

                accounts = self.app.get_accounts()

                if len(accounts) > 1:
                    raise AuthenticationError(
                        "Multiple cached accounts detected."
                    )

                if accounts:

                    result = self.app.acquire_token_silent(
                        scopes=self.scopes,
                        account=accounts[0],
                        force_refresh=force_refresh,
                    )

                if not result or "access_token" not in result:

                    flow = self.app.initiate_device_flow(
                        scopes=self.scopes,
                    )

                    if "user_code" not in flow:
                        raise AuthenticationError(
                            "Unable to initiate device login."
                        )

                    self.device_prompt(flow["message"])

                    result = (
                        self.app.acquire_token_by_device_flow(
                            flow
                        )
                    )

            if not result or "access_token" not in result:
                raise AuthenticationError(
                    "Microsoft authentication was unsuccessful."
                )

            return result

        except AuthenticationError:
            raise

        except Exception as exc:
            raise AuthenticationError(
                "Unable to acquire Microsoft access token."
            ) from exc
