
"""Persistent single-writer pipeline checkpoints."""

from __future__ import annotations

import json
import os
import tempfile

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock

from exceltrust.exceptions import CheckpointError
from exceltrust.governance.checksum import sha256_json


class CheckpointStore:

    ALLOWED_TRANSITIONS = {
        "pending": {"running"},
        "running": {
            "validated",
            "failed",
            "rejected",
        },
        "validated": {
            "published",
            "failed",
        },
        "published": set(),
        "failed": set(),
        "rejected": set(),
    }

    def __init__(
        self,
        path: str | Path,
        run_id: str,
        configuration_hash: str,
    ):

        self.path = Path(path)
        self.run_id = run_id
        self.configuration_hash = configuration_hash

        self._lock = RLock()
        self._requires_reload = False

        self.path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        if self.path.exists():

            self.state = self.load()

        else:

            self.state = {
                "version": "1.0",
                "run_id": run_id,
                "configuration_hash": configuration_hash,
                "files": {},
            }

            self.save()

    @staticmethod
    def utc_now() -> str:

        return datetime.now(
            timezone.utc
        ).isoformat()

    def _assert_writable(self):

        if self._requires_reload:

            raise CheckpointError(
                "Checkpoint persistence is uncertain. "
                "Reload before further changes."
            )

    def _sync_directory(self):

        if os.name != "posix":

            return

        descriptor = os.open(
            self.path.parent,
            os.O_RDONLY | os.O_DIRECTORY,
        )

        try:

            os.fsync(descriptor)

        finally:

            os.close(descriptor)

    def _persist(self, candidate: dict):

        candidate = deepcopy(candidate)

        candidate["updated_at"] = self.utc_now()

        envelope = {
            "state": candidate,
            "sha256": sha256_json(candidate),
        }

        temporary_path = None
        replacement_attempted = False

        try:

            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                delete=False,
            ) as file:

                temporary_path = Path(file.name)

                json.dump(
                    envelope,
                    file,
                    indent=2,
                    allow_nan=False,
                )

                file.flush()

                os.fsync(file.fileno())

            replacement_attempted = True

            os.replace(
                temporary_path,
                self.path,
            )

            self._sync_directory()

            self.state = candidate

        except Exception:

            if replacement_attempted:

                self._requires_reload = True

            raise CheckpointError(
                "Unable to persist checkpoint."
            ) from None

        finally:

            if temporary_path is not None:

                try:

                    temporary_path.unlink(
                        missing_ok=True
                    )

                except OSError:

                    pass

    def save(self):

        with self._lock:

            self._assert_writable()

            self._persist(self.state)

    def load(self):

        with self._lock:

            try:

                with self.path.open(
                    encoding="utf-8"
                ) as file:

                    envelope = json.load(file)

                state = envelope["state"]

                if (
                    envelope["sha256"]
                    != sha256_json(state)
                ):

                    raise ValueError(
                        "Checksum mismatch."
                    )

                if state["version"] != "1.0":

                    raise ValueError(
                        "Unsupported version."
                    )

                if state["run_id"] != self.run_id:

                    raise ValueError(
                        "Run identifier mismatch."
                    )

                if (
                    state["configuration_hash"]
                    != self.configuration_hash
                ):

                    raise ValueError(
                        "Configuration changed."
                    )

                if not isinstance(
                    state["files"], dict
                ):

                    raise ValueError(
                        "Invalid file records."
                    )

                for record in state["files"].values():

                    if (
                        record["status"]
                        not in self.ALLOWED_TRANSITIONS
                    ):

                        raise ValueError(
                            "Invalid processing state."
                        )

                    if not record["source_checksum"]:

                        raise ValueError(
                            "Missing source checksum."
                        )

                    if record["status"] in {
                        "validated",
                        "published",
                    }:

                        if not record.get(
                            "destination_checksum"
                        ):

                            raise ValueError(
                                "Missing destination checksum."
                            )

                    intent = record.get(
                        "publication_intent"
                    )

                    if intent is not None:

                        if not isinstance(intent, dict):

                            raise ValueError(
                                "Invalid publication intent."
                            )

                        if not intent.get(
                            "destination_reference"
                        ):

                            raise ValueError(
                                "Missing destination reference."
                            )

                        if (
                            intent.get("expected_checksum")
                            != record.get(
                                "destination_checksum"
                            )
                        ):

                            raise ValueError(
                                "Publication checksum mismatch."
                            )

                return state

            except Exception:

                raise CheckpointError(
                    "Checkpoint verification failed."
                ) from None

    def reload(self):

        with self._lock:

            self.state = self.load()

            self._sync_directory()

            self._requires_reload = False

            return deepcopy(self.state)

    def register(
        self,
        file_id: str,
        source_checksum: str,
        source_reference: str | None = None,
    ):

        with self._lock:

            self._assert_writable()

            if file_id in self.state["files"]:

                raise CheckpointError(
                    "File already registered."
                )

            if not source_checksum:

                raise CheckpointError(
                    "Source checksum required."
                )

            candidate = deepcopy(self.state)

            candidate["files"][file_id] = {
                "status": "pending",
                "source_checksum": source_checksum,
                "destination_checksum": None,
                "source_reference": source_reference,
                "publication_intent": None,
                "registered_at": self.utc_now(),
                "updated_at": self.utc_now(),
                "recovery_count": 0,
                "recovery_history": [],
            }

            self._persist(candidate)

    def transition(
        self,
        file_id: str,
        status: str,
        destination_checksum: str | None = None,
    ):

        with self._lock:

            self._assert_writable()

            if file_id not in self.state["files"]:

                raise CheckpointError(
                    "File is not registered."
                )

            candidate = deepcopy(self.state)

            record = candidate["files"][file_id]

            current = record["status"]

            if status not in self.ALLOWED_TRANSITIONS[current]:

                raise CheckpointError(
                    f"Invalid transition: {current} -> {status}"
                )

            if status in {"validated", "published"}:

                if not destination_checksum:

                    raise CheckpointError(
                        "Destination checksum required."
                    )

            if status == "published":

                if (
                    record["destination_checksum"]
                    != destination_checksum
                ):

                    raise CheckpointError(
                        "Published checksum differs "
                        "from validated checksum."
                    )

            if record.get("publication_intent"):

                if status == "failed":

                    raise CheckpointError(
                        "Publication intent exists. "
                        "Reconciliation is required."
                    )

                if (
                    destination_checksum is not None
                    and destination_checksum
                    != record["destination_checksum"]
                ):

                    raise CheckpointError(
                        "Cannot change prepared checksum."
                    )

            record["status"] = status

            record["updated_at"] = self.utc_now()

            if destination_checksum is not None:

                record["destination_checksum"] = (
                    destination_checksum
                )

            if status == "published":

                record["published_at"] = self.utc_now()

            self._persist(candidate)

    def prepare_publication(
        self,
        file_id: str,
        destination_reference: str,
        expected_checksum: str,
    ):

        with self._lock:

            self._assert_writable()

            if file_id not in self.state["files"]:

                raise CheckpointError(
                    "File is not registered."
                )

            candidate = deepcopy(self.state)

            record = candidate["files"][file_id]

            if record["status"] != "validated":

                raise CheckpointError(
                    "Only validated files may be prepared."
                )

            if not destination_reference:

                raise CheckpointError(
                    "Destination reference required."
                )

            if (
                record["destination_checksum"]
                != expected_checksum
            ):

                raise CheckpointError(
                    "Publication checksum mismatch."
                )

            existing = record.get(
                "publication_intent"
            )

            if existing is not None:

                if (
                    existing["destination_reference"]
                    == destination_reference
                    and existing["expected_checksum"]
                    == expected_checksum
                ):

                    return

                raise CheckpointError(
                    "Conflicting publication intent."
                )

            record["publication_intent"] = {
                "destination_reference": (
                    destination_reference
                ),
                "expected_checksum": expected_checksum,
                "prepared_at": self.utc_now(),
            }

            record["updated_at"] = self.utc_now()

            self._persist(candidate)

    def record_recovery(
        self,
        file_id: str,
        action: str,
        reason: str,
    ):

        with self._lock:

            self._assert_writable()

            if file_id not in self.state["files"]:

                raise CheckpointError(
                    "File is not registered."
                )

            candidate = deepcopy(self.state)

            record = candidate["files"][file_id]

            history = record.setdefault(
                "recovery_history",
                [],
            )

            history.append({
                "timestamp": self.utc_now(),
                "action": action,
                "reason": reason,
            })

            record["recovery_count"] = (
                record.get("recovery_count", 0) + 1
            )

            record["updated_at"] = self.utc_now()

            self._persist(candidate)

    def get(self, file_id: str) -> dict:

        with self._lock:

            self._assert_writable()

            return deepcopy(
                self.state["files"][file_id]
            )

    def records(self) -> dict:

        with self._lock:

            self._assert_writable()

            return deepcopy(self.state["files"])

    def summary(self) -> dict:

        with self._lock:

            self._assert_writable()

            counts = {
                status: 0
                for status in self.ALLOWED_TRANSITIONS
            }

            for record in self.state["files"].values():

                counts[record["status"]] += 1

            return counts
