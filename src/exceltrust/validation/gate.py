"""Fail-closed validation publication gate."""

from dataclasses import dataclass
from enum import Enum

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
)


class GateStatus(str, Enum):

    ACCEPTED = "accepted"
    REVIEW_REQUIRED = "review_required"
    REJECTED = "rejected"


@dataclass(frozen=True)
class GateDecision:

    status: GateStatus
    can_publish: bool
    total_checks: int
    passed_checks: int
    failed_checks: int
    warning_checks: int
    skipped_checks: int
    reasons: tuple[str, ...]


class ValidationGate:

    def evaluate(
        self,
        results: list[ValidationResult],
        required_checks: list[str],
        allow_warnings: bool = False,
    ) -> GateDecision:

        passed = [
            result
            for result in results
            if result.status == ValidationStatus.PASSED
        ]

        failed = [
            result
            for result in results
            if result.status == ValidationStatus.FAILED
        ]

        warnings = [
            result
            for result in results
            if result.status == ValidationStatus.WARNING
        ]

        skipped = [
            result
            for result in results
            if result.status == ValidationStatus.SKIPPED
        ]

        completed_checks = {
            result.check_name
            for result in results
            if result.status != ValidationStatus.SKIPPED
        }

        missing = (
            set(required_checks) - completed_checks
        )

        reasons = []

        if not results:

            reasons.append(
                "No validation evidence supplied."
            )

        if not required_checks:

            reasons.append(
                "Mandatory validation checks not defined."
            )

        if missing:

            reasons.append(
                "Required checks missing or skipped: "
                + ", ".join(sorted(missing))
            )

        if failed:

            reasons.append(
                f"{len(failed)} validation checks failed."
            )

        mandatory_skipped = [
            result
            for result in skipped
            if result.check_name in required_checks
        ]

        if mandatory_skipped:

            reasons.append(
                "Mandatory validation results were skipped."
            )

        if reasons:

            status = GateStatus.REJECTED
            can_publish = False

        elif warnings or skipped:

            status = GateStatus.REVIEW_REQUIRED

            can_publish = (
                allow_warnings and not skipped
            )

            if warnings:

                reasons.append(
                    f"{len(warnings)} checks produced warnings."
                )

            if skipped:

                reasons.append(
                    f"{len(skipped)} checks were skipped."
                )

        else:

            status = GateStatus.ACCEPTED
            can_publish = True

            reasons.append(
                "All supplied validation checks passed."
            )

        return GateDecision(
            status=status,
            can_publish=can_publish,
            total_checks=len(results),
            passed_checks=len(passed),
            failed_checks=len(failed),
            warning_checks=len(warnings),
            skipped_checks=len(skipped),
            reasons=tuple(reasons),
        )
