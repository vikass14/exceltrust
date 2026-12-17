
"""Secure Microsoft Entra authentication using MSAL."""

from __future__ import annotations

from collections.abc import Callable
from threading import RLock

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
    """Acquire Microsoft Graph access tokens securely."""

    def __init__(
        self,
        settings: AuthenticationSettings,
        device_prompt: Callable[[str], None] = print,
        delegated_scopes: tuple[str, ...] = DELEGATED_SCOPES,
    ):

        settings.validate_credentials()

        self.settings = settings
        self.device_prompt = device_prompt

        self._lock = RLock()

        authority = (
            "https://login.microsoftonline.com/"
            f"{settings.tenant_id}"
        )

        try:

            if settings.mode == AuthenticationMode.DEVICE_CODE:

                if (
                    not delegated_scopes
                    or any(
                        not isinstance(scope, str)
                        or not scope.startswith(
                            "https://graph.microsoft.com/"
                        )
                        for scope in delegated_scopes
                    )
                ):
                    raise AuthenticationError(
                        "Invalid Microsoft Graph scopes."
                    )

                self.scopes = list(delegated_scopes)

                self.app = msal.PublicClientApplication(
                    client_id=settings.client_id,
                    authority=authority,
                )

            elif (
                settings.mode
                == AuthenticationMode.CLIENT_CREDENTIALS
            ):

                self.scopes = list(APPLICATION_SCOPES)

                self.app = msal.ConfidentialClientApplication(
                    client_id=settings.client_id,
                    authority=authority,
                    client_credential=(
                        settings.client_secret.get_secret_value()
                    ),
                )

            else:

                raise AuthenticationError(
                    "Unsupported authentication mode."
                )

        except AuthenticationError:
            raise

        except Exception:

            raise AuthenticationError(
                "Unable to initialise Microsoft authentication."
            ) from None

    @staticmethod
    def _has_access_token(result) -> bool:

        return (
            isinstance(result, dict)
            and isinstance(
                result.get("access_token"),
                str,
            )
            and bool(result["access_token"])
        )

    def _acquire_application_token(
        self,
        force_refresh: bool,
    ) -> dict:

        if force_refresh:

            # Clear cached application access tokens before
            # requesting a replacement token.

            self.app.remove_tokens_for_client()

        return self.app.acquire_token_for_client(
            scopes=self.scopes,
        )

    def _acquire_delegated_token(
        self,
        force_refresh: bool,
    ) -> dict:

        accounts = self.app.get_accounts()

        if len(accounts) > 1:

            raise AuthenticationError(
                "Multiple cached accounts detected. "
                "Explicit account selection is required."
            )

        result = None

        if accounts:

            result = self.app.acquire_token_silent(
                scopes=self.scopes,
                account=accounts[0],
                force_refresh=force_refresh,
            )

        if self._has_access_token(result):

            return result

        flow = self.app.initiate_device_flow(
            scopes=self.scopes,
        )

        if (
            not isinstance(flow, dict)
            or not flow.get("user_code")
            or not flow.get("device_code")
            or not isinstance(
                flow.get("message"),
                str,
            )
        ):
            raise AuthenticationError(
                "Unable to initiate device login."
            )

        # Display the device login instructions only through
        # the configured interactive prompt.

        self.device_prompt(flow["message"])

        return self.app.acquire_token_by_device_flow(
            flow
        )

    def acquire_token(
        self,
        force_refresh: bool = False,
    ) -> dict:

        with self._lock:

            try:

                if (
                    self.settings.mode
                    == AuthenticationMode.CLIENT_CREDENTIALS
                ):

                    result = self._acquire_application_token(
                        force_refresh
                    )

                else:

                    result = self._acquire_delegated_token(
                        force_refresh
                    )

                if not self._has_access_token(result):

                    raise AuthenticationError(
                        "Microsoft authentication was unsuccessful."
                    )

                return result

            except AuthenticationError:
                raise

            except Exception:

                raise AuthenticationError(
                    "Unable to acquire Microsoft access token."
                ) from None
