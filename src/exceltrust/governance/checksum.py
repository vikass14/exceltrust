"""File fingerprinting and checksum verification."""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any

from exceltrust.exceptions import FileIntegrityError


DEFAULT_CHUNK_SIZE = 1024 * 1024


def sha256_file(
    path: str | Path,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> str:
    """Calculate a file checksum without loading it into memory."""

    path = Path(path)

    if chunk_size <= 0:
        raise ValueError("Chunk size must be positive.")

    if not path.is_file():
        raise FileIntegrityError(
            f"File does not exist: {path.name}"
        )

    digest = hashlib.sha256()

    try:
        with path.open("rb") as file:
            before = path.stat()

            while chunk := file.read(chunk_size):
                digest.update(chunk)

            after = path.stat()

    except OSError as exc:
        raise FileIntegrityError(
            f"Unable to read file: {path.name}"
        ) from exc

    if (
        before.st_size != after.st_size
        or before.st_mtime_ns != after.st_mtime_ns
        or before.st_ino != after.st_ino
    ):
        raise FileIntegrityError(
            "File changed during checksum calculation."
        )

    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Calculate a checksum for binary content."""

    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Calculate a checksum for UTF-8 text."""

    return sha256_bytes(text.encode("utf-8"))


def canonical_json(data: Any) -> str:
    """Produce deterministic JSON for fingerprinting."""

    return json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_json(data: Any) -> str:
    """Calculate a deterministic JSON fingerprint."""

    return sha256_text(canonical_json(data))


def verify_checksum(
    path: str | Path,
    expected_checksum: str,
) -> bool:
    """Check whether a file matches an expected checksum."""

    actual_checksum = sha256_file(path)

    return hmac.compare_digest(
        actual_checksum,
        expected_checksum.lower(),
    )


def assert_checksum(
    path: str | Path,
    expected_checksum: str,
) -> None:
    """Raise an exception when a checksum does not match."""

    if not verify_checksum(path, expected_checksum):
        raise FileIntegrityError(
            f"Checksum mismatch: {Path(path).name}"
        )


def compare_files(
    first: str | Path,
    second: str | Path,
) -> bool:
    """Determine whether two files have identical content."""

    return hmac.compare_digest(
        sha256_file(first),
        sha256_file(second),
    )


def fingerprint_file(
    path: str | Path,
) -> dict[str, Any]:
    """Return a file fingerprint and basic metadata."""

    path = Path(path)

    checksum = sha256_file(path)
    stat = path.stat()

    return {
        "name": path.name,
        "extension": path.suffix.lower(),
        "size_bytes": stat.st_size,
        "modified_ns": stat.st_mtime_ns,
        "sha256": checksum,
    }


def verify_source_unchanged(
    path: str | Path,
    original_checksum: str,
) -> None:
    """Verify that processing has not modified the source."""

    if not verify_checksum(path, original_checksum):
        raise FileIntegrityError(
            "Source file was modified during processing."
        )
