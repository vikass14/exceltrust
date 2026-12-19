
"""Storage capacity assessment for workbook processing."""

from __future__ import annotations

import math
import shutil
import zipfile

from dataclasses import asdict, dataclass
from pathlib import Path

from exceltrust.config import SecurityConfig
from exceltrust.exceptions import PipelineError
from exceltrust.governance.retention import (
    reject_symbolic_links,
)


MIB = 1024 * 1024


# ============================================================
# EXCEPTIONS
# ============================================================


class StorageCapacityError(PipelineError):
    """Insufficient or unavailable temporary storage."""


class WorkbookExpansionError(StorageCapacityError):
    """Workbook exceeds permitted expansion limits."""


# ============================================================
# STORAGE POLICY
# ============================================================


@dataclass(frozen=True)
class StoragePolicy:
    """Configurable temporary storage requirements."""

    minimum_free_mb: int = 512

    compressed_multiplier: float = 4.0

    uncompressed_multiplier: float = 2.0

    def __post_init__(self):

        if (
            isinstance(self.minimum_free_mb, bool)
            or not isinstance(self.minimum_free_mb, int)
            or self.minimum_free_mb < 0
        ):

            raise ValueError(
                "Minimum free storage must be "
                "a non-negative integer."
            )

        for multiplier in (
            self.compressed_multiplier,
            self.uncompressed_multiplier,
        ):

            if (
                isinstance(multiplier, bool)
                or not isinstance(multiplier, (int, float))
                or not math.isfinite(multiplier)
                or multiplier < 1
            ):

                raise ValueError(
                    "Storage multipliers must be "
                    "finite numbers greater than "
                    "or equal to one."
                )

    @property
    def reserve_bytes(self) -> int:

        return self.minimum_free_mb * MIB


# ============================================================
# WORKBOOK EXPANSION ASSESSMENT
# ============================================================


@dataclass(frozen=True)
class WorkbookExpansion:

    compressed_bytes: int

    uncompressed_bytes: int

    member_count: int

    compression_ratio: float

    def to_dict(self) -> dict:

        return asdict(self)


# ============================================================
# CAPACITY ASSESSMENT
# ============================================================


@dataclass(frozen=True)
class CapacityAssessment:

    phase: str

    available_bytes: int

    estimated_working_bytes: int

    reserve_bytes: int

    required_bytes: int

    shortfall_bytes: int

    passed: bool

    def to_dict(self) -> dict:

        return asdict(self)

    def require(self) -> None:

        if not self.passed:

            raise StorageCapacityError(
                "Insufficient temporary storage capacity."
            )


# ============================================================
# STORAGE CAPACITY MANAGER
# ============================================================


