
"""Secure Microsoft Graph HTTP client."""

from __future__ import annotations

import math
import random
import time

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import requests

from exceltrust.authentication.token_manager import TokenManager
from exceltrust.config import NetworkConfig
from exceltrust.exceptions import (
    ConnectorError,
    AuthenticationError,
    AuthorizationError,
)


GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"

RETRYABLE_STATUS = {
    429, 500, 502, 503, 504
}

SAFE_METHODS = {"GET", "HEAD"}

MAX_PAGINATION_PAGES = 10000


class GraphClient:
    """Authenticated Microsoft Graph request client."""

    def __init__(
        self,
        token_manager: TokenManager,
        network: NetworkConfig | None = None,
    ):
        self.token_manager = token_manager
        self.network = network or NetworkConfig()
        self.session = requests.Session()

    def _url(self, endpoint: str) -> str:

        if not isinstance(endpoint, str) or not endpoint:
            raise ConnectorError(
                "Invalid Microsoft Graph endpoint."
            )

        if any(
            ord(char) < 32 or ord(char) == 127
            for char in endpoint
        ):
            raise ConnectorError(
                "Invalid characters in Graph endpoint."
            )

        if endpoint != endpoint.strip() or "\\" in endpoint:
            raise ConnectorError(
                "Invalid Microsoft Graph endpoint."
            )

        if endpoint.startswith("https://"):
            url = endpoint

        elif endpoint.startswith("/") and not endpoint.startswith("//"):
            url = GRAPH_BASE_URL + endpoint

        else:
            raise ConnectorError(
                "Invalid Microsoft Graph endpoint."
            )

        try:
            parsed = urlsplit(url)

            trusted = (
                parsed.scheme == "https"
                and parsed.netloc == "graph.microsoft.com"
                and parsed.path.startswith("/v1.0/")
                and not parsed.fragment
                and parsed.username is None
                and parsed.password is None
            )

        except ValueError:
            raise ConnectorError(
                "Malformed Microsoft Graph URL."
            ) from None

        if not trusted:
            raise ConnectorError(
                "Untrusted Microsoft Graph URL."
            )

        return url

    def request(
        self,
        method: str,
        endpoint: str,
        expected_status: tuple[int, ...] = (200,),
        **kwargs,
    ) -> requests.Response:

        method = method.upper()
        url = self._url(endpoint)

        # Prevent callers from overriding security controls.
        forbidden_options = {
            "verify",
            "allow_redirects",
            "timeout",
            "auth",
            "proxies",
            "hooks",
            "cookies",
        }

        if forbidden_options.intersection(kwargs):
            raise ConnectorError(
                "Overriding protected HTTP options is prohibited."
            )

        supplied_headers = kwargs.pop("headers", {}) or {}

        headers_base = {
            key: value
            for key, value in supplied_headers.items()
            if key.lower() not in {
                "authorization",
                "proxy-authorization",
                "host",
                "cookie",
            }
        }

        retryable = method in SAFE_METHODS

        attempts = (
            self.network.max_retries + 1
            if retryable
            else 1
        )

        refreshed = False

        for attempt in range(attempts):

            headers = dict(headers_base)

            headers.update(
                self.token_manager.authorization_headers()
            )

            try:

                response = self.session.request(
                    method,
                    url,
                    headers=headers,
                    timeout=self.network.timeout_seconds,
                    allow_redirects=False,
                    verify=True,
                    **kwargs,
                )

            except requests.exceptions.SSLError:
                raise ConnectorError(
                    "Microsoft Graph TLS verification failed."
                ) from None

            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
            ):

                if attempt + 1 >= attempts:
                    raise ConnectorError(
                        "Microsoft Graph network request failed."
                    ) from None

                self._wait(attempt)
                continue

            except requests.RequestException:
                raise ConnectorError(
                    "Microsoft Graph request failed."
                ) from None

            if response.status_code in expected_status:
                return response

            status = response.status_code

            if status == 401:

                response.close()

                if (
                    not retryable
                    or refreshed
                    or attempt + 1 >= attempts
                ):
                    raise AuthenticationError(
                        "Microsoft Graph authentication failed."
                    )

                self.token_manager.invalidate()

                self.token_manager.get_token(
                    force_refresh=True
                )

                refreshed = True
                continue

            if status == 403:

                response.close()

                raise AuthorizationError(
                    "Microsoft Graph permission denied."
                )

            if (
                status in RETRYABLE_STATUS
                and attempt + 1 < attempts
            ):

                retry_after = response.headers.get(
                    "Retry-After"
                )

                response.close()

                self._wait(
                    attempt,
                    retry_after,
                )

                continue

            response.close()

            raise ConnectorError(
                f"Microsoft Graph returned HTTP {status}."
            )

        raise ConnectorError(
            "Microsoft Graph request exhausted retries."
        )

    @staticmethod
    def _parse_retry_after(
        retry_after: str | None,
    ) -> float | None:

        if not retry_after:
            return None

        try:

            seconds = float(retry_after)

            if math.isfinite(seconds) and seconds >= 0:
                return seconds

            return None

        except (ValueError, OverflowError):
            pass

        try:

            retry_time = parsedate_to_datetime(
                retry_after
            )

            if retry_time.tzinfo is None:
                retry_time = retry_time.replace(
                    tzinfo=timezone.utc
                )

            seconds = (
                retry_time
                - datetime.now(timezone.utc)
            ).total_seconds()

            return max(0.0, seconds)

        except (
            ValueError,
            TypeError,
            OverflowError,
        ):
            return None

    def _wait(
        self,
        attempt: int,
        retry_after: str | None = None,
    ) -> None:

        maximum = self.network.retry_max_seconds

        base_delay = min(
            maximum,
            self.network.retry_min_seconds
            * (2 ** min(attempt, 30)),
        )

        # Non-security randomness used for retry jitter.
        jitter = random.uniform(  # nosec B311
            0,
            base_delay * 0.25,
        )

        delay = min(
            maximum,
            base_delay + jitter,
        )

        server_delay = self._parse_retry_after(
            retry_after
        )

        if server_delay is not None:

            # Do not retry earlier than the server requests.
            # Fail safely if its delay exceeds our budget.
            if server_delay > maximum:
                raise ConnectorError(
                    "Graph retry delay exceeds configured limit."
                )

            delay = max(
                delay,
                server_delay,
            )

        time.sleep(delay)

    def get_json(
        self,
        endpoint: str,
    ) -> dict:

        with self.request(
            "GET",
            endpoint,
        ) as response:

            try:
                payload = response.json()

            except ValueError:
                raise ConnectorError(
                    "Invalid Microsoft Graph JSON response."
                ) from None

        if not isinstance(payload, dict):
            raise ConnectorError(
                "Unexpected Microsoft Graph response."
            )

        return payload

    def paginate(self, endpoint: str):

        visited = set()
        page_count = 0

        while endpoint:

            endpoint = self._url(endpoint)

            if endpoint in visited:
                raise ConnectorError(
                    "Repeated Graph pagination URL."
                )

            if page_count >= MAX_PAGINATION_PAGES:
                raise ConnectorError(
                    "Graph pagination limit exceeded."
                )

            visited.add(endpoint)
            page_count += 1

            payload = self.get_json(endpoint)

            records = payload.get("value")

            if not isinstance(records, list):
                raise ConnectorError(
                    "Invalid Graph pagination records."
                )

            if any(
                not isinstance(record, dict)
                for record in records
            ):
                raise ConnectorError(
                    "Invalid Graph pagination record."
                )

            next_link = payload.get(
                "@odata.nextLink"
            )

            if next_link is not None:

                if (
                    not isinstance(next_link, str)
                    or not next_link
                ):
                    raise ConnectorError(
                        "Invalid Graph pagination link."
                    )

                next_link = self._url(next_link)

            yield from records

            endpoint = next_link

    def close(self) -> None:

        self.session.close()
