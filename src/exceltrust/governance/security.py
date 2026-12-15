"""Security utilities for ExcelTrust."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from exceltrust.exceptions import SecurityError


REDACTED = "[REDACTED]"

SENSITIVE_KEYS = {
    "password",
    "passwd",
    "secret",
    "client_secret",
    "access_token",
    "refresh_token",
    "id_token",
    "token",
    "authorization",
    "api_key",
    "apikey",
    "private_key",
    "credentials",
    "cookie",
    "set_cookie",
    "download_url",
    "upload_url",
    "email",
    "email_address",
    "date_of_birth",
    "dob",
    "participant_id",
    "patient_id",
    "cell_value",
    "cell_values",
}

SENSITIVE_KEY_PARTS = {
    "password",
    "passwd",
    "pwd",
    "passcode",
    "secret",
}

REDACTED_FIELD_PATTERN = (
    r"password|passwd|pwd|secret|client_secret|token|access_token|"
    r"refresh_token|id_token|api_key|apikey|sig"
)

TEXT_PATTERNS = (
    (
        re.compile(
            r"(?i)\bAuthorization\s*[:=]\s*Basic\s+[^\s,;\"']+"
        ),
        "Authorization: Basic [REDACTED]",
    ),
    (
        re.compile(
            r"(?i)([\"'])(" + REDACTED_FIELD_PATTERN + r")\1\s*:\s*"
            r"(\"[^\"]*\"|'[^']*'|[^\s,}\]]+)"
        ),
        r'\1\2\1: "[REDACTED]"',
    ),
    (
        re.compile(
            r"(?i)\bBearer\s+[^\s,;]+"
        ),
        "Bearer [REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\b(" + REDACTED_FIELD_PATTERN + r")"
            r"\s*[:=]\s*[^\s&;,]+"
        ),
        r"\1=[REDACTED]",
    ),
    (
        re.compile(
            r"\b[A-Za-z0-9._%+-]+@"
            r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
        ),
        REDACTED,
    ),
    (
        re.compile(
            r"https?://[^\s<>\"']+",
            re.IGNORECASE,
        ),
        "[REDACTED_URL]",
    ),
)


def normalise_key(key: str) -> str:
    """Normalise keys before sensitive-field detection."""

    key = re.sub(
        r"([a-z0-9])([A-Z])",
        r"\1_\2",
        key,
    )

    return (
        key.strip()
        .lower()
        .replace("-", "_")
        .replace(" ", "_")
    )


def is_sensitive_key(key: str) -> bool:
    """Identify known sensitive metadata fields."""

    normalised = normalise_key(key)

    return (
        normalised in SENSITIVE_KEYS
        or normalised.endswith(
            ("_password", "_secret", "_token", "_api_key")
        )
        or bool(
            SENSITIVE_KEY_PARTS.intersection(
                normalised.split("_")
            )
        )
    )


def redact_text(value: str) -> str:
    """Redact recognised sensitive patterns."""

    result = value

    for pattern, replacement in TEXT_PATTERNS:
        result = pattern.sub(replacement, result)

    return result


def redact_sensitive(data: Any) -> Any:
    """Recursively redact recognised sensitive information."""

    if isinstance(data, Mapping):

        return {
            str(key): (
                REDACTED
                if is_sensitive_key(str(key))
                else redact_sensitive(value)
            )
            for key, value in data.items()
        }

    if isinstance(data, (list, tuple, set, frozenset)):
        return [
            redact_sensitive(value)
            for value in data
        ]

    if isinstance(data, str):
        return redact_text(data)

    return data


def validate_filename(filename: str) -> str:
    """Reject unsafe or ambiguous filenames."""

    if not filename or not filename.strip():
        raise SecurityError("Filename cannot be empty.")

    if filename in {".", ".."}:
        raise SecurityError("Unsafe filename.")

    if any(
        char in filename
        for char in '<>:"/\\|?*'
    ):
        raise SecurityError(
            "Filename contains forbidden characters."
        )

    if any(ord(char) < 32 for char in filename):
        raise SecurityError(
            "Filename contains control characters."
        )

    if filename.endswith((" ", ".")):
        raise SecurityError(
            "Filename has an unsafe trailing character."
        )

    reserved = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }

    stem = filename.split(".")[0].upper()

    if stem in reserved:
        raise SecurityError(
            "Reserved operating-system filename."
        )

    return filename


def ensure_within_directory(
    path: str | Path,
    root: str | Path,
) -> Path:
    """Reject paths that resolve outside an approved directory."""

    root_path = Path(root).resolve()
    candidate = Path(path).resolve()

    if not candidate.is_relative_to(root_path):
        raise SecurityError(
            "Path is outside the approved directory."
        )

    return candidate


def safe_join(
    root: str | Path,
    filename: str,
) -> Path:
    """Construct a safe destination path."""

    validate_filename(filename)

    root_path = Path(root).resolve()
    candidate = root_path / filename

    if candidate.is_symlink():
        raise SecurityError(
            "Symbolic-link destinations are not accepted."
        )

    return ensure_within_directory(
        candidate,
        root_path,
    )


def assert_no_overwrite(
    path: str | Path,
) -> None:
    """Reject existing destination paths."""

    path = Path(path)

    if path.exists() or path.is_symlink():
        raise SecurityError(
            "Destination already exists."
        )
