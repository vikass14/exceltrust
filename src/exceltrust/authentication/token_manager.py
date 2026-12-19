
"""Secure in-memory Microsoft access token management."""

from __future__ import annotations

import math
import time

from threading import RLock

from exceltrust.authentication.msal_auth import (
    MicrosoftAuthenticator,
)

from exceltrust.exceptions import AuthenticationError


class TokenManager:
    """Manage access token lifetime and secure renewal."""

    def __init__(
        self,
        authenticator: MicrosoftAuthenticator,
        refresh_buffer_seconds: int = 120,
    ):

        if (
            isinstance(refresh_buffer_seconds, bool)
            or not isinstance(refresh_buffer_seconds, int)
            or refresh_buffer_seconds < 0
        ):
            raise ValueError(
                "Refresh buffer must be a non-negative integer."
            )

        self.authenticator = authenticator
        self.refresh_buffer = refresh_buffer_seconds

        self._token: str | None = None
        self._expires_at = 0.0
        self._refresh_at = 0.0

        self._lock = RLock()

    def _clear(self) -> None:

        self._token = None
        self._expires_at = 0.0
        self._refresh_at = 0.0

    @staticmethod
    def _validate_token(result: dict) -> str:

        if not isinstance(result, dict):
            raise AuthenticationError(
                "Invalid authentication response."
            )

        token = result.get("access_token")

        if (
            not isinstance(token, str)
            or not token
            or not token.isascii()
            or any(
                character.isspace()
                or ord(character) < 32
                or ord(character) == 127
                for character in token
            )
        ):
            raise AuthenticationError(
                "Invalid access token."
            )

        token_type = result.get(
            "token_type",
            "Bearer",
        )

        if (
            not isinstance(token_type, str)
            or token_type.lower() != "bearer"
        ):
            raise AuthenticationError(
                "Unsupported access token type."
            )

        return token

    @staticmethod
    def _validate_lifetime(result: dict) -> float:

        raw_lifetime = result.get("expires_in")

        if isinstance(raw_lifetime, bool):
            raise AuthenticationError(
                "Invalid token expiration information."
            )

        try:

            lifetime = float(raw_lifetime)

        except (TypeError, ValueError, OverflowError):

            raise AuthenticationError(
                "Invalid token expiration information."
            ) from None

        if (
            not math.isfinite(lifetime)
            or lifetime <= 0
        ):
            raise AuthenticationError(
                "Access token lifetime is invalid."
            )

        return lifetime

    def get_token(
        self,
        force_refresh: bool = False,
    ) -> str:

        with self._lock:

            now = time.monotonic()

            if (
                not force_refresh
                and self._token is not None
                and now < self._refresh_at
                and now < self._expires_at
            ):
                return self._token

            self._clear()

            try:

                acquisition_started = time.monotonic()

                result = self.authenticator.acquire_token(
                    force_refresh=force_refresh,
                )

                token = self._validate_token(result)

                lifetime = self._validate_lifetime(
                    result
                )

                expires_at = (
                    acquisition_started + lifetime
                )

                now = time.monotonic()

                remaining = expires_at - now

                if remaining <= 0:
                    raise AuthenticationError(
                        "Access token has expired."
                    )

                # Prevent short-lived tokens from causing
                # immediate repeated refresh requests.

                effective_buffer = min(
                    self.refresh_buffer,
                    remaining * 0.20,
                )

                self._token = token

                self._expires_at = expires_at

                self._refresh_at = (
                    expires_at - effective_buffer
                )

                return self._token

            except AuthenticationError:

                self._clear()

                raise

            except Exception:

                self._clear()

                raise AuthenticationError(
                    "Unable to acquire access token."
                ) from None

    def authorization_headers(self) -> dict[str, str]:

        return {
            "Authorization": (
                f"Bearer {self.get_token()}"
            ),
            "Accept": "application/json",
        }

    def invalidate(self) -> None:

        with self._lock:

            self._clear()

    def is_valid(self) -> bool:
        """Check cached token validity without refreshing."""

        with self._lock:

            return (
                self._token is not None
                and time.monotonic() < self._expires_at
            )

    def seconds_remaining(self) -> float:
        """Return remaining cached token lifetime."""

        with self._lock:

            if self._token is None:
                return 0.0

            return max(
                0.0,
                self._expires_at - time.monotonic(),
            )
