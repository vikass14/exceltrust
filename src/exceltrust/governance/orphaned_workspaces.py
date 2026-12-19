
"""Controlled discovery and cleanup of orphaned workspaces."""

from __future__ import annotations

import json
import math
import os
import shutil
import stat
import time

from dataclasses import asdict, dataclass
from pathlib import Path

from exceltrust.exceptions import RetentionError
from exceltrust.governance.security import validate_filename


try:
    import fcntl
except ImportError:
    fcntl = None


MARKER_NAME = ".exceltrust-workspace.json"
LOCK_NAME = ".exceltrust-workspace.lock"
MARKER_VERSION = 1
MAX_MARKER_BYTES = 8192


# ============================================================
# SECURITY HELPERS
# ============================================================


def require_supported_platform():

    if (
        os.name != "posix"
        or fcntl is None
        or not hasattr(os, "O_NOFOLLOW")
        or not shutil.rmtree.avoids_symlink_attacks
    ):

        raise RetentionError(
            "Secure orphan management is unavailable "
            "on this platform."
        )


def inspect_directory(path: Path):

    for component in (path, *path.parents):

        if component.is_symlink():

            raise RetentionError(
                "Symbolic links are not permitted."
            )

    information = path.lstat()

    if not stat.S_ISDIR(information.st_mode):

        raise RetentionError(
            "Expected a real directory."
        )

    if information.st_uid != os.getuid():

        raise RetentionError(
            "Directory ownership mismatch."
        )

    if information.st_mode & 0o022:

        raise RetentionError(
            "Directory permissions are unsafe."
        )

    return information


def identity(information):

    return (
        information.st_dev,
        information.st_ino,
    )


def open_private_file(
    path: Path,
    flags: int,
):

    descriptor = os.open(
        path,
        flags | os.O_NOFOLLOW,
        0o600,
    )

    try:

        information = os.fstat(descriptor)

        if (
            not stat.S_ISREG(information.st_mode)
            or information.st_uid != os.getuid()
            or information.st_nlink != 1
            or information.st_mode & 0o077
        ):

            raise RetentionError(
                "Workspace control file is unsafe."
            )

        return descriptor

    except BaseException:

        os.close(descriptor)

        raise


# ============================================================
# ACTIVE WORKSPACE LEASE
# ============================================================


