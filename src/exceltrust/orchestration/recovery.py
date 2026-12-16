
"""Checksum-based interrupted-run recovery assessment."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from exceltrust.governance.checksum import sha256_file


@dataclass(frozen=True)
class RecoveryDecision:

    action: str
    reason: str


class RecoveryManager:

    @staticmethod
    def _verify_file(
        path: Path,
        expected_checksum: str | None,
    ) -> bool:

        if not expected_checksum:
            return False

        if path.is_symlink():
            return False

        if not path.is_file():
            return False

        try:

            return (
                sha256_file(path)
                == expected_checksum
            )

        except Exception:

            return False

    def assess(
        self,
        record: dict,
        source: str | Path,
        destination: str | Path | None = None,
    ) -> RecoveryDecision:

        source = Path(source)

        if source.is_symlink():

            return RecoveryDecision(
                "manual_review",
                "Symbolic-link source is not supported.",
            )

        if not source.is_file():

            return RecoveryDecision(
                "manual_review",
                "Original source is unavailable.",
            )

        if not self._verify_file(
            source,
            record.get("source_checksum"),
        ):

            return RecoveryDecision(
                "manual_review",
                "Original source has changed "
                "or could not be verified.",
            )

        status = record.get("status")

        expected_checksum = record.get(
            "destination_checksum"
        )

        intent = record.get(
            "publication_intent"
        )

        destination_path = (
            Path(destination)
            if destination is not None
            else None
        )

        if destination_path is not None:

            if destination_path.is_symlink():

                return RecoveryDecision(
                    "manual_review",
                    "Symbolic-link destination "
                    "is not supported.",
                )

        if intent is not None:

            if not isinstance(intent, dict):

                return RecoveryDecision(
                    "manual_review",
                    "Invalid publication intent.",
                )

            if (
                intent.get("expected_checksum")
                != expected_checksum
            ):

                return RecoveryDecision(
                    "manual_review",
                    "Publication intent checksum mismatch.",
                )

            reference = intent.get(
                "destination_reference"
            )

            if not isinstance(reference, str) or not reference:

                return RecoveryDecision(
                    "manual_review",
                    "Publication destination reference missing.",
                )

            if destination_path is None:

                return RecoveryDecision(
                    "manual_review",
                    "Publication destination must be supplied.",
                )

            try:

                if (
                    destination_path.resolve()
                    != Path(reference).resolve()
                ):

                    return RecoveryDecision(
                        "manual_review",
                        "Destination differs from "
                        "recorded publication intent.",
                    )

            except (OSError, RuntimeError):

                return RecoveryDecision(
                    "manual_review",
                    "Destination reference could not be verified.",
                )

        if status == "published":

            if destination_path is None:

                return RecoveryDecision(
                    "manual_review",
                    "Published destination is unavailable.",
                )

            if not destination_path.is_file():

                return RecoveryDecision(
                    "manual_review",
                    "Published destination is missing.",
                )

            if not self._verify_file(
                destination_path,
                expected_checksum,
            ):

                return RecoveryDecision(
                    "manual_review",
                    "Published destination checksum mismatch.",
                )

            return RecoveryDecision(
                "skip",
                "Published output verified.",
            )

        if status == "pending":

            if intent is not None:

                return RecoveryDecision(
                    "manual_review",
                    "Unexpected publication intent.",
                )

            if (
                destination_path is not None
                and destination_path.exists()
            ):

                return RecoveryDecision(
                    "manual_review",
                    "Unexpected destination already exists.",
                )

            return RecoveryDecision(
                "process",
                "Processing has not started.",
            )

        if status == "running":

            return RecoveryDecision(
                "manual_review",
                "Interrupted processing requires reconciliation.",
            )

        if status == "validated":

            if intent is None:

                return RecoveryDecision(
                    "manual_review",
                    "Verify validation evidence "
                    "and publication state.",
                )

            if not expected_checksum:

                return RecoveryDecision(
                    "manual_review",
                    "Validated checksum is unavailable.",
                )

            if not destination_path.exists():

                return RecoveryDecision(
                    "manual_review",
                    "Prepared destination is missing. "
                    "Validated output must be recovered "
                    "or safely regenerated.",
                )

            if not self._verify_file(
                destination_path,
                expected_checksum,
            ):

                return RecoveryDecision(
                    "manual_review",
                    "Existing destination differs "
                    "from validated output.",
                )

            return RecoveryDecision(
                "reconcile",
                "Destination matches recorded "
                "publication intent and validated checksum.",
            )

        return RecoveryDecision(
            "manual_review",
            "Terminal or unrecognised processing state.",
        )
