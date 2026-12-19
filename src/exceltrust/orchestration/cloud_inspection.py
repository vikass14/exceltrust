"""Offline inspection of local cloud publication evidence.

No Microsoft connector, authentication, network calls, write authorization,
reconciliation, mutation retry, deletion or sealing is performed here.
"""

from __future__ import annotations

from pathlib import Path

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
from exceltrust.orchestration.cloud_recovery import CloudRecoveryInspector
from exceltrust.orchestration.cloud_run_store import CloudRunStore, _directory, _hex


class CloudRunInspector:
    """List or inspect existing journals under the configured private store."""

    def __init__(self, workspace_root: str | Path, configuration_hash: str):
        if not _hex(configuration_hash, 64):
            raise CheckpointError("Invalid inspection configuration hash.")
        self.store = CloudRunStore(Path(workspace_root))
        self.configuration_hash = configuration_hash

    def _row(self, run_id: str | None, config_hash: str | None) -> dict:
        return {
            "run_id": run_id,
            "configuration_hash": config_hash,
            "configuration_matches": config_hash == self.configuration_hash,
            "status": "invalid",
            "review_required": True,
            "operation_count": None,
            "verified_operations": None,
            "unresolved_operations": None,
            "operations": [],
            "error_type": None,
        }

    def _invalid(self, run_id, config_hash, exc: Exception) -> dict:
        row = self._row(run_id, config_hash)
        row["error_type"] = type(exc).__name__
        return row

    def _inspect_run(self, path: Path, config_hash: str, *, details: bool) -> dict:
        run_id = path.name
        row = self._row(run_id, config_hash)
        try:
            _directory(path)
            journal = CloudPublicationJournal(path / "journal.sqlite", run_id, config_hash)
            records = journal.records()
            multi = journal.multi_batch_summary()
            if multi is not None:
                row["multi_batch"] = multi
            row["operation_count"] = len(records)
            row["verified_operations"] = sum(record.status == "verified" for record in records)
            row["unresolved_operations"] = (
                len(records) - row["verified_operations"]
                + (multi["missing_operations"] if multi is not None else 0)
            )
            try:
                (path / "complete.json").lstat()
            except FileNotFoundError:
                row["status"] = "unsealed"
            else:
                self.store._verify_seal(journal)
                row["status"] = "sealed"
                row["review_required"] = False
            if details:
                # Without remote probes, never describe a record as currently
                # verified or claim that it is safe to adopt or retry it.
                by_operation = {record.intent.operation_id: record.intent for record in records}
                for decision in CloudRecoveryInspector(journal).assess():
                    action, reason = decision.action, decision.reason
                    if row["status"] == "sealed" and decision.status == "verified":
                        action = "recorded_verified"
                        reason = "Verified at publication; current remote state has not been checked."
                    row["operations"].append({
                        "operation_id": decision.operation_id,
                        "kind": decision.kind,
                        "status": decision.status,
                        "action": action,
                        "reason": reason,
                        **({"worksheet_id": by_operation[decision.operation_id].worksheet_id,
                            "artifact_role": by_operation[decision.operation_id].artifact_role}
                           if by_operation[decision.operation_id].worksheet_id is not None else {}),
                    })
            return row
        except Exception as exc:
            # An invalid journal or marker is a blocker, even if some
            # records could be decoded. Do not disclose raw exception text.
            row["status"] = "invalid"
            row["review_required"] = True
            row["operations"] = []
            row["error_type"] = type(exc).__name__
            return row

    def inspect(self, run_id: str | None = None) -> dict:
        if run_id is not None and not _hex(run_id, 32):
            raise CheckpointError("Invalid cloud run identifier.")

        rows = []
        with self.store.inspection() as exists:
            if exists:
                for group in sorted(self.store.root.iterdir()):
                    if group.name == ".lock":
                        continue
                    if not _hex(group.name, 64):
                        rows.append(self._invalid(None, None, CheckpointError("Unexpected entry.")))
                        continue
                    try:
                        _directory(group)
                        paths = sorted(group.iterdir())
                    except Exception as exc:
                        rows.append(self._invalid(None, group.name, exc))
                        continue
                    for path in paths:
                        if not _hex(path.name, 32):
                            rows.append(self._invalid(None, group.name, CheckpointError("Invalid run entry.")))
                            continue
                        rows.append(self._inspect_run(path, group.name, details=run_id == path.name))

        blockers = sum(row["review_required"] for row in rows)
        selected = rows if run_id is None else [row for row in rows if row["run_id"] == run_id]
        if run_id is not None and len(selected) != 1:
            raise CheckpointError("Cloud run is missing or ambiguous in this store.")
        return {
            "inspection_mode": "local_evidence_only",
            "remote_checked": False,
            "configuration_hash": self.configuration_hash,
            "store_exists": exists,
            "total_runs": sum(row["run_id"] is not None for row in rows),
            "blocking_entries": blockers,
            "review_required": blockers > 0,
            "selected_run_id": run_id,
            "runs": selected,
        }
