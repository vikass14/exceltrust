"""Persistent single-writer pipeline checkpoints."""

import json
import os
import tempfile

from datetime import datetime, timezone
from pathlib import Path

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

    def save(self):

        self.state["updated_at"] = datetime.now(
            timezone.utc
        ).isoformat()

        envelope = {
            "state": self.state,
            "sha256": sha256_json(self.state),
        }

        temporary_path = None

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

            os.replace(
                temporary_path,
                self.path,
            )

        except Exception:

            raise CheckpointError(
                "Unable to persist checkpoint."
            ) from None

        finally:

            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    def load(self):

        try:

            with self.path.open(
                encoding="utf-8"
            ) as file:

                envelope = json.load(file)

            state = envelope["state"]

            if envelope["sha256"] != sha256_json(state):
                raise ValueError("Checksum mismatch.")

            if state["version"] != "1.0":
                raise ValueError("Unsupported version.")

            if state["run_id"] != self.run_id:
                raise ValueError("Run identifier mismatch.")

            if (
                state["configuration_hash"]
                != self.configuration_hash
            ):
                raise ValueError("Configuration changed.")

            for record in state["files"].values():

                if record["status"] not in self.ALLOWED_TRANSITIONS:
                    raise ValueError("Invalid processing state.")

            return state

        except Exception:

            raise CheckpointError(
                "Checkpoint verification failed."
            ) from None

    def register(
        self,
        file_id: str,
        source_checksum: str,
    ):

        if file_id in self.state["files"]:

            raise CheckpointError(
                "File already registered."
            )

        self.state["files"][file_id] = {
            "status": "pending",
            "source_checksum": source_checksum,
            "destination_checksum": None,
        }

        self.save()

    def transition(
        self,
        file_id: str,
        status: str,
        destination_checksum: str | None = None,
    ):

        if file_id not in self.state["files"]:

            raise CheckpointError(
                "File is not registered."
            )

        record = self.state["files"][file_id]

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
                    "Published checksum differs from validated checksum."
                )

        record["status"] = status

        if destination_checksum is not None:

            record["destination_checksum"] = (
                destination_checksum
            )

        self.save()

    def get(self, file_id: str) -> dict:

        return dict(self.state["files"][file_id])

    def summary(self) -> dict:

        counts = {
            status: 0
            for status in self.ALLOWED_TRANSITIONS
        }

        for record in self.state["files"].values():

            counts[record["status"]] += 1

        return counts
