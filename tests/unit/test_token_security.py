
"""Token lifecycle and authentication security tests."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from exceltrust.authentication.token_manager import (
    TokenManager,
)

from exceltrust.exceptions import AuthenticationError


@pytest.fixture
def authenticator():

    instance = Mock()

    instance.acquire_token.return_value = {
        "access_token": "synthetic-token",
        "expires_in": 3600,
        "token_type": "Bearer",
    }

    return instance


@pytest.fixture
def clock(monkeypatch):

    current_time = [1000.0]

    monkeypatch.setattr(
        "exceltrust.authentication.token_manager.time.monotonic",
        lambda: current_time[0],
    )

    return current_time


def test_token_caching(authenticator):

    manager = TokenManager(authenticator)

    assert manager.get_token() == "synthetic-token"

    assert manager.get_token() == "synthetic-token"

    authenticator.acquire_token.assert_called_once()


def test_force_refresh(authenticator):

    manager = TokenManager(authenticator)

    manager.get_token()

    authenticator.acquire_token.return_value = {
        "access_token": "replacement-token",
        "expires_in": 3600,
    }

    assert manager.get_token(
        force_refresh=True
    ) == "replacement-token"

    authenticator.acquire_token.assert_called_with(
        force_refresh=True
    )


def test_invalidation(authenticator):

    manager = TokenManager(authenticator)

    manager.get_token()

    manager.invalidate()

    assert not manager.is_valid()

    assert manager.seconds_remaining() == 0

    manager.get_token()

    assert authenticator.acquire_token.call_count == 2


def test_expiration(authenticator, clock):

    manager = TokenManager(authenticator)

    manager.get_token()

    clock[0] += 3601

    assert not manager.is_valid()

    manager.get_token()

    assert authenticator.acquire_token.call_count == 2


def test_proactive_refresh(authenticator, clock):

    manager = TokenManager(
        authenticator,
        refresh_buffer_seconds=120,
    )

    manager.get_token()

    clock[0] += 3490

    manager.get_token()

    assert authenticator.acquire_token.call_count == 2


def test_short_lived_token(authenticator, clock):

    authenticator.acquire_token.return_value = {
        "access_token": "short-lived-token",
        "expires_in": 60,
    }

    manager = TokenManager(authenticator)

    manager.get_token()

    manager.get_token()

    authenticator.acquire_token.assert_called_once()

    clock[0] += 49

    manager.get_token()

    assert authenticator.acquire_token.call_count == 2


@pytest.mark.parametrize(
    "lifetime",
    [
        None,
        0,
        -1,
        True,
        False,
        "invalid",
        float("inf"),
        float("-inf"),
        float("nan"),
    ],
)
def test_invalid_token_lifetime(
    authenticator,
    lifetime,
):

    authenticator.acquire_token.return_value = {
        "access_token": "synthetic-token",
        "expires_in": lifetime,
    }

    manager = TokenManager(authenticator)

    with pytest.raises(AuthenticationError):

        manager.get_token()

    assert not manager.is_valid()


def test_missing_expiration(authenticator):

    authenticator.acquire_token.return_value = {
        "access_token": "synthetic-token",
    }

    manager = TokenManager(authenticator)

    with pytest.raises(AuthenticationError):

        manager.get_token()


@pytest.mark.parametrize(
    "token",
    [
        None,
        "",
        123,
        " ",
        "token with spaces",
        "token\ninjection",
        "token\r\ninjection",
        "token\tinjection",
        "token\x00",
        "token\x7f",
        "token\u00e9",
    ],
)
def test_invalid_access_token(
    authenticator,
    token,
):

    authenticator.acquire_token.return_value = {
        "access_token": token,
        "expires_in": 3600,
    }

    manager = TokenManager(authenticator)

    with pytest.raises(AuthenticationError):

        manager.get_token()

    assert not manager.is_valid()


def test_invalid_token_type(authenticator):

    authenticator.acquire_token.return_value = {
        "access_token": "synthetic-token",
        "expires_in": 3600,
        "token_type": "unsupported",
    }

    manager = TokenManager(authenticator)

    with pytest.raises(AuthenticationError):

        manager.get_token()


def test_failed_refresh_clears_token(authenticator):

    manager = TokenManager(authenticator)

    manager.get_token()

    authenticator.acquire_token.side_effect = (
        RuntimeError("Synthetic authentication failure")
    )

    with pytest.raises(AuthenticationError):

        manager.get_token(force_refresh=True)

    assert not manager.is_valid()

    assert manager.seconds_remaining() == 0


def test_error_does_not_expose_credentials(
    authenticator,
):

    authenticator.acquire_token.side_effect = (
        RuntimeError(
            "client_secret=private-synthetic-secret"
        )
    )

    manager = TokenManager(authenticator)

    with pytest.raises(AuthenticationError) as error:

        manager.get_token()

    assert (
        "private-synthetic-secret"
        not in str(error.value)
    )

    assert error.value.__suppress_context__


def test_concurrent_token_requests(authenticator):

    manager = TokenManager(authenticator)

    with ThreadPoolExecutor(max_workers=8) as executor:

        tokens = list(
            executor.map(
                lambda _: manager.get_token(),
                range(50),
            )
        )

    assert all(
        token == "synthetic-token"
        for token in tokens
    )

    authenticator.acquire_token.assert_called_once()


def test_authorization_headers(authenticator):

    manager = TokenManager(authenticator)

    headers = manager.authorization_headers()

    assert headers == {
        "Authorization": "Bearer synthetic-token",
        "Accept": "application/json",
    }


@pytest.mark.parametrize(
    "buffer",
    [-1, True, 1.5, "120", None],
)
def test_invalid_refresh_buffer(
    authenticator,
    buffer,
):

    with pytest.raises(ValueError):

        TokenManager(
            authenticator,
            refresh_buffer_seconds=buffer,
        )
