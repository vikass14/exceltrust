"""Microsoft Entra authentication tests with MSAL mocked out."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from exceltrust.authentication import msal_auth
from exceltrust.authentication.msal_auth import (
    APPLICATION_SCOPES,
    DELEGATED_SCOPES,
    MicrosoftAuthenticator,
)
from exceltrust.config import AuthenticationMode, AuthenticationSettings
from exceltrust.exceptions import AuthenticationError, ConfigurationError

TOKEN = {"access_token": "synthetic", "expires_in": 3600}


@pytest.fixture
def msal_apps(monkeypatch):

    public = MagicMock(name="PublicClientApplication")
    confidential = MagicMock(name="ConfidentialClientApplication")

    monkeypatch.setattr(msal_auth.msal, "PublicClientApplication", public)
    monkeypatch.setattr(
        msal_auth.msal,
        "ConfidentialClientApplication",
        confidential,
    )

    return public, confidential


def settings(mode, secret=None):

    return AuthenticationSettings(
        _env_file=None,
        tenant_id="tenant-1",
        client_id="client-1",
        client_secret=secret,
        mode=mode,
    )


@pytest.fixture
def device(msal_apps):

    prompts = []
    authenticator = MicrosoftAuthenticator(
        settings(AuthenticationMode.DEVICE_CODE),
        device_prompt=prompts.append,
    )

    return authenticator, msal_apps[0].return_value, prompts


@pytest.fixture
def service(msal_apps):

    authenticator = MicrosoftAuthenticator(
        settings(AuthenticationMode.CLIENT_CREDENTIALS, "s3cret"),
    )

    return authenticator, msal_apps[1].return_value


def test_missing_ids_are_rejected(msal_apps):

    with pytest.raises(ConfigurationError):
        MicrosoftAuthenticator(
            AuthenticationSettings(_env_file=None, tenant_id=None, client_id=None)
        )


def test_client_credentials_require_secret(msal_apps):

    with pytest.raises(ConfigurationError):
        MicrosoftAuthenticator(settings(AuthenticationMode.CLIENT_CREDENTIALS))


def test_device_code_uses_public_client_and_delegated_scopes(msal_apps, device):

    authenticator, _, _ = device
    public, confidential = msal_apps

    public.assert_called_once_with(
        client_id="client-1",
        authority="https://login.microsoftonline.com/tenant-1",
    )
    confidential.assert_not_called()
    assert authenticator.scopes == list(DELEGATED_SCOPES)


def test_client_credentials_use_confidential_client(msal_apps, service):

    authenticator, _ = service
    _, confidential = msal_apps

    assert confidential.call_args.kwargs["client_credential"] == "s3cret"
    assert authenticator.scopes == list(APPLICATION_SCOPES)


def test_client_credentials_token(service):

    authenticator, app = service
    app.acquire_token_for_client.return_value = TOKEN

    assert authenticator.acquire_token() == TOKEN
    app.acquire_token_for_client.assert_called_once_with(
        scopes=list(APPLICATION_SCOPES)
    )


def test_cached_account_is_used_silently(device):

    authenticator, app, prompts = device
    app.get_accounts.return_value = [{"username": "a"}]
    app.acquire_token_silent.return_value = TOKEN

    assert authenticator.acquire_token(force_refresh=True) == TOKEN

    assert app.acquire_token_silent.call_args.kwargs["force_refresh"] is True
    app.initiate_device_flow.assert_not_called()
    assert prompts == []


def test_device_flow_when_no_cached_token(device):

    authenticator, app, prompts = device
    app.get_accounts.return_value = []
    app.initiate_device_flow.return_value = {
        "user_code": "ABC",
        "message": "Go to https://microsoft.com/devicelogin",
    }
    app.acquire_token_by_device_flow.return_value = TOKEN

    assert authenticator.acquire_token() == TOKEN
    assert prompts == ["Go to https://microsoft.com/devicelogin"]


def test_device_flow_after_failed_silent_refresh(device):

    authenticator, app, prompts = device
    app.get_accounts.return_value = [{"username": "a"}]
    app.acquire_token_silent.return_value = None
    app.initiate_device_flow.return_value = {"user_code": "X", "message": "m"}
    app.acquire_token_by_device_flow.return_value = TOKEN

    assert authenticator.acquire_token() == TOKEN
    assert prompts == ["m"]


def test_multiple_cached_accounts_are_refused(device):

    authenticator, app, _ = device
    app.get_accounts.return_value = [{"username": "a"}, {"username": "b"}]

    with pytest.raises(AuthenticationError, match="Multiple"):
        authenticator.acquire_token()


def test_device_flow_that_cannot_start(device):

    authenticator, app, _ = device
    app.get_accounts.return_value = []
    app.initiate_device_flow.return_value = {"error": "invalid_client"}

    with pytest.raises(AuthenticationError):
        authenticator.acquire_token()


def test_error_response_is_refused(service):

    authenticator, app = service
    app.acquire_token_for_client.return_value = {
        "error": "invalid_client",
        "error_description": "AADSTS7000215 bad secret s3cret",
    }

    with pytest.raises(AuthenticationError) as raised:
        authenticator.acquire_token()

    assert "s3cret" not in str(raised.value)


def test_unexpected_msal_failure_is_wrapped(service):

    authenticator, app = service
    app.acquire_token_for_client.side_effect = RuntimeError("network down")

    with pytest.raises(AuthenticationError) as raised:
        authenticator.acquire_token()

    assert isinstance(raised.value.__cause__, RuntimeError)
