
from __future__ import annotations

import shutil
import zipfile

from collections import namedtuple

import pytest
from openpyxl import Workbook

from exceltrust.config import SecurityConfig

from exceltrust.orchestration.storage_capacity import (
    MIB,
    StoragePolicy,
    StorageCapacityManager,
    StorageCapacityError,
    WorkbookExpansionError,
)


DiskUsage = namedtuple(
    "DiskUsage",
    ["total", "used", "free"],
)


# ============================================================
# FIXTURES
# ============================================================


@pytest.fixture
def manager():

    return StorageCapacityManager()


@pytest.fixture
def workbook_path(tmp_path):

    path = tmp_path / "synthetic.xlsx"

    workbook = Workbook()

    sheet = workbook.active

    sheet.title = "Data"

    sheet.append(["ID", "Score"])

    sheet.append([1, 80])
    sheet.append([2, 90])

    workbook.save(path)

    workbook.close()

    return path


def mock_available_storage(
    monkeypatch,
    free_bytes,
):

    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda path: DiskUsage(
            total=20 * 1024**3,
            used=20 * 1024**3 - free_bytes,
            free=free_bytes,
        ),
    )


# ============================================================
# STORAGE POLICY
# ============================================================


def test_default_policy():

    policy = StoragePolicy()

    assert policy.minimum_free_mb == 512

    assert policy.compressed_multiplier == 4.0

    assert policy.uncompressed_multiplier == 2.0

    assert policy.reserve_bytes == 512 * MIB


@pytest.mark.parametrize(
    "value",
    [-1, True, 1.5, "512"],
)
def test_invalid_reserve(value):

    with pytest.raises(ValueError):

        StoragePolicy(
            minimum_free_mb=value
        )


@pytest.mark.parametrize(
    "value",
    [0, -1, True, float("inf"), float("nan"), "4"],
)
def test_invalid_multiplier(value):

    with pytest.raises(ValueError):

        StoragePolicy(
            compressed_multiplier=value
        )


# ============================================================
# SOURCE SIZE VALIDATION
# ============================================================


@pytest.mark.parametrize(
    "size",
    [0, -1, True, 1.5, "100"],
)
def test_invalid_source_size(
    manager,
    size,
):

    with pytest.raises(StorageCapacityError):

        manager.validate_source_size(size)


def test_oversized_workbook(manager):

    maximum = (
        manager.security.max_file_size_mb
        * MIB
    )

    with pytest.raises(StorageCapacityError):

        manager.validate_source_size(
            maximum + 1
        )


def test_maximum_source_size_accepted(manager):

    maximum = (
        manager.security.max_file_size_mb
        * MIB
    )

    manager.validate_source_size(maximum)


# ============================================================
# CAPACITY ASSESSMENT
# ============================================================


def test_sufficient_storage(
    manager,
    tmp_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        2048 * MIB,
    )

    result = manager.assess_before_download(
        tmp_path,
        100 * MIB,
    )

    assert result.passed is True

    assert result.required_bytes == 912 * MIB

    assert result.shortfall_bytes == 0

    result.require()


def test_insufficient_storage(
    manager,
    tmp_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        600 * MIB,
    )

    result = manager.assess_before_download(
        tmp_path,
        100 * MIB,
    )

    assert result.passed is False

    assert result.shortfall_bytes == 312 * MIB

    with pytest.raises(StorageCapacityError):

        result.require()


def test_exact_capacity_boundary(
    manager,
    tmp_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        912 * MIB,
    )

    result = manager.assess_before_download(
        tmp_path,
        100 * MIB,
    )

    assert result.passed is True


def test_one_byte_below_boundary(
    manager,
    tmp_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        912 * MIB - 1,
    )

    result = manager.assess_before_download(
        tmp_path,
        100 * MIB,
    )

    assert result.passed is False

    assert result.shortfall_bytes == 1


def test_custom_storage_policy(
    tmp_path,
    monkeypatch,
):

    manager = StorageCapacityManager(
        policy=StoragePolicy(
            minimum_free_mb=100,
            compressed_multiplier=3,
            uncompressed_multiplier=2,
        )
    )

    mock_available_storage(
        monkeypatch,
        1000 * MIB,
    )

    result = manager.assess_before_download(
        tmp_path,
        100 * MIB,
    )

    assert result.required_bytes == 400 * MIB

    assert result.passed is True


def test_missing_storage_directory(
    manager,
    tmp_path,
):

    with pytest.raises(StorageCapacityError):

        manager.available_bytes(
            tmp_path / "missing"
        )


