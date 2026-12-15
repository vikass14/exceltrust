"""Conservative interrupted-run recovery assessment."""

from dataclasses import dataclass
from pathlib import Path

from exceltrust.governance.checksum import sha256_file


@dataclass(frozen=True)
class RecoveryDecision:

    action: str
    reason: str


class RecoveryManager:

    def assess(
        self,
        record: dict,
        source: str | Path,
        destination: str | Path | None = None,
    ) -> RecoveryDecision:

        source = Path(source)

        if not source.is_file():

            return RecoveryDecision(
                "manual_review",
                "Original source is unavailable.",
            )

        if (
            sha256_file(source)
            != record["source_checksum"]
        ):

            return RecoveryDecision(
                "manual_review",
                "Original source has changed.",
            )

        status = record["status"]

        if status == "published":

            if destination is None:

                return RecoveryDecision(
                    "manual_review",
                    "Published destination is unavailable.",
                )

            destination = Path(destination)

            if not destination.is_file():

                return RecoveryDecision(
                    "manual_review",
                    "Published destination is missing.",
                )

            if (
                sha256_file(destination)
                != record["destination_checksum"]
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

            return RecoveryDecision(
                "manual_review",
                "Verify validation evidence and publication state.",
            )

        return RecoveryDecision(
            "manual_review",
            "Terminal or unrecognised processing state.",
        )