class WorkspaceLease:
    """Hold an exclusive lock during workspace use."""

    def __init__(self, path: Path):

        self.path = Path(path)

        self._descriptor = None

    def acquire(
        self,
        run_id: str,
        retained: bool = False,
    ):

        require_supported_platform()

        if self._descriptor is not None:

            raise RetentionError(
                "Workspace lease is already active."
            )

        information = inspect_directory(self.path)

        if information.st_mode & 0o077:

            raise RetentionError(
                "Workspace must be private."
            )

        validate_filename(run_id)

        if not self.path.name.startswith(
            f"run_{run_id}_"
        ):

            raise RetentionError(
                "Workspace name does not match run ID."
            )

        descriptor = open_private_file(
            self.path / LOCK_NAME,
            os.O_RDWR | os.O_CREAT | os.O_EXCL,
        )

        try:

            fcntl.flock(
                descriptor,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

            marker = {
                "version": MARKER_VERSION,
                "run_id": run_id,
                "created_at": time.time(),
                "owner_uid": os.getuid(),
                "device": information.st_dev,
                "inode": information.st_ino,
                "retained": bool(retained),
            }

            marker_descriptor = open_private_file(
                self.path / MARKER_NAME,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL,
            )

            with os.fdopen(
                marker_descriptor,
                "w",
                encoding="utf-8",
            ) as stream:

                json.dump(
                    marker,
                    stream,
                    allow_nan=False,
                )

                stream.flush()

                os.fsync(stream.fileno())

            self._descriptor = descriptor

        except BaseException:

            os.close(descriptor)

            raise

    def release(self):

        if self._descriptor is None:
            return

        descriptor = self._descriptor

        self._descriptor = None

        os.close(descriptor)


# ============================================================
# INSPECTION RESULTS
# ============================================================


@dataclass(frozen=True)
class WorkspaceFinding:

    workspace_name: str

    status: str

    reason: str

    age_seconds: float | None = None

    def to_dict(self):

        return asdict(self)


@dataclass(frozen=True)
class OrphanCleanupSummary:

    dry_run: bool

    inspected: int

    eligible: int

    deleted: int

    failed: int

    findings: tuple[WorkspaceFinding, ...]

    def to_dict(self):

        return asdict(self)


# ============================================================
# ORPHAN MANAGEMENT
# ============================================================


class OrphanWorkspaceManager:

    def __init__(
        self,
        root: str | Path,
        minimum_age_hours: float = 24,
    ):

        if (
            isinstance(minimum_age_hours, bool)
            or not isinstance(
                minimum_age_hours,
                (int, float),
            )
            or not math.isfinite(minimum_age_hours)
            or minimum_age_hours <= 0
        ):

            raise ValueError(
                "Minimum age must be a positive "
                "finite number."
            )

        self.root = Path(root).absolute()

        if ".." in self.root.parts:

            raise RetentionError(
                "Parent traversal is not permitted."
            )

        self.minimum_age_seconds = (
            minimum_age_hours * 3600
        )

    # --------------------------------------------------------
    # OWNERSHIP METADATA
    # --------------------------------------------------------

    def _read_marker(self, path: Path):

        descriptor = open_private_file(
            path / MARKER_NAME,
            os.O_RDONLY | os.O_NONBLOCK,
        )

        with os.fdopen(
            descriptor,
            "rb",
        ) as stream:

            content = stream.read(
                MAX_MARKER_BYTES + 1
            )

        if len(content) > MAX_MARKER_BYTES:

            raise RetentionError(
                "Workspace marker exceeds size limit."
            )

        marker = json.loads(content)

        if not isinstance(marker, dict):

            raise RetentionError(
                "Invalid workspace marker."
            )

        required_fields = {
            "version",
            "run_id",
            "created_at",
            "owner_uid",
            "device",
            "inode",
            "retained",
        }

        if set(marker) != required_fields:

            raise RetentionError(
                "Invalid workspace marker fields."
            )

        for field in (
            "version",
            "owner_uid",
            "device",
            "inode",
        ):

            if type(marker[field]) is not int:

                raise RetentionError(
                    "Invalid workspace identity metadata."
                )

        if marker["version"] != MARKER_VERSION:

            raise RetentionError(
                "Unsupported workspace marker version."
            )

        if marker["owner_uid"] != os.getuid():

            raise RetentionError(
                "Workspace owner mismatch."
            )

        if type(marker["retained"]) is not bool:

            raise RetentionError(
                "Invalid workspace retention metadata."
            )

        run_id = marker["run_id"]

        if not isinstance(run_id, str):

            raise RetentionError(
                "Invalid workspace run ID."
            )

        validate_filename(run_id)

        if not path.name.startswith(
            f"run_{run_id}_"
        ):

            raise RetentionError(
                "Workspace name mismatch."
            )

        created_at = marker["created_at"]

        if (
            isinstance(created_at, bool)
            or not isinstance(
                created_at,
                (int, float),
            )
            or not math.isfinite(created_at)
            or created_at <= 0
        ):

            raise RetentionError(
                "Invalid workspace creation time."
            )

        return marker

    # --------------------------------------------------------
    # CANDIDATE INSPECTION
    # --------------------------------------------------------

    def _inspect_candidate(
        self,
        path: Path,
        root_identity,
        dry_run: bool,
    ):

        name = path.name

        descriptor = None

        age = None

        deletion_started = False

        try:

            if path.parent != self.root:

                raise RetentionError(
                    "Workspace is outside approved root."
                )

            information = inspect_directory(path)

            if information.st_mode & 0o077:

                raise RetentionError(
                    "Workspace permissions are unsafe."
                )

            candidate_identity = identity(information)

            marker = self._read_marker(path)

            if candidate_identity != (
                marker["device"],
                marker["inode"],
            ):

                raise RetentionError(
                    "Workspace identity mismatch."
                )

            if marker["retained"]:

                return WorkspaceFinding(
                    name,
                    "retained",
                    "Explicit retention policy.",
                )

            age = time.time() - marker["created_at"]

            if age < 0:

                return WorkspaceFinding(
                    name,
                    "protected",
                    "Invalid future creation timestamp.",
                )

            descriptor = open_private_file(
                path / LOCK_NAME,
                os.O_RDWR | os.O_NONBLOCK,
            )

            try:

                fcntl.flock(
                    descriptor,
                    fcntl.LOCK_EX | fcntl.LOCK_NB,
                )

            except BlockingIOError:

                return WorkspaceFinding(
                    name,
                    "active",
                    "Workspace lease is held.",
                    age,
                )

            # Recheck identity after acquiring the lock.

            if identity(
                inspect_directory(self.root)
            ) != root_identity:

                raise RetentionError(
                    "Workspace root identity changed."
                )

            if identity(
                inspect_directory(path)
            ) != candidate_identity:

                raise RetentionError(
                    "Workspace identity changed."
                )

            if identity(
                os.fstat(descriptor)
            ) != identity(
                (path / LOCK_NAME).lstat()
            ):

                raise RetentionError(
                    "Workspace lock identity changed."
                )

            if self._read_marker(path) != marker:

                raise RetentionError(
                    "Workspace marker changed."
                )

            if age < self.minimum_age_seconds:

                return WorkspaceFinding(
                    name,
                    "recent",
                    "Minimum retention age not reached.",
                    age,
                )

            if dry_run:

                return WorkspaceFinding(
                    name,
                    "eligible",
                    "Unlocked workspace exceeds retention age.",
                    age,
                )

            deletion_started = True

            shutil.rmtree(path)

            if path.exists() or path.is_symlink():

                raise RetentionError(
                    "Workspace removal could not be verified."
                )

            return WorkspaceFinding(
                name,
                "deleted",
                "Eligible workspace removed.",
                age,
            )

        except Exception:

            return WorkspaceFinding(
                name,
                "failed" if deletion_started else "protected",
                (
                    "Workspace cleanup failed."
                    if deletion_started
                    else "Workspace safety verification failed."
                ),
                age,
            )

        finally:

            if descriptor is not None:

                os.close(descriptor)

    # --------------------------------------------------------
    # PUBLIC CLEANUP INTERFACE
    # --------------------------------------------------------

    def run(
        self,
        *,
        dry_run: bool = True,
        confirm: bool = False,
    ) -> OrphanCleanupSummary:

        require_supported_platform()

        if (
            type(dry_run) is not bool
            or type(confirm) is not bool
        ):

            raise ValueError(
                "Cleanup options must be boolean."
            )

        if not dry_run and not confirm:

            raise RetentionError(
                "Explicit confirmation is required "
                "for workspace deletion."
            )

        root_information = inspect_directory(
            self.root
        )

        root_identity = identity(
            root_information
        )

        findings = []

        for path in sorted(self.root.iterdir()):

            if not path.name.startswith("run_"):
                continue

            finding = self._inspect_candidate(
                path=path,
                root_identity=root_identity,
                dry_run=dry_run,
            )

            findings.append(finding)

        return OrphanCleanupSummary(
            dry_run=dry_run,
            inspected=len(findings),
            eligible=sum(
                finding.status in {
                    "eligible",
                    "deleted",
                    "failed",
                }
                for finding in findings
            ),
            deleted=sum(
                finding.status == "deleted"
                for finding in findings
            ),
            failed=sum(
                finding.status == "failed"
                for finding in findings
            ),
            findings=tuple(findings),
        )