class StorageCapacityManager:
    """Assess storage before downloading and processing."""

    def __init__(
        self,
        security: SecurityConfig | None = None,
        policy: StoragePolicy | None = None,
    ):

        self.security = (
            security
            if security is not None
            else SecurityConfig()
        )

        self.policy = (
            policy
            if policy is not None
            else StoragePolicy()
        )

    # --------------------------------------------------------
    # SOURCE SIZE VALIDATION
    # --------------------------------------------------------

    def validate_source_size(
        self,
        source_size_bytes: int,
    ) -> None:

        if (
            isinstance(source_size_bytes, bool)
            or not isinstance(source_size_bytes, int)
            or source_size_bytes <= 0
        ):

            raise StorageCapacityError(
                "Source workbook size must be "
                "a positive integer."
            )

        maximum_bytes = (
            self.security.max_file_size_mb * MIB
        )

        if source_size_bytes > maximum_bytes:

            raise StorageCapacityError(
                "Source workbook exceeds the "
                "configured file size limit."
            )

    # --------------------------------------------------------
    # AVAILABLE DISK SPACE
    # --------------------------------------------------------

    def available_bytes(
        self,
        directory: str | Path,
    ) -> int:

        path = Path(directory).absolute()

        reject_symbolic_links(path)

        if not path.is_dir():

            raise StorageCapacityError(
                "Storage assessment requires "
                "an existing directory."
            )

        try:

            usage = shutil.disk_usage(path)

        except OSError:

            raise StorageCapacityError(
                "Unable to determine available storage."
            ) from None

        if (
            isinstance(usage.free, bool)
            or not isinstance(usage.free, int)
            or usage.free < 0
        ):

            raise StorageCapacityError(
                "Invalid available storage measurement."
            )

        return usage.free

    # --------------------------------------------------------
    # GENERAL CAPACITY ASSESSMENT
    # --------------------------------------------------------

    def _assess(
        self,
        directory: str | Path,
        estimated_working_bytes: int,
        phase: str,
    ) -> CapacityAssessment:

        available = self.available_bytes(directory)

        reserve = self.policy.reserve_bytes

        required = estimated_working_bytes + reserve

        shortfall = max(
            0,
            required - available,
        )

        return CapacityAssessment(
            phase=phase,
            available_bytes=available,
            estimated_working_bytes=estimated_working_bytes,
            reserve_bytes=reserve,
            required_bytes=required,
            shortfall_bytes=shortfall,
            passed=available >= required,
        )

    # --------------------------------------------------------
    # PRE-DOWNLOAD ASSESSMENT
    # --------------------------------------------------------

    def assess_before_download(
        self,
        directory: str | Path,
        source_size_bytes: int,
    ) -> CapacityAssessment:

        self.validate_source_size(source_size_bytes)

        estimated = math.ceil(
            source_size_bytes
            * self.policy.compressed_multiplier
        )

        return self._assess(
            directory=directory,
            estimated_working_bytes=estimated,
            phase="before_download",
        )

    # --------------------------------------------------------
    # WORKBOOK EXPANSION INSPECTION
    # --------------------------------------------------------

    def inspect_workbook(
        self,
        workbook_path: str | Path,
    ) -> WorkbookExpansion:

        path = Path(workbook_path).absolute()

        reject_symbolic_links(path)

        if not path.is_file():

            raise WorkbookExpansionError(
                "Workbook is unavailable for "
                "expansion assessment."
            )

        if path.suffix.lower() != ".xlsx":

            raise WorkbookExpansionError(
                "Expansion assessment supports "
                "XLSX workbooks only."
            )

        compressed_bytes = path.stat().st_size

        self.validate_source_size(compressed_bytes)

        maximum_uncompressed = (
            self.security.max_uncompressed_size_mb
            * MIB
        )

        maximum_ratio = (
            self.security.max_zip_compression_ratio
        )

        total_uncompressed = 0

        member_count = 0

        seen_names = set()

        try:

            with zipfile.ZipFile(path, "r") as archive:

                for member in archive.infolist():

                    if member.filename in seen_names:

                        raise WorkbookExpansionError(
                            "Duplicate ZIP member detected."
                        )

                    seen_names.add(member.filename)

                    if member.flag_bits & 0x1:

                        raise WorkbookExpansionError(
                            "Encrypted ZIP members "
                            "are not supported."
                        )

                    member_count += 1

                    total_uncompressed += member.file_size

                    if (
                        total_uncompressed
                        > maximum_uncompressed
                    ):

                        raise WorkbookExpansionError(
                            "Workbook exceeds the configured "
                            "uncompressed size limit."
                        )

                    if member.file_size > 0:

                        if member.compress_size <= 0:

                            raise WorkbookExpansionError(
                                "Invalid ZIP member size."
                            )

                        member_ratio = (
                            member.file_size
                            / member.compress_size
                        )

                        if member_ratio > maximum_ratio:

                            raise WorkbookExpansionError(
                                "ZIP member exceeds the "
                                "permitted compression ratio."
                            )

        except (
            OSError,
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
        ):

            raise WorkbookExpansionError(
                "Unable to inspect workbook ZIP structure."
            ) from None

        if member_count == 0:

            raise WorkbookExpansionError(
                "Workbook ZIP archive is empty."
            )

        overall_ratio = (
            total_uncompressed / compressed_bytes
        )

        if overall_ratio > maximum_ratio:

            raise WorkbookExpansionError(
                "Workbook exceeds the permitted "
                "overall compression ratio."
            )

        return WorkbookExpansion(
            compressed_bytes=compressed_bytes,
            uncompressed_bytes=total_uncompressed,
            member_count=member_count,
            compression_ratio=overall_ratio,
        )

    # --------------------------------------------------------
    # PRE-PROCESSING ASSESSMENT
    # --------------------------------------------------------

    def assess_before_processing(
        self,
        directory: str | Path,
        workbook_path: str | Path,
    ) -> CapacityAssessment:

        expansion = self.inspect_workbook(
            workbook_path
        )

        compressed_estimate = math.ceil(
            expansion.compressed_bytes
            * self.policy.compressed_multiplier
        )

        uncompressed_estimate = math.ceil(
            expansion.uncompressed_bytes
            * self.policy.uncompressed_multiplier
        )

        estimated = max(
            compressed_estimate,
            uncompressed_estimate,
        )

        return self._assess(
            directory=directory,
            estimated_working_bytes=estimated,
            phase="before_processing",
        )
