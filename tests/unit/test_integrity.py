"""Tests for Excel workbook integrity validation."""

import zipfile

import pytest
from openpyxl import Workbook

from exceltrust.config import SecurityConfig
from exceltrust.exceptions import FileIntegrityError
from exceltrust.validation.integrity import (
    assert_file_integrity,
    integrity_passed,
    validate_file_integrity,
)


@pytest.fixture
def valid_workbook(tmp_path):

    path = tmp_path / "valid.xlsx"

    workbook = Workbook()
    sheet = workbook.active

    sheet.append(["ID", "Name", "Score"])
    sheet.append([1, "Synthetic A", 50])
    sheet.append([2, "Synthetic B", 75])

    workbook.save(path)
    workbook.close()

    return path


def test_valid_workbook(valid_workbook):

    results = validate_file_integrity(valid_workbook)

    assert integrity_passed(results)


def test_checksum_is_recorded(valid_workbook):

    results = validate_file_integrity(valid_workbook)

    checksum = next(
        result.observed
        for result in results
        if result.check_name == "sha256"
    )

    assert len(checksum) == 64


def test_missing_workbook(tmp_path):

    results = validate_file_integrity(
        tmp_path / "missing.xlsx"
    )

    assert not integrity_passed(results)


def test_empty_workbook(tmp_path):

    path = tmp_path / "empty.xlsx"
    path.touch()

    assert not integrity_passed(
        validate_file_integrity(path)
    )


def test_fake_workbook(tmp_path):

    path = tmp_path / "fake.xlsx"
    path.write_text("Not an Excel workbook")

    assert not integrity_passed(
        validate_file_integrity(path)
    )


def test_unsupported_extension(tmp_path):

    path = tmp_path / "data.txt"
    path.write_text("Example")

    assert not integrity_passed(
        validate_file_integrity(path)
    )


def test_missing_workbook_component(tmp_path):

    path = tmp_path / "invalid.xlsx"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")

    assert not integrity_passed(
        validate_file_integrity(path)
    )


def test_unsafe_archive_path(tmp_path):

    path = tmp_path / "unsafe.xlsx"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("../unsafe.txt", "test")

    assert not integrity_passed(
        validate_file_integrity(path)
    )


def test_file_size_limit(tmp_path):

    path = tmp_path / "large.xlsx"

    path.write_bytes(
        b"x" * (2 * 1024 * 1024)
    )

    security = SecurityConfig(max_file_size_mb=1)

    assert not integrity_passed(
        validate_file_integrity(path, security)
    )


def test_compression_ratio_limit(tmp_path):

    path = tmp_path / "compressed.xlsx"

    with zipfile.ZipFile(
        path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:

        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("large.txt", "A" * 100000)

    security = SecurityConfig(
        max_zip_compression_ratio=10
    )

    assert not integrity_passed(
        validate_file_integrity(path, security)
    )


def test_assert_valid_integrity(valid_workbook):

    results = assert_file_integrity(valid_workbook)

    assert integrity_passed(results)


def test_assert_invalid_integrity(tmp_path):

    with pytest.raises(FileIntegrityError):

        assert_file_integrity(
            tmp_path / "missing.xlsx"
        )


def test_empty_results_fail():

    assert not integrity_passed([])
