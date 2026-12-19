"""Journal-first creation of a run root and verified child folders."""

from __future__ import annotations

from typing import Protocol
from uuid import uuid4

from exceltrust.connectors.remote_folders import (
    RemoteFolderIdentity,
    plan_output_folder_name,
    validate_folder_name,
)
from exceltrust.exceptions import CheckpointError, RemoteFolderCreationUncertainError
from exceltrust.orchestration.cloud_journal import (
    CloudMutationIntent,
    CloudMutationReceipt,
    CloudPublicationJournal,
)


class FolderPublicationConnector(Protocol):
    output_drive_id: str
    output_parent_id: str

    def create_named_output_folder(self, name: str) -> str: ...
    def create_output_subfolder(self, parent_id: str, name: str) -> str: ...
    def verify_output_folder(self, folder_id: str) -> RemoteFolderIdentity: ...


class CloudFolderPublisher:
    """Create folders only after the exact target is durably recorded."""

    def __init__(self, connector: FolderPublicationConnector, journal: CloudPublicationJournal):
        self.connector = connector
        self.journal = journal

    def create_root(self, prefix: str = "EXCELTRUST_OUTPUT", *,
                    planned_name: str | None = None) -> RemoteFolderIdentity:
        name = plan_output_folder_name(prefix) if planned_name is None else validate_folder_name(planned_name)
        intent = CloudMutationIntent(
            uuid4().hex, "folder", self.connector.output_drive_id,
            self.connector.output_parent_id, name, folder_role="root",
        )
        return self._create(intent)

    def create_subfolder(self, parent: RemoteFolderIdentity, name: str) -> RemoteFolderIdentity:
        validate_folder_name(name)
        if (
            parent.drive_id != self.connector.output_drive_id
            or self.connector.verify_output_folder(parent.item_id) != parent
        ):
            raise CheckpointError("Subfolder parent evidence changed.")
        intent = CloudMutationIntent(
            uuid4().hex, "folder", parent.drive_id, parent.item_id, name,
            folder_parent_id=parent.parent_id, folder_name=parent.name, folder_role="child",
        )
        return self._create(intent)

    def _create(self, intent: CloudMutationIntent) -> RemoteFolderIdentity:
        self.journal.register(intent)
        self.journal.begin(intent)
        try:
            if intent.drive_id != self.connector.output_drive_id:
                raise CheckpointError("Cloud destination drive changed.")
            if intent.folder_role == "root":
                if intent.parent_id != self.connector.output_parent_id:
                    raise CheckpointError("Cloud destination anchor changed.")
                folder_id = self.connector.create_named_output_folder(intent.name)
            else:
                parent = self.connector.verify_output_folder(intent.parent_id)
                if parent != RemoteFolderIdentity(
                    intent.drive_id, intent.parent_id, intent.folder_parent_id, intent.folder_name,
                ):
                    raise CheckpointError("Cloud destination parent changed.")
                folder_id = self.connector.create_output_subfolder(intent.parent_id, intent.name)
            folder = self.connector.verify_output_folder(folder_id)
            if folder != RemoteFolderIdentity(intent.drive_id, folder_id, intent.parent_id, intent.name):
                raise CheckpointError("Created folder evidence does not match its intent.")
            self.journal.confirm(CloudMutationReceipt.for_folder(intent.operation_id, folder))
            return folder
        except BaseException as exc:
            try:
                self.journal.mark_uncertain(intent.operation_id)
            except CheckpointError:
                pass
            if not isinstance(exc, Exception):
                raise
            raise RemoteFolderCreationUncertainError(
                "Cloud folder operation requires reconciliation before further writes."
            ) from None
