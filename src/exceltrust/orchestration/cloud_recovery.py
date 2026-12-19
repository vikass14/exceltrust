"""Conservative, read-only assessment of durable cloud mutation records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.connectors.remote_verification import RemoteFileExpectation, RemoteVerificationEvidence
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal, JournalSource


@dataclass(frozen=True)
class CloudRecoveryDecision:
    operation_id: str
    kind: str
    status: str
    action: str
    reason: str


class CloudRecoveryInspector:
    """Inspect a journal, optionally using trusted read-only remote probes.

    No retry, adoption, mutation, deletion or state transition is performed.
    The probes are supplied by the later execution/recovery layer.
    """

    def __init__(self, journal: CloudPublicationJournal):
        self.journal = journal

    def assess(
        self,
        *,
        verify_folder: Callable[[RemoteFolderIdentity], RemoteFolderIdentity] | None = None,
        verify_file: Callable[[RemoteFileExpectation], RemoteVerificationEvidence] | None = None,
        verify_source: Callable[[JournalSource], bool] | None = None,
    ) -> tuple[CloudRecoveryDecision, ...]:
        decisions = []
        records = self.journal.records()
        for record in records:
            intent = record.intent
            action = "manual_review"
            if record.status == "prepared":
                reason = "No mutation claim was committed; revalidate inputs before any new action."
                action = "not_attempted"
            elif record.status in {"attempting", "uncertain"}:
                reason = "A remote mutation may have occurred; manual reconciliation is required."
            else:
                receipt = record.receipt
                reason = "Recorded success requires independent remote re-verification."
                try:
                    if intent.kind == "folder" and verify_folder is not None:
                        expected = RemoteFolderIdentity(
                            receipt.drive_id, receipt.item_id, receipt.parent_id, receipt.name,
                        )
                        if verify_folder(expected) == expected:
                            action = "skip"
                            reason = "Recorded folder identity re-verified; no mutation required."
                    elif intent.kind in {"file", "derived_file"} and verify_file is not None and verify_source is not None:
                        expected = RemoteFileExpectation(
                            RemoteFolderIdentity(
                                intent.drive_id, intent.parent_id, intent.folder_parent_id, intent.folder_name,
                            ),
                            receipt.item_id, receipt.name, receipt.etag,
                            receipt.size_bytes, receipt.sha256,
                        )
                        if all(verify_source(source) is True for source in intent.contributing_sources):
                            evidence = verify_file(expected)
                            if (
                                isinstance(evidence, RemoteVerificationEvidence)
                                and evidence.expected == expected
                                and evidence.sha256 == expected.sha256
                                and evidence.size_bytes == expected.size_bytes
                                and evidence.cleanup_verified is True
                                and all(verify_source(source) is True for source in intent.contributing_sources)
                            ):
                                action = "skip"
                                reason = (
                                    "Recorded worksheet artifact and its contributing originals re-verified; no mutation required."
                                    if intent.worksheet_id is not None else
                                    "Recorded derived file and all original sources re-verified; no mutation required."
                                    if intent.kind == "derived_file" else
                                    "Recorded file and original source re-verified; no mutation required."
                                )
                except Exception:
                    reason = "Recorded remote evidence could not be re-verified."
            decisions.append(CloudRecoveryDecision(intent.operation_id, intent.kind, record.status, action, reason))
        return tuple(decisions)
