"""Shared Microsoft Graph HTTP client."""

from __future__ import annotations

import time
from urllib.parse import urlsplit

import requests

from exceltrust.authentication.token_manager import (
    TokenManager,
)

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

        if endpoint.startswith("https://"):

            url = endpoint

        elif endpoint.startswith("/"):

            url = GRAPH_BASE_URL + endpoint

        else:

            raise ConnectorError(
                "Invalid Microsoft Graph endpoint."
            )

        parsed = urlsplit(url)

        if (
            parsed.scheme != "https"
            or parsed.netloc != "graph.microsoft.com"
            or not parsed.path.startswith("/v1.0/")
        ):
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

        supplied_headers = kwargs.pop("headers", {})

        # Only automatically retry safe read operations.
        # Mutating requests may have succeeded remotely
        # even if the response was lost.
        retryable = method in {"GET", "HEAD"}

        attempts = (
            self.network.max_retries + 1
            if retryable
            else 1
        )

        refreshed = False

        for attempt in range(attempts):

            headers = dict(supplied_headers)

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
                    **kwargs,
                )

            except requests.RequestException:

                if attempt + 1 >= attempts:
                    raise ConnectorError(
                        "Microsoft Graph network request failed."
                    ) from None

                self._wait(attempt)
                continue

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

                self._wait(attempt, retry_after)
                continue

            response.close()

            raise ConnectorError(
                f"Microsoft Graph returned HTTP {status}."
            )

        raise ConnectorError(
            "Microsoft Graph request exhausted retries."
        )

    def _wait(
        self,
        attempt: int,
        retry_after: str | None = None,
    ) -> None:

        delay = min(
            self.network.retry_max_seconds,
            self.network.retry_min_seconds * (2 ** attempt),
        )

        if retry_after:

            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass

        time.sleep(max(0, delay))

    def get_json(self, endpoint: str) -> dict:

        with self.request("GET", endpoint) as response:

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

        while endpoint:

            if endpoint in visited:
                raise ConnectorError(
                    "Repeated Graph pagination URL."
                )

            visited.add(endpoint)

            payload = self.get_json(endpoint)

            yield from payload.get("value", [])

            endpoint = payload.get("@odata.nextLink")

    def close(self) -> None:

        self.session.close()
