
"""Security validation for preauthenticated storage URLs."""

from __future__ import annotations

from urllib.parse import urlsplit

from exceltrust.exceptions import UnsafeRemoteURLError


TRUSTED_STORAGE_DOMAINS = (
    "sharepoint.com",
    "sharepoint-df.com",
    "1drv.com",
    "onedrive.com",
)


def validate_remote_url(url: str) -> str:
    """Validate a preauthenticated Microsoft storage URL.

    Return the original URL without modifying its signed
    query parameters.
    """

    if not isinstance(url, str) or not url:
        raise UnsafeRemoteURLError(
            "Remote URL is missing or invalid."
        )

    if url != url.strip():
        raise UnsafeRemoteURLError(
            "Remote URL contains surrounding whitespace."
        )

    if any(
        char.isspace()
        or ord(char) < 32
        or ord(char) == 127
        for char in url
    ):
        raise UnsafeRemoteURLError(
            "Remote URL contains prohibited characters."
        )

    if "\\" in url:
        raise UnsafeRemoteURLError(
            "Remote URL contains prohibited separators."
        )

    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port

    except ValueError:
        raise UnsafeRemoteURLError(
            "Malformed remote URL."
        ) from None

    if parsed.scheme != "https":
        raise UnsafeRemoteURLError(
            "Remote URL must use HTTPS."
        )

    if not hostname:
        raise UnsafeRemoteURLError(
            "Remote hostname is missing."
        )

    if (
        parsed.username is not None
        or parsed.password is not None
    ):
        raise UnsafeRemoteURLError(
            "Credentials in remote URLs are prohibited."
        )

    if port not in (None, 443):
        raise UnsafeRemoteURLError(
            "Remote URL uses an unsupported port."
        )

    if parsed.fragment:
        raise UnsafeRemoteURLError(
            "Remote URL fragments are prohibited."
        )

    hostname = hostname.lower()

    trusted = any(
        hostname == domain
        or hostname.endswith("." + domain)
        for domain in TRUSTED_STORAGE_DOMAINS
    )

    if not trusted:
        raise UnsafeRemoteURLError(
            "Remote storage hostname is not trusted."
        )

    return url
