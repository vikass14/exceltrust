"""In-memory Microsoft access token management."""

from __future__ import annotations

import time
from threading import RLock

from exceltrust.authentication.msal_auth import (
    MicrosoftAuthenticator,
)

from exceltrust.exceptions import AuthenticationError


class TokenManager:
    """Manage access token lifetime and renewal."""

    def __init__(
        self,
        authenticator: MicrosoftAuthenticator,
        refresh_buffer_seconds: int = 120,
    ):

        if refresh_buffer_seconds < 0:
            raise ValueError(
                "Refresh buffer cannot be negative."
            )

        self.authenticator = authenticator
        self.refresh_buffer = refresh_buffer_seconds

        self._token: str | None = None
        self._expires_at = 0.0
        self._lock = RLock()

    def get_token(
        self,
        force_refresh: bool = False,
    ) -> str:

        with self._lock:

            now = time.monotonic()

            if (
                not force_refresh
                and self._token
                and now + self.refresh_buffer
                < self._expires_at
            ):
                return self._token

            result = self.authenticator.acquire_token(
                force_refresh=force_refresh,
            )

            token = result.get("access_token")

            if not token:
                raise AuthenticationError(
                    "Access token is unavailable."
                )

            try:

                lifetime = int(
                    result.get("expires_in", 3600)
                )

            except (TypeError, ValueError) as exc:

                raise AuthenticationError(
                    "Invalid token expiration information."
                ) from exc

            if lifetime <= 0:
                raise AuthenticationError(
                    "Access token has expired."
                )

            self._token = token
            self._expires_at = (
                time.monotonic() + lifetime
            )

            return self._token

    def authorization_headers(self) -> dict[str, str]:

        return {
            "Authorization": (
                f"Bearer {self.get_token()}"
            ),
            "Accept": "application/json",
        }

    def invalidate(self) -> None:

        with self._lock:

            self._token = None
            self._expires_at = 0.0
