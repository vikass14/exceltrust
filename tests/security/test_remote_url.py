
import pytest

from exceltrust.connectors.remote_url import (
    validate_remote_url,
)

from exceltrust.exceptions import (
    UnsafeRemoteURLError,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://tenant.sharepoint.com/file",
        "https://tenant-my.sharepoint.com/file",
        "https://storage.1drv.com/file",
        "https://storage.onedrive.com/file",
        "https://tenant.sharepoint-df.com/file",
        "https://tenant.sharepoint.com:443/file",
        "https://TENANT.SHAREPOINT.COM/file",
    ],
)
def test_trusted_remote_urls(url):

    assert validate_remote_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        123,
        "http://tenant.sharepoint.com/file",
        "ftp://tenant.sharepoint.com/file",
        "https://evil.example/file",
        "https://evilsharepoint.com/file",
        "https://sharepoint.com.evil.example/file",
        "https://tenant.sharepoint.com@evil.example/file",
        "https://user@tenant.sharepoint.com/file",
        "https://user:password@tenant.sharepoint.com/file",
        "https://127.0.0.1/file",
        "https://localhost/file",
        "https://169.254.169.254/file",
        "https://[::1]/file",
        "https://tenant.sharepoint.com:8080/file",
        "https://tenant.sharepoint.com:invalid/file",
        "https://tenant.sharepoint.com/file#fragment",
        "https://tenant.sharepoint.com/file\n",
        "https://tenant.sharepoint.com/file\t",
        "https://tenant.sharepoint.com/my file",
        " https://tenant.sharepoint.com/file",
        "https://tenant.sharepoint.com\\file",
        "//tenant.sharepoint.com/file",
        "https:///file",
    ],
)
def test_unsafe_remote_urls(url):

    with pytest.raises(UnsafeRemoteURLError):
        validate_remote_url(url)


def test_signed_query_is_preserved():

    url = (
        "https://tenant.sharepoint.com/file"
        "?token=synthetic%2Bvalue&signature=abc%3D"
    )

    assert validate_remote_url(url) == url


def test_sensitive_url_not_exposed_in_error():

    url = (
        "https://evil.example/file"
        "?token=synthetic-secret-token"
    )

    with pytest.raises(UnsafeRemoteURLError) as error:
        validate_remote_url(url)

    assert "synthetic-secret-token" not in str(
        error.value
    )
