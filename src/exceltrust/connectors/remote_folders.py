"""Fail-closed, session-scoped Microsoft Graph output folder management."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import quote
from uuid import uuid4

from exceltrust.exceptions import (
    ConnectorError,
    RemoteIdentityError,
    RemoteFolderCreationUncertainError,
)


class FolderClient(Protocol):
    def get_json(self, endpoint: str) -> dict: ...
    def request(self, method: str, endpoint: str, **kwargs: Any) -> Any: ...


def validate_folder_name(name: str) -> str:
    """Accept a conservative, portable subset of Graph folder names."""
    if (
        not isinstance(name, str)
        or not name
        or len(name.encode("utf-16-le", errors="surrogatepass")) // 2 > 255
        or name != name.strip()
        or name.endswith(".")
        or any(not char.isprintable() or char in '<>:"/\\|?*#%' for char in name)
    ):
        raise ConnectorError("Invalid remote folder name.")

    folded = name.casefold()
    reserved = {"con", "prn", "aux", "nul", ".lock", "desktop.ini", "forms"}
    reserved.update(f"com{i}" for i in range(10))
    reserved.update(f"lpt{i}" for i in range(10))
    if (
        folded in reserved
        or folded.split(".")[0] in reserved
        or "_vti_" in folded
        or folded.startswith("~$")
    ):
        raise ConnectorError("Reserved remote folder name.")
    return name


def _valid_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and value not in {".", ".."}
        and all(c.isprintable() and not c.isspace() and c not in "/\\?#%" for c in value)
    )


def plan_output_folder_name(prefix: str = "EXCELTRUST_OUTPUT") -> str:
    """Generate a name without making any remote request."""
    validate_folder_name(prefix)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
    return validate_folder_name(f"{prefix}_{stamp}_{uuid4().hex[:8]}")


@dataclass(frozen=True)
class RemoteFolderIdentity:
    drive_id: str
    item_id: str
    parent_id: str
    name: str


class RemoteFolderManager:
    """Create and verify folders beneath one configured destination anchor.

    This registry is intentionally in-memory. It is not crash-recovery evidence.
    A possibly executed POST blocks further mutations for this manager.
    """

    def __init__(
        self,
        client: FolderClient,
        drive_id: str,
        parent_id: str,
        source_drive_id: str,
        source_folder_id: str,
    ) -> None:
        if not all(_valid_id(v) for v in (drive_id, parent_id, source_drive_id, source_folder_id)):
            raise ConnectorError("Incomplete or invalid remote folder identity.")
        self.client = client
        self.drive_id = drive_id
        self.parent_id = parent_id
        self.source_drive_id = source_drive_id
        self.source_folder_id = source_folder_id
        self._folders: dict[str, RemoteFolderIdentity] = {}
        self._uncertain = False

    @property
    def creation_uncertain(self) -> bool:
        return self._uncertain

    def _endpoint(self, item_id: str) -> str:
        if not _valid_id(item_id):
            raise RemoteIdentityError("Invalid remote item identity.")
        return f"/drives/{quote(self.drive_id, safe='')}/items/{quote(item_id, safe='')}"

    @staticmethod
    def _is_folder(item: object, item_id: str) -> bool:
        return (
            isinstance(item, dict)
            and item.get("id") == item_id
            and isinstance(item.get("folder"), dict)
            and not any(key in item for key in ("remoteItem", "file", "deleted", "package"))
        )

    def _read_folder(self, item_id: str) -> dict:
        try:
            item = self.client.get_json(self._endpoint(item_id))
        except Exception:
            raise RemoteIdentityError("Remote folder could not be read.") from None
        if not self._is_folder(item, item_id):
            raise RemoteIdentityError("Remote item is not the expected ordinary folder.")
        return item

    def _verify_anchor(self) -> None:
        item = self._read_folder(self.parent_id)
        parent = item.get("parentReference")
        # A drive root can legitimately lack a parent reference.
        if parent is None and isinstance(item.get("root"), dict):
            return
        if not isinstance(parent, dict) or parent.get("driveId") != self.drive_id:
            raise RemoteIdentityError("Configured output parent drive could not be verified.")

    def _verify_identity(self, record: RemoteFolderIdentity) -> None:
        item = self._read_folder(record.item_id)
        parent = item.get("parentReference")
        if (
            item.get("name") != record.name
            or not isinstance(parent, dict)
            or parent.get("id") != record.parent_id
            or parent.get("driveId") != record.drive_id
            or "root" in item
        ):
            raise RemoteIdentityError("Remote output folder identity or location changed.")

    def verify(self, folder_id: str) -> RemoteFolderIdentity:
        """Verify a session-owned folder and all of its managed ancestors."""
        if not _valid_id(folder_id) or folder_id not in self._folders:
            raise RemoteIdentityError("Destination is not a verified session-owned folder.")
        record = self._folders[folder_id]
        current = record
        visited: set[str] = set()
        while True:
            if current.item_id in visited or current.drive_id != self.drive_id:
                raise RemoteIdentityError("Invalid output folder ancestry.")
            visited.add(current.item_id)
            self._verify_identity(current)
            if current.parent_id == self.parent_id:
                break
            if current.parent_id not in self._folders:
                raise RemoteIdentityError("Unregistered output folder ancestor.")
            current = self._folders[current.parent_id]
        self._verify_anchor()
        return record

    def _require_mutation_allowed(self) -> None:
        if self._uncertain:
            raise RemoteFolderCreationUncertainError(
                "A previous folder creation is unresolved; inspect the destination before retrying."
            )

    def require_destination(self, folder_id: str) -> RemoteFolderIdentity:
        """Fail closed before publishing to a folder."""
        self._require_mutation_allowed()
        return self.verify(folder_id)

    def create_root(self, name: str) -> RemoteFolderIdentity:
        return self._create(self.parent_id, name)

    def create_subfolder(self, parent_id: str, name: str) -> RemoteFolderIdentity:
        if not _valid_id(parent_id) or parent_id not in self._folders:
            raise RemoteIdentityError("Subfolder parent is not owned by this session.")
        return self._create(parent_id, name)

    def _create(self, parent_id: str, name: str) -> RemoteFolderIdentity:
        self._require_mutation_allowed()
        name = validate_folder_name(name)
        if any(
            folder.parent_id == parent_id and folder.name.casefold() == name.casefold()
            for folder in self._folders.values()
        ):
            raise ConnectorError("Output folder name is already registered.")
        if parent_id == self.parent_id:
            self._verify_anchor()
        else:
            self.verify(parent_id)

        # From this point, a failure is conservatively treated as potentially
        # committed. GraphClient must not retry POST automatically.
        try:
            with self.client.request(
                "POST",
                self._endpoint(parent_id) + "/children",
                expected_status=(201,),
                json={
                    "name": name,
                    "folder": {},
                    "@microsoft.graph.conflictBehavior": "fail",
                },
            ) as response:
                item = response.json()
            folder_id = item.get("id") if isinstance(item, dict) else None
            if (
                not _valid_id(folder_id)
                or folder_id == self.parent_id
                or folder_id == parent_id
                or folder_id in self._folders
                or (self.drive_id == self.source_drive_id and folder_id == self.source_folder_id)
                or not self._is_folder(item, folder_id)
                or item.get("name") != name
                or "root" in item
            ):
                raise RemoteIdentityError("Folder creation returned invalid evidence.")
            # The creation response may omit parentReference. If supplied,
            # reject contradictions; authoritative GET must always match.
            if "parentReference" in item:
                parent = item["parentReference"]
                if (
                    not isinstance(parent, dict)
                    or parent.get("id") != parent_id
                    or parent.get("driveId") != self.drive_id
                ):
                    raise RemoteIdentityError("Folder creation returned inconsistent parent evidence.")
            record = RemoteFolderIdentity(self.drive_id, folder_id, parent_id, name)
            self._verify_identity(record)
            if parent_id == self.parent_id:
                self._verify_anchor()
            else:
                self.verify(parent_id)
            self._folders[folder_id] = record
            return record
        except BaseException as exc:
            self._uncertain = True
            if not isinstance(exc, Exception):
                raise
            raise RemoteFolderCreationUncertainError(
                "Folder creation may have occurred but could not be verified; "
                "inspect the destination before retrying."
            ) from None
