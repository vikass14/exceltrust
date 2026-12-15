"""Do secrets and personal data stay out of logs and provenance?"""

from __future__ import annotations

import pytest

from exceltrust.governance.security import (
    REDACTED,
    is_sensitive_key,
    redact_sensitive,
    redact_text,
)

pytestmark = pytest.mark.efficacy

SECRET = "s3cr3t-VALUE-123"


@pytest.mark.parametrize(
    "text",
    [
        f"password={SECRET}",
        f"client_secret: {SECRET}",
        f"access_token={SECRET}&x=1",
        f"Authorization: Bearer {SECRET}",
        f"https://contoso.sharepoint.com/file?sig={SECRET}",
        "contact jane.doe@example.org",
    ],
)
def test_known_secret_patterns_are_removed(text):

    result = redact_text(text)

    assert SECRET not in result
    assert "jane.doe@example.org" not in result


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "clientSecret",
        "X-Api-Key",
        "refreshToken",
        "AccessTOKEN",
        "participant_id",
        "cellValues",
    ],
)
def test_sensitive_keys_are_redacted_at_any_depth(key):

    payload = {"outer": [{"inner": {key: SECRET}}]}

    assert redact_sensitive(payload) == {
        "outer": [{"inner": {key: REDACTED}}]
    }


def test_non_sensitive_data_is_left_alone():

    payload = {"sheet": "Data", "rows": 10, "ok": True, "ratio": 0.5}

    assert redact_sensitive(payload) == payload


@pytest.mark.xfail(
    strict=True,
    reason=(
        "BUG: secrets inside JSON-style text are not redacted, because the "
        'pattern expects password= or password: and not "password": '
    ),
)
def test_json_body_in_error_message_is_redacted():

    assert SECRET not in redact_text(f'{{"password": "{SECRET}"}}')


@pytest.mark.xfail(
    strict=True,
    reason="BUG: HTTP Basic credentials are not redacted, only Bearer.",
)
def test_basic_auth_header_is_redacted():

    assert "dXNlcjpwYXNz" not in redact_text(
        "Authorization: Basic dXNlcjpwYXNz"
    )


@pytest.mark.xfail(
    strict=True,
    reason="BUG: a bare token=... in text is not redacted.",
)
def test_bare_token_parameter_is_redacted():

    assert SECRET not in redact_text(f"token={SECRET}")


@pytest.mark.xfail(
    strict=True,
    reason="GAP: keys such as secretKey, pwd and ClientSecretValue are missed.",
)
@pytest.mark.parametrize("key", ["secretKey", "pwd", "ClientSecretValue"])
def test_common_secret_key_variants_are_detected(key):

    assert is_sensitive_key(key)


@pytest.mark.xfail(
    strict=True,
    reason="BUG: values inside a set are returned without redaction.",
)
def test_sets_are_redacted():

    result = redact_sensitive({"values": {f"password={SECRET}"}})

    assert SECRET not in str(result)
