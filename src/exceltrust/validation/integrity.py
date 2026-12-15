"""Excel file integrity and archive safety validation."""

from __future__ import annotations

import zipfile
import zlib
from pathlib import Path, PurePosixPath

from exceltrust.config import SecurityConfig
from exceltrust.exceptions import (
    FileIntegrityError,
    UnsupportedFileError,
)
from exceltrust.governance.checksum import sha256_file
from exceltrust.models import (
    Severity,
    ValidationResult,
    ValidationStatus,
)


ZIP_EXTENSIONS = {".xlsx", ".xlsm", ".xlsb"}

SUPPORTED_EXTENSIONS = ZIP_EXTENSIONS | {".xls"}

OLE_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")


def validate_file_exists(path: Path) -> None:
    """Ensure the input is a readable regular file."""

    if not path.is_file():
        raise FileIntegrityError(
            f"File not found: {path.name}"
        )

    if path.is_symlink():
        raise FileIntegrityError(
            "Symbolic links are not accepted."
        )

    if path.stat().st_size == 0:
        raise FileIntegrityError("File is empty.")


def validate_extension(path: Path) -> None:
    """Validate the declared Excel extension."""

    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise UnsupportedFileError(
            f"Unsupported extension: {path.suffix}"
        )


def validate_file_size(
    path: Path,
    security: SecurityConfig,
) -> None:
    """Enforce the configured maximum input size."""

    maximum = security.max_file_size_mb * 1024 * 1024

    if path.stat().st_size > maximum:
        raise FileIntegrityError(
            "File exceeds configured size limit."
        )


def validate_archive_member(name: str) -> None:
    """Reject unsafe archive member paths."""

    normalised = name.replace("\\", "/")
    member = PurePosixPath(normalised)

    if (
        member.is_absolute()
        or ".." in member.parts
        or (
            member.parts
            and ":" in member.parts[0]
        )
    ):
        raise FileIntegrityError(
            "Unsafe archive member path detected."
        )


def validate_zip_workbook(
    path: Path,
    security: SecurityConfig,
) -> None:
    """Validate OOXML workbook structure and ZIP safety."""

    if not zipfile.is_zipfile(path):
        raise FileIntegrityError(
            "Workbook is not a valid ZIP archive."
        )

    maximum = (
        security.max_uncompressed_size_mb
        * 1024
        * 1024
    )

    try:
        with zipfile.ZipFile(path, "r") as archive:

            members = archive.infolist()
            names = archive.namelist()

            if len(names) != len(set(names)):
                raise FileIntegrityError(
                    "Duplicate archive members detected."
                )

            if "[Content_Types].xml" not in names:
                raise FileIntegrityError(
                    "Missing Excel content-types manifest."
                )

            workbook_part = (
                "xl/workbook.bin"
                if path.suffix.lower() == ".xlsb"
                else "xl/workbook.xml"
            )

            if workbook_part not in names:
                raise FileIntegrityError(
                    "Missing workbook component."
                )

            total_size = 0

            for member in members:

                validate_archive_member(member.filename)

                if member.flag_bits & 0x1:
                    raise FileIntegrityError(
                        "Encrypted archive members are unsupported."
                    )

                total_size += member.file_size

                if total_size > maximum:
                    raise FileIntegrityError(
                        "Uncompressed archive exceeds safety limit."
                    )

                if member.file_size > 0:

                    ratio = (
                        member.file_size
                        / max(member.compress_size, 1)
                    )

                    if ratio > security.max_zip_compression_ratio:
                        raise FileIntegrityError(
                            "Suspicious ZIP compression ratio."
                        )

            corrupt_member = archive.testzip()

            if corrupt_member is not None:
                raise FileIntegrityError(
                    "Archive CRC validation failed."
                )

    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        OSError,
        RuntimeError,
        NotImplementedError,
    ) as exc:
        raise FileIntegrityError(
            "Unable to validate Excel archive."
        ) from exc


def validate_ole_workbook(path: Path) -> None:
    """Check the signature of a legacy Excel container."""

    with path.open("rb") as file:
        signature = file.read(8)

    if signature != OLE_SIGNATURE:
        raise FileIntegrityError(
            "Invalid legacy Excel container signature."
        )


def validate_file_integrity(
    path: str | Path,
    security: SecurityConfig | None = None,
) -> list[ValidationResult]:
    """Execute preliminary file integrity checks."""

    path = Path(path)
    security = security or SecurityConfig()

    results: list[ValidationResult] = []

    checks = [
        (
            "file_exists",
            lambda: validate_file_exists(path),
        ),
        (
            "supported_extension",
            lambda: validate_extension(path),
        ),
        (
            "file_size",
            lambda: validate_file_size(path, security),
        ),
    ]

    for check_name, check in checks:

        try:
            check()

        except (
            FileIntegrityError,
            UnsupportedFileError,
            OSError,
        ) as exc:

            results.append(
                ValidationResult(
                    check_name=check_name,
                    status=ValidationStatus.FAILED,
                    severity=Severity.ERROR,
                    message=str(exc),
                )
            )

            return results

        results.append(
            ValidationResult(
                check_name=check_name,
                status=ValidationStatus.PASSED,
                message="Check completed successfully.",
            )
        )

    try:

        if path.suffix.lower() in ZIP_EXTENSIONS:

            validate_zip_workbook(path, security)

            results.append(
                ValidationResult(
                    check_name="workbook_container",
                    status=ValidationStatus.PASSED,
                    message="ZIP structure and CRC checks passed.",
                )
            )

        else:

            validate_ole_workbook(path)

            results.append(
                ValidationResult(
                    check_name="workbook_container",
                    status=ValidationStatus.WARNING,
                    severity=Severity.WARNING,
                    message=(
                        "Legacy container signature verified. "
                        "Full workbook parsing remains required."
                    ),
                )
            )

        results.append(
            ValidationResult(
                check_name="sha256",
                status=ValidationStatus.PASSED,
                observed=sha256_file(path),
                message="File fingerprint calculated.",
            )
        )

    except (
        FileIntegrityError,
        OSError,
    ) as exc:

        results.append(
            ValidationResult(
                check_name="container_or_checksum",
                status=ValidationStatus.FAILED,
                severity=Severity.ERROR,
                message=str(exc),
            )
        )

    return results


def integrity_passed(
    results: list[ValidationResult],
) -> bool:
    """Determine whether any preliminary checks failed."""

    return bool(results) and not any(
        result.status == ValidationStatus.FAILED
        for result in results
    )


def assert_file_integrity(
    path: str | Path,
    security: SecurityConfig | None = None,
) -> list[ValidationResult]:
    """Reject files that fail preliminary integrity checks."""

    results = validate_file_integrity(path, security)

    if not integrity_passed(results):

        failures = [
            result.message
            for result in results
            if result.status == ValidationStatus.FAILED
        ]

        raise FileIntegrityError("; ".join(failures))

    return results
