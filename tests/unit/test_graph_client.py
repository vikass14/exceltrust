
from unittest.mock import Mock

import pytest
import requests

from exceltrust.config import NetworkConfig

from exceltrust.connectors.graph_client import (
    GraphClient,
)

from exceltrust.exceptions import (
    ConnectorError,
    AuthenticationError,
    AuthorizationError,
)


@pytest.fixture
def client():

    token_manager = Mock()

    token_manager.authorization_headers.return_value = {
        "Authorization": "Bearer synthetic-test-token"
    }

    graph = GraphClient(
        token_manager,
        NetworkConfig(max_retries=2),
    )

    graph.session = Mock()
    graph._wait = Mock()

    return graph


def response(status, headers=None):

    result = Mock()

    result.status_code = status
    result.headers = headers or {}

    return result


def test_relative_endpoint(client):

    assert client._url("/me") == (
        "https://graph.microsoft.com/v1.0/me"
    )


def test_absolute_endpoint(client):

    url = "https://graph.microsoft.com/v1.0/me"

    assert client._url(url) == url


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://graph.microsoft.com/v1.0/me",
        "https://evil.example/v1.0/me",
        "https://graph.microsoft.com.evil.example/v1.0/me",
        "https://graph.microsoft.com@evil.example/v1.0/me",
        "https://graph.microsoft.com/beta/me",
        "https://graph.microsoft.com/v1.0/me#fragment",
        "//evil.example",
        "/me\n",
        "/me\\test",
        "",
        None,
    ],
)
def test_untrusted_endpoints(client, endpoint):

    with pytest.raises(ConnectorError):
        client._url(endpoint)


def test_successful_request(client):

    client.session.request.return_value = response(200)

    result = client.request("GET", "/me")

    assert result.status_code == 200

    kwargs = client.session.request.call_args.kwargs

    assert kwargs["verify"] is True
    assert kwargs["allow_redirects"] is False


@pytest.mark.parametrize(
    "options",
    [
        {"verify": False},
        {"allow_redirects": True},
        {"timeout": None},
        {"auth": ("user", "password")},
        {"proxies": {}},
        {"hooks": {}},
        {"cookies": {}},
    ],
)
def test_protected_options(client, options):

    with pytest.raises(ConnectorError):

        client.request(
            "GET",
            "/me",
            **options,
        )

    client.session.request.assert_not_called()


def test_authorization_header_protected(client):

    client.session.request.return_value = response(200)

    client.request(
        "GET",
        "/me",
        headers={
            "authorization": "untrusted-token",
            "Host": "evil.example",
        },
    )

    headers = (
        client.session.request.call_args.kwargs["headers"]
    )

    assert headers == {
        "Authorization": "Bearer synthetic-test-token"
    }


def test_throttling_retry(client):

    client.session.request.side_effect = [
        response(429, {"Retry-After": "2"}),
        response(200),
    ]

    result = client.request("GET", "/me")

    assert result.status_code == 200
    assert client.session.request.call_count == 2

    client._wait.assert_called_once_with(0, "2")


def test_network_retry(client):

    client.session.request.side_effect = [
        requests.exceptions.ConnectionError(),
        response(200),
    ]

    assert client.request("GET", "/me").status_code == 200

    assert client.session.request.call_count == 2


def test_tls_failure_not_retried(client):

    client.session.request.side_effect = (
        requests.exceptions.SSLError()
    )

    with pytest.raises(ConnectorError):
        client.request("GET", "/me")

    assert client.session.request.call_count == 1


def test_mutation_not_retried(client):

    client.session.request.side_effect = (
        requests.exceptions.Timeout()
    )

    with pytest.raises(ConnectorError):
        client.request("POST", "/me/drive/items")

    assert client.session.request.call_count == 1


def test_authentication_refresh(client):

    client.session.request.side_effect = [
        response(401),
        response(200),
    ]

    assert client.request("GET", "/me").status_code == 200

    client.token_manager.invalidate.assert_called_once()

    client.token_manager.get_token.assert_called_once_with(
        force_refresh=True
    )


def test_repeated_authentication_failure(client):

    client.session.request.side_effect = [
        response(401),
        response(401),
    ]

    with pytest.raises(AuthenticationError):
        client.request("GET", "/me")

    assert client.session.request.call_count == 2


def test_permission_denied(client):

    client.session.request.return_value = response(403)

    with pytest.raises(AuthorizationError):
        client.request("GET", "/me")

    assert client.session.request.call_count == 1


@pytest.mark.parametrize(
    "value, expected",
    [
        ("5", 5.0),
        ("0", 0.0),
        ("-1", None),
        ("inf", None),
        ("nan", None),
        ("invalid", None),
        (None, None),
    ],
)
def test_retry_after_parsing(value, expected):

    assert GraphClient._parse_retry_after(value) == expected


def test_retry_after_http_date():

    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    future = datetime.now(timezone.utc) + timedelta(
        seconds=30
    )

    value = format_datetime(future, usegmt=True)

    delay = GraphClient._parse_retry_after(value)

    assert 0 < delay <= 30


def test_retry_delay_limit(client, monkeypatch):

    sleep = Mock()

    monkeypatch.setattr(
        "exceltrust.connectors.graph_client.time.sleep",
        sleep,
    )

    with pytest.raises(ConnectorError):

        GraphClient._wait(
            client,
            0,
            str(client.network.retry_max_seconds + 1),
        )

    sleep.assert_not_called()


def test_pagination(client):

    client.get_json = Mock(
        side_effect=[
            {
                "value": [{"id": "1"}],
                "@odata.nextLink": (
                    "https://graph.microsoft.com/v1.0/me?page=2"
                ),
            },
            {
                "value": [{"id": "2"}],
            },
        ]
    )

    records = list(client.paginate("/me"))

    assert records == [
        {"id": "1"},
        {"id": "2"},
    ]


def test_pagination_loop(client):

    client.get_json = Mock(
        return_value={
            "value": [],
            "@odata.nextLink": (
                "https://graph.microsoft.com/v1.0/me"
            ),
        }
    )

    with pytest.raises(ConnectorError):
        list(client.paginate("/me"))


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"value": None},
        {"value": "invalid"},
        {"value": [123]},
        {"value": [], "@odata.nextLink": 123},
        {"value": [], "@odata.nextLink": ""},
        {
            "value": [],
            "@odata.nextLink": "https://evil.example/page",
        },
    ],
)
def test_invalid_pagination(client, payload):

    client.get_json = Mock(return_value=payload)

    with pytest.raises(ConnectorError):
        list(client.paginate("/me"))


def test_pagination_limit(client, monkeypatch):

    monkeypatch.setattr(
        "exceltrust.connectors.graph_client.MAX_PAGINATION_PAGES",
        1,
    )

    client.get_json = Mock(
        return_value={
            "value": [],
            "@odata.nextLink": (
                "https://graph.microsoft.com/v1.0/me?page=2"
            ),
        }
    )

    with pytest.raises(ConnectorError):
        list(client.paginate("/me"))

    assert client.get_json.call_count == 1
