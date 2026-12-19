"""Shared evidence contract for validated workbook processing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from exceltrust.models import ValidationResult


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
