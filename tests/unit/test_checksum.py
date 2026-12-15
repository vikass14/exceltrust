"""Tests for file fingerprinting."""

import hashlib

import pytest

from exceltrust.exceptions import FileIntegrityError
from exceltrust.governance.checksum import (
    assert_checksum,
    compare_files,
    fingerprint_file,
    sha256_bytes,
    sha256_file,
    sha256_json,
    sha256_text,
    verify_checksum,
    verify_source_unchanged,
)


@pytest.fixture
def sample_file(tmp_path):
    path = tmp_path / "sample.xlsx"
    path.write_bytes(b"ExcelTrust test content")
    return path


def test_sha256_file(sample_file):
    expected = hashlib.sha256(
        b"ExcelTrust test content"
    ).hexdigest()

    assert sha256_file(sample_file) == expected


def test_sha256_bytes():
    assert sha256_bytes(b"abc") == hashlib.sha256(
        b"abc"
    ).hexdigest()


def test_sha256_text():
    assert sha256_text("abc") == sha256_bytes(b"abc")


def test_json_hash_is_deterministic():
    assert sha256_json(
        {"a": 1, "b": 2}
    ) == sha256_json(
        {"b": 2, "a": 1}
    )


def test_json_hash_changes():
    assert sha256_json(
        {"a": 1}
    ) != sha256_json(
        {"a": 2}
    )


def test_checksum_verification(sample_file):
    checksum = sha256_file(sample_file)

    assert verify_checksum(sample_file, checksum)


def test_modified_file_detected(sample_file):
    checksum = sha256_file(sample_file)

    sample_file.write_bytes(b"Modified content")

    assert not verify_checksum(sample_file, checksum)


def test_assert_checksum_failure(sample_file):
    with pytest.raises(FileIntegrityError):
        assert_checksum(sample_file, "0" * 64)


def test_missing_file(tmp_path):
    with pytest.raises(FileIntegrityError):
        sha256_file(tmp_path / "missing.xlsx")


def test_identical_files(sample_file, tmp_path):
    second = tmp_path / "copy.xlsx"
    second.write_bytes(sample_file.read_bytes())

    assert compare_files(sample_file, second)


def test_different_files(sample_file, tmp_path):
    second = tmp_path / "different.xlsx"
    second.write_bytes(b"Different")

    assert not compare_files(sample_file, second)


def test_fingerprint(sample_file):
    result = fingerprint_file(sample_file)

    assert result["name"] == "sample.xlsx"
    assert result["extension"] == ".xlsx"
    assert result["size_bytes"] > 0
    assert len(result["sha256"]) == 64


def test_source_unchanged(sample_file):
    checksum = sha256_file(sample_file)

    verify_source_unchanged(sample_file, checksum)


def test_source_changed(sample_file):
    checksum = sha256_file(sample_file)

    sample_file.write_bytes(b"Unexpected modification")

    with pytest.raises(FileIntegrityError):
        verify_source_unchanged(sample_file, checksum)


def test_invalid_chunk_size(sample_file):
    with pytest.raises(ValueError):
        sha256_file(sample_file, chunk_size=0)


def test_chunk_sizes_produce_same_hash(sample_file):
    assert sha256_file(
        sample_file, chunk_size=2
    ) == sha256_file(
        sample_file, chunk_size=1024
    )
