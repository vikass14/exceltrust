"""Structured transformation notes."""

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from uuid import uuid4

import pandas as pd

from exceltrust.governance.security import redact_text


@dataclass(frozen=True)
class ProcessingNote:

    note_id: str
    timestamp: str
    source_file: str
    source_sheet: str | None
    category: str
    severity: str
    message: str
    action_taken: str
    affected_rows: int


class NotesTracker:

    def __init__(self):

        self._notes: list[ProcessingNote] = []

    def add(
        self,
        source_file: str,
        category: str,
        message: str,
        action_taken: str,
        severity: str = "info",
        source_sheet: str | None = None,
        affected_rows: int = 0,
    ) -> ProcessingNote:

        if severity not in {
            "info",
            "warning",
            "error",
            "critical",
        }:

            raise ValueError(
                "Invalid note severity."
            )

        if affected_rows < 0:

            raise ValueError(
                "Affected rows cannot be negative."
            )

        note = ProcessingNote(
            note_id=str(uuid4()),
            timestamp=datetime.now(
                timezone.utc
            ).isoformat(),
            source_file=redact_text(source_file),
            source_sheet=(
                redact_text(source_sheet)
                if source_sheet is not None
                else None
            ),
            category=redact_text(category),
            severity=severity,
            message=redact_text(message),
            action_taken=redact_text(action_taken),
            affected_rows=affected_rows,
        )

        self._notes.append(note)

        return note

    def to_dataframe(self) -> pd.DataFrame:

        return pd.DataFrame(
            [asdict(note) for note in self._notes],
            columns=list(
                ProcessingNote.__dataclass_fields__
            ),
        )

    def summary(self) -> dict:

        return {
            "total_notes": len(self._notes),
            "info": sum(
                note.severity == "info"
                for note in self._notes
            ),
            "warnings": sum(
                note.severity == "warning"
                for note in self._notes
            ),
            "errors": sum(
                note.severity == "error"
                for note in self._notes
            ),
            "critical": sum(
                note.severity == "critical"
                for note in self._notes
            ),
        }
