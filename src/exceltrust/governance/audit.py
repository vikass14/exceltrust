"""Structured, hash-chained JSONL audit logging."""

from __future__ import annotations

import os
from pathlib import Path
from threading import RLock
from typing import Any

from exceltrust.exceptions import AuditError
from exceltrust.governance.checksum import sha256_json
from exceltrust.models import AuditEvent, Severity


GENESIS_HASH = "0" * 64


def calculate_event_hash(event: AuditEvent) -> str:
    """Calculate an event hash excluding its own hash."""

    payload = event.model_dump(
        mode="json",
        exclude={"event_hash"},
    )

    return sha256_json(payload)


class AuditTrail:
    """Append-only audit writer for a single pipeline run.

    Supports one writer instance per audit file.
    """

    def __init__(
        self,
        path: str | Path,
        run_id: str,
        hash_chain: bool = True,
    ):

        self.path = Path(path)
        self.run_id = run_id
        self.hash_chain = hash_chain

        self._lock = RLock()
        self._previous_hash = GENESIS_HASH

        self.path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        if self.path.exists():

            events = self.read_events()

            if any(
                event.run_id != self.run_id
                for event in events
            ):
                raise AuditError(
                    "Audit file belongs to a different run."
                )

            if not self.verify_chain():
                raise AuditError(
                    "Existing audit trail failed verification."
                )

            if events and self.hash_chain:
                self._previous_hash = events[-1].event_hash

        else:

            with self.path.open("x", encoding="utf-8"):
                pass

    def record(
        self,
        event_type: str,
        component: str,
        message: str,
        severity: Severity = Severity.INFO,
        file_id: str | None = None,
        sheet_name: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        """Create and persist a structured audit event."""

        with self._lock:

            event = AuditEvent(
                run_id=self.run_id,
                event_type=event_type,
                component=component,
                message=message,
                severity=severity,
                file_id=file_id,
                sheet_name=sheet_name,
                details=details or {},
                previous_hash=(
                    self._previous_hash
                    if self.hash_chain
                    else None
                ),
            )

            if self.hash_chain:
                event.event_hash = calculate_event_hash(event)

            try:

                line = event.model_dump_json()

                with self.path.open(
                    "a",
                    encoding="utf-8",
                ) as file:

                    file.write(line + "\n")
                    file.flush()
                    os.fsync(file.fileno())

            except (OSError, ValueError, TypeError) as exc:

                raise AuditError(
                    "Unable to persist audit event."
                ) from exc

            if self.hash_chain:
                self._previous_hash = event.event_hash

            return event

    def read_events(self) -> list[AuditEvent]:
        """Read all persisted audit events."""

        events: list[AuditEvent] = []

        try:

            with self.path.open(
                "r",
                encoding="utf-8",
            ) as file:

                for line in file:

                    if not line.strip():
                        raise AuditError(
                            "Unexpected blank audit record."
                        )

                    events.append(
                        AuditEvent.model_validate_json(line)
                    )

        except (OSError, ValueError) as exc:

            raise AuditError(
                "Unable to read audit records."
            ) from exc

        return events

    def verify_chain(
        self,
        expected_head: str | None = None,
        expected_count: int | None = None,
    ) -> bool:
        """Verify event hashes, ordering and optional anchors."""

        with self._lock:

            try:
                events = self.read_events()
            except AuditError:
                return False

            if (
                expected_count is not None
                and len(events) != expected_count
            ):
                return False

            previous_hash = GENESIS_HASH

            for event in events:

                if event.run_id != self.run_id:
                    return False

                if not self.hash_chain:

                    if (
                        event.event_hash is not None
                        or event.previous_hash is not None
                    ):
                        return False

                    continue

                if event.previous_hash != previous_hash:
                    return False

                try:
                    calculated = calculate_event_hash(event)
                except (ValueError, TypeError):
                    return False

                if event.event_hash != calculated:
                    return False

                previous_hash = calculated

            if expected_head is not None:

                if not self.hash_chain:
                    return False

                if previous_hash != expected_head:
                    return False

            return True

    def summary(self) -> dict[str, Any]:
        """Summarise the current audit trail."""

        with self._lock:

            events = self.read_events()

            return {
                "run_id": self.run_id,
                "total_events": len(events),
                "errors": sum(
                    event.severity == Severity.ERROR
                    for event in events
                ),
                "warnings": sum(
                    event.severity == Severity.WARNING
                    for event in events
                ),
                "critical_events": sum(
                    event.severity == Severity.CRITICAL
                    for event in events
                ),
                "hash_chain_enabled": self.hash_chain,
                "hash_chain_valid": (
                    self.verify_chain()
                    if self.hash_chain
                    else None
                ),
                "head_hash": (
                    self._previous_hash
                    if self.hash_chain
                    else None
                ),
            }
