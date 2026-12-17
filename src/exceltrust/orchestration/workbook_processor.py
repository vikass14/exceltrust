
"""Storage-independent, validation-gated workbook processing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from exceltrust.config import PipelineConfig

from exceltrust.exceptions import (
    PipelineError,
    SourceChangedError,
    FileIntegrityError,
)

from exceltrust.models import ValidationResult

from exceltrust.governance.checksum import sha256_file

from exceltrust.validation.integrity import (
    assert_file_integrity,
)

from exceltrust.validation.formulas import FormulaValidator

from exceltrust.validation.data_loss import DataLossValidator

from exceltrust.validation.gate import ValidationGate

from exceltrust.transformations.values_only import (
    ValuesOnlyTransformer,
)


REQUIRED_VALIDATION_CHECKS = (
    "formula_removal",
    "worksheets_removed",
    "worksheets_added",
    "remaining_formulas",
    "cells_removed",
    "cells_added",
    "cell_values_changed",
)


# ============================================================
# PROCESSING RESULT
# ============================================================

@dataclass(frozen=True)
class WorkbookProcessingOutcome:
    """Result of processing a staged workbook."""

    source: Path

    destination: Path

    source_checksum: str

    destination_checksum: str

    source_size_bytes: int

    destination_size_bytes: int

    validation_results: tuple[ValidationResult, ...]

    can_publish: bool

    rejection_reasons: tuple[str, ...]

    def to_dict(self) -> dict:

        return {
            "source_file": self.source.name,
            "destination_file": self.destination.name,
            "source_checksum": self.source_checksum,
            "destination_checksum": (
                self.destination_checksum
            ),
            "source_size_bytes": self.source_size_bytes,
            "destination_size_bytes": (
                self.destination_size_bytes
            ),
            "can_publish": self.can_publish,
            "rejection_reasons": list(
                self.rejection_reasons
            ),
            "validation_results": [
                result.model_dump(mode="json")
                for result in self.validation_results
            ],
        }


# ============================================================
# WORKBOOK PROCESSOR
# ============================================================

class WorkbookProcessor:
    """Transform and validate local workbook snapshots."""

    def __init__(
        self,
        config: PipelineConfig,
    ):

        self.config = config

        self.transformer = ValuesOnlyTransformer()

        self.formula_validator = FormulaValidator()

        self.data_loss_validator = DataLossValidator(
            absolute_tolerance=(
                config.validation
                .numeric_absolute_tolerance
            ),
            relative_tolerance=(
                config.validation
                .numeric_relative_tolerance
            ),
        )

        self.gate = ValidationGate()

    def _check_configuration(self) -> None:

        processing = self.config.processing

        if processing.engine.value not in {
            "auto",
            "openpyxl",
        }:

            raise PipelineError(
                "Unsupported workbook processing engine."
            )

        if not processing.values_only:

            raise PipelineError(
                "Values-only processing is required."
            )

        if processing.recalculate_formulas:

            raise PipelineError(
                "Formula recalculation is unsupported."
            )

        if not processing.allow_cached_formula_values:

            raise PipelineError(
                "Explicit formula-cache permission is required."
            )

        if processing.preserve_macros:

            raise PipelineError(
                "Macro preservation is unsupported."
            )

        if processing.allow_external_links:

            raise PipelineError(
                "External-link processing is prohibited."
            )

        if not processing.fail_on_protected_sheets:

            raise PipelineError(
                "Protected workbooks must fail safely."
            )

    @staticmethod
    def _check_paths(
        source: Path,
        destination: Path,
    ) -> None:

        if source.is_symlink():

            raise PipelineError(
                "Symbolic-link sources are prohibited."
            )

        if not source.is_file():

            raise PipelineError(
                "Source workbook is unavailable."
            )

        if source.suffix.lower() != ".xlsx":

            raise PipelineError(
                "Only .xlsx source workbooks are supported."
            )

        if destination.suffix.lower() != ".xlsx":

            raise PipelineError(
                "Only .xlsx output workbooks are supported."
            )

        if source.resolve() == destination.resolve():

            raise PipelineError(
                "Source and output must be different files."
            )

        if (
            destination.exists()
            or destination.is_symlink()
        ):

            raise PipelineError(
                "Output already exists."
            )

        if not destination.parent.is_dir():

            raise PipelineError(
                "Output parent directory is unavailable."
            )

        if destination.parent.is_symlink():

            raise PipelineError(
                "Symbolic-link output directories are prohibited."
            )

    @staticmethod
    def _validate_expected_checksum(
        checksum: str | None,
    ) -> None:

        if checksum is None:
            return

        if (
            not isinstance(checksum, str)
            or len(checksum) != 64
            or any(
                character not in "0123456789abcdef"
                for character in checksum
            )
        ):

            raise FileIntegrityError(
                "Invalid expected SHA-256 checksum."
            )

    def process(
        self,
        source: str | Path,
        destination: str | Path,
        *,
        expected_source_checksum: str | None = None,
    ) -> WorkbookProcessingOutcome:
        """Process a workbook without publishing it."""

        source = Path(source)

        destination = Path(destination)

        self._check_configuration()

        self._check_paths(
            source,
            destination,
        )

        self._validate_expected_checksum(
            expected_source_checksum
        )

        # ------------------------------------------------
        # 1. Validate source integrity
        # ------------------------------------------------

        source_checksum = sha256_file(source)

        if (
            expected_source_checksum is not None
            and source_checksum
            != expected_source_checksum
        ):

            raise SourceChangedError(
                "Source checksum does not match expectation."
            )

        source_size = source.stat().st_size

        assert_file_integrity(
            source,
            self.config.security,
        )

        if sha256_file(source) != source_checksum:

            raise SourceChangedError(
                "Source changed during integrity validation."
            )

        output_created = False

        try:

            # --------------------------------------------
            # 2. Perform values-only transformation
            # --------------------------------------------

            self.transformer.transform(
                source=source,
                destination=destination,
                preferred_engine=(
                    self.config.processing.engine.value
                ),
                recalculate_formulas=False,
                allow_cached_values=(
                    self.config.processing
                    .allow_cached_formula_values
                ),
            )

            output_created = True

            # --------------------------------------------
            # 3. Fingerprint candidate output
            # --------------------------------------------

            destination_checksum = sha256_file(
                destination
            )

            destination_size = (
                destination.stat().st_size
            )

            # --------------------------------------------
            # 4. Validate output integrity
            # --------------------------------------------

            integrity_results = assert_file_integrity(
                destination,
                self.config.security,
            )

            # --------------------------------------------
            # 5. Validate formula removal
            # --------------------------------------------

            formula_results = (
                self.formula_validator.validate(
                    destination,
                    require_values_only=True,
                    fail_on_excel_errors=True,
                )
            )

            # --------------------------------------------
            # 6. Detect data loss and changed values
            # --------------------------------------------

            data_loss_results = (
                self.data_loss_validator.compare_workbooks(
                    source,
                    destination,
                )
            )

            validation_results = [
                *integrity_results,
                *formula_results,
                *data_loss_results,
            ]

            # --------------------------------------------
            # 7. Evaluate validation gate
            # --------------------------------------------

            decision = self.gate.evaluate(
                validation_results,
                required_checks=(
                    REQUIRED_VALIDATION_CHECKS
                ),
                allow_warnings=False,
            )

            # --------------------------------------------
            # 8. Recheck source and output integrity
            # --------------------------------------------

            if sha256_file(source) != source_checksum:

                raise SourceChangedError(
                    "Source changed during processing."
                )

            if (
                sha256_file(destination)
                != destination_checksum
            ):

                raise FileIntegrityError(
                    "Candidate output changed during validation."
                )

            # --------------------------------------------
            # 9. Return publication eligibility
            # --------------------------------------------

            outcome = WorkbookProcessingOutcome(
                source=source,
                destination=destination,
                source_checksum=source_checksum,
                destination_checksum=destination_checksum,
                source_size_bytes=source_size,
                destination_size_bytes=destination_size,
                validation_results=tuple(
                    validation_results
                ),
                can_publish=decision.can_publish,
                rejection_reasons=tuple(
                    decision.reasons
                ),
            )

            if not outcome.can_publish:

                destination.unlink()

                output_created = False

            return outcome

        except BaseException:

            # Only remove output owned by this operation.
            # The caller must provide an isolated workspace.

            if output_created:

                destination.unlink(
                    missing_ok=True
                )

            raise

    @staticmethod
    def verify_candidate(
        outcome: WorkbookProcessingOutcome,
    ) -> None:
        """Recheck an accepted candidate before publication."""

        if not outcome.can_publish:

            raise PipelineError(
                "Rejected workbook cannot be published."
            )

        if (
            outcome.destination.is_symlink()
            or not outcome.destination.is_file()
        ):

            raise FileIntegrityError(
                "Validated candidate is unavailable."
            )

        if (
            sha256_file(outcome.destination)
            != outcome.destination_checksum
        ):

            raise FileIntegrityError(
                "Validated candidate checksum has changed."
            )

        if (
            outcome.source.is_symlink()
            or not outcome.source.is_file()
        ):

            raise SourceChangedError(
                "Source snapshot is unavailable."
            )

        if (
            sha256_file(outcome.source)
            != outcome.source_checksum
        ):

            raise SourceChangedError(
                "Source snapshot has changed."
            )
