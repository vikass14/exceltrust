"""Rule-based workbook complexity assessment."""

from __future__ import annotations

from dataclasses import dataclass

from exceltrust.profiling.workbook_profiler import (
    WorkbookProfile,
)


@dataclass(frozen=True)
class ComplexityAssessment:

    score: int
    level: str
    factors: dict[str, int]
    warnings: tuple[str, ...]


def assess_complexity(
    profile: WorkbookProfile,
) -> ComplexityAssessment:

    factors = {
        "worksheets": min(
            profile.sheet_count * 2,
            10,
        ),
        "formulas": min(
            profile.total_formulas,
            20,
        ),
        "data_volume": (
            10
            if profile.total_populated_cells > 100_000
            else 5
            if profile.total_populated_cells > 10_000
            else 0
        ),
        "macros": (
            20 if profile.has_macros else 0
        ),
        "external_links": (
            15 if profile.has_external_links else 0
        ),
        "pivot_tables": (
            10 if profile.has_pivot_tables else 0
        ),
        "advanced_objects": (
            10 if profile.has_advanced_objects else 0
        ),
        "protection": (
            10
            if (
                profile.protected_sheets
                or profile.workbook_protected
            )
            else 0
        ),
        "merged_cells": min(
            sum(
                sheet.merged_ranges
                for sheet in profile.sheets
            ),
            5,
        ),
        "charts_and_images": min(
            sum(
                sheet.charts + sheet.images
                for sheet in profile.sheets
            ) * 2,
            10,
        ),
    }

    score = min(
        sum(factors.values()),
        100,
    )

    if score <= 15:
        level = "low"

    elif score <= 35:
        level = "moderate"

    elif score <= 65:
        level = "high"

    else:
        level = "very_high"

    warnings = []

    if profile.missing_formula_caches:

        warnings.append(
            "Some formulas have no usable cached value."
        )

    if profile.has_macros:

        warnings.append(
            "Workbook contains VBA macros."
        )

    if profile.has_external_links:

        warnings.append(
            "Workbook contains external dependencies."
        )

    if (
        profile.protected_sheets
        or profile.workbook_protected
    ):

        warnings.append(
            "Workbook or worksheets are protected."
        )

    if profile.has_advanced_objects:

        warnings.append(
            "Advanced objects may not survive conversion."
        )

    return ComplexityAssessment(
        score=score,
        level=level,
        factors=factors,
        warnings=tuple(warnings),
    )