def test_disk_usage_failure(
    manager,
    tmp_path,
    monkeypatch,
):

    def failed_disk_usage(path):

        raise OSError(
            "SYNTHETIC_SENSITIVE_PATH"
        )

    monkeypatch.setattr(
        shutil,
        "disk_usage",
        failed_disk_usage,
    )

    with pytest.raises(StorageCapacityError) as error:

        manager.available_bytes(tmp_path)

    assert (
        "SYNTHETIC_SENSITIVE_PATH"
        not in str(error.value)
    )


# ============================================================
# WORKBOOK EXPANSION
# ============================================================


def test_valid_workbook_expansion(
    manager,
    workbook_path,
):

    result = manager.inspect_workbook(
        workbook_path
    )

    assert result.compressed_bytes > 0

    assert result.uncompressed_bytes > 0

    assert result.member_count > 0

    assert result.compression_ratio > 0


def test_invalid_zip_rejected(
    manager,
    tmp_path,
):

    path = tmp_path / "invalid.xlsx"

    path.write_bytes(b"Invalid workbook")

    with pytest.raises(WorkbookExpansionError):

        manager.inspect_workbook(path)


def test_empty_zip_rejected(
    manager,
    tmp_path,
):

    path = tmp_path / "empty.xlsx"

    with zipfile.ZipFile(path, "w"):
        pass

    with pytest.raises(WorkbookExpansionError):

        manager.inspect_workbook(path)


def test_unsupported_extension(
    manager,
    tmp_path,
):

    path = tmp_path / "workbook.xls"

    path.write_bytes(b"Unsupported workbook")

    with pytest.raises(WorkbookExpansionError):

        manager.inspect_workbook(path)


def test_expansion_size_limit(tmp_path):

    manager = StorageCapacityManager(
        security=SecurityConfig(
            max_uncompressed_size_mb=1,
        )
    )

    path = tmp_path / "large.xlsx"

    with zipfile.ZipFile(
        path,
        "w",
        compression=zipfile.ZIP_STORED,
    ) as archive:

        archive.writestr(
            "synthetic.xml",
            b"A" * (MIB + 1),
        )

    with pytest.raises(
        WorkbookExpansionError,
        match="uncompressed size limit",
    ):

        manager.inspect_workbook(path)


def test_compression_ratio_limit(tmp_path):

    manager = StorageCapacityManager(
        security=SecurityConfig(
            max_zip_compression_ratio=100,
        )
    )

    path = tmp_path / "compressed.xlsx"

    with zipfile.ZipFile(
        path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:

        archive.writestr(
            "synthetic.xml",
            b"A" * 100_000,
        )

    with pytest.raises(
        WorkbookExpansionError,
        match="compression ratio",
    ):

        manager.inspect_workbook(path)


def test_duplicate_zip_member_rejected(
    manager,
    tmp_path,
):

    path = tmp_path / "duplicate.xlsx"

    with zipfile.ZipFile(path, "w") as archive:

        archive.writestr(
            "synthetic.xml",
            "first",
        )

        with pytest.warns(
            UserWarning,
            match="Duplicate name",
        ):

            archive.writestr(
                "synthetic.xml",
                "second",
            )

    with pytest.raises(
        WorkbookExpansionError,
        match="Duplicate ZIP member",
    ):

        manager.inspect_workbook(path)


# ============================================================
# PRE-PROCESSING ASSESSMENT
# ============================================================


def test_processing_capacity(
    manager,
    tmp_path,
    workbook_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        2048 * MIB,
    )

    result = manager.assess_before_processing(
        tmp_path,
        workbook_path,
    )

    assert result.passed is True

    assert result.phase == "before_processing"

    assert result.estimated_working_bytes > 0


def test_storage_depletion_after_download(
    manager,
    tmp_path,
    workbook_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        2048 * MIB,
    )

    initial = manager.assess_before_download(
        tmp_path,
        workbook_path.stat().st_size,
    )

    assert initial.passed is True

    mock_available_storage(
        monkeypatch,
        100 * MIB,
    )

    processing = manager.assess_before_processing(
        tmp_path,
        workbook_path,
    )

    assert processing.passed is False

    with pytest.raises(StorageCapacityError):

        processing.require()


def test_assessment_serialisation(
    manager,
    tmp_path,
    monkeypatch,
):

    mock_available_storage(
        monkeypatch,
        2048 * MIB,
    )

    result = manager.assess_before_download(
        tmp_path,
        100 * MIB,
    )

    payload = result.to_dict()

    assert payload["passed"] is True

    assert payload["required_bytes"] == 912 * MIB

    assert str(tmp_path) not in str(payload)
