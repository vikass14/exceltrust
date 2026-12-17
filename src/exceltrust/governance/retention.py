
"""Secure temporary workspace and data retention management."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from pathlib import Path

from exceltrust.exceptions import RetentionError
from exceltrust.governance.security import validate_filename
from exceltrust.governance.orphaned_workspaces import (
    WorkspaceLease,
)

WORKSPACE_DIRECTORIES = frozenset({
    "downloads",
    "staging",
    "processed",
})


# ============================================================
# FILESYSTEM SECURITY HELPERS
# ============================================================


def reject_symbolic_links(path: Path) -> None:
    """Reject symbolic links in a path and its ancestors."""

    for component in reversed(
        (path, *path.parents)
    ):

        if component.is_symlink():

            raise RetentionError(
                "Symbolic links are not permitted "
                "in workspace paths."
            )


def directory_identity(path: Path) -> tuple[int, int]:
    """Return the filesystem identity of a real directory."""

    try:

        information = path.lstat()

    except OSError:

        raise RetentionError(
            "Unable to inspect workspace directory."
        ) from None

    if not stat.S_ISDIR(information.st_mode):

        raise RetentionError(
            "Workspace path is not a real directory."
        )

    return (
        information.st_dev,
        information.st_ino,
    )


def verify_private_directory(path: Path) -> None:
    """Verify ownership and restrictive POSIX permissions."""

    information = path.lstat()

    if not stat.S_ISDIR(information.st_mode):

        raise RetentionError(
            "Expected a real workspace directory."
        )

    if os.name == "posix":

        if information.st_uid != os.getuid():

            raise RetentionError(
                "Workspace directory ownership mismatch."
            )

        if information.st_mode & 0o077:

            raise RetentionError(
                "Workspace directory permissions "
                "are not sufficiently restrictive."
            )



# ============================================================
# TEMPORARY WORKSPACE
# ============================================================


class TemporaryWorkspace:
    """Manage isolated temporary workbook storage."""

    def __init__(
        self,
        root: str | Path,
        run_id: str,
        cleanup: bool = True,
        retain_on_failure: bool = False,
    ):

        # Preserve the original path structure so that
        # symbolic links can be detected before resolution.
        self.root = Path(root).absolute()

        if ".." in self.root.parts:

            raise RetentionError(
                "Parent traversal is not permitted "
                "in workspace paths."
            )

        self.run_id = validate_filename(run_id)

        self.cleanup_enabled = cleanup
        self.retain_on_failure = retain_on_failure

        self.path: Path | None = None

        self._active = False

        self._root_identity: tuple[int, int] | None = None

        self._workspace_identity: (
            tuple[int, int] | None
        ) = None

        self._directory_identities: dict[
            str, tuple[int, int]
        ] = {}

        # Workspace lease for orphan management.
        self._lease: WorkspaceLease | None = None

    # --------------------------------------------------------
    # ROOT INITIALISATION
    # --------------------------------------------------------

    def _prepare_root(self) -> None:

        reject_symbolic_links(self.root)

        self.root.mkdir(
            mode=0o700,
            parents=True,
            exist_ok=True,
        )

        reject_symbolic_links(self.root)

        information = self.root.lstat()

        if not stat.S_ISDIR(information.st_mode):

            raise RetentionError(
                "Workspace root must be a directory."
            )

        if os.name == "posix":

            if information.st_uid != os.getuid():

                raise RetentionError(
                    "Workspace root ownership mismatch."
                )

            if information.st_mode & 0o022:

                raise RetentionError(
                    "Workspace root must not be writable "
                    "by other users or groups."
                )

        self._root_identity = directory_identity(
            self.root
        )

    # --------------------------------------------------------
    # WORKSPACE IDENTITY
    # --------------------------------------------------------

    def _verify_workspace(self) -> None:

        if self.path is None:

            raise RetentionError(
                "Workspace has not been created."
            )

        reject_symbolic_links(self.root)
        reject_symbolic_links(self.path)

        if self.path.parent != self.root:

            raise RetentionError(
                "Workspace is outside its approved root."
            )

        if not self.path.name.startswith(
            f"run_{self.run_id}_"
        ):

            raise RetentionError(
                "Workspace naming verification failed."
            )

        if (
            directory_identity(self.root)
            != self._root_identity
        ):

            raise RetentionError(
                "Workspace root identity has changed."
            )

        if (
            directory_identity(self.path)
            != self._workspace_identity
        ):

            raise RetentionError(
                "Workspace identity has changed."
            )

        verify_private_directory(self.path)

    # --------------------------------------------------------
    # CONTEXT ENTRY
    # --------------------------------------------------------

    def __enter__(self) -> TemporaryWorkspace:

        if self._active:

            raise RetentionError(
                "Workspace is already active."
            )

        if self.path is not None:

            raise RetentionError(
                "Workspace instances cannot be reused."
            )

        try:

            self._prepare_root()

            self.path = Path(
                tempfile.mkdtemp(
                    prefix=f"run_{self.run_id}_",
                    dir=self.root,
                )
            )

            self._workspace_identity = directory_identity(
                self.path
            )

            verify_private_directory(self.path)

            # Acquire once, before exposing the workspace for use.
            if os.name == "posix":
                self._lease = WorkspaceLease(self.path)
                self._lease.acquire(
                    run_id=self.run_id,
                    retained=(
                        not self.cleanup_enabled
                        or self.retain_on_failure
                    ),
                )

            for name in sorted(WORKSPACE_DIRECTORIES):

                directory = self.path / name

                directory.mkdir(mode=0o700)

                verify_private_directory(directory)

                self._directory_identities[name] = (
                    directory_identity(directory)
                )

            self._verify_workspace()

        except BaseException as error:

            if self.path is not None:

                try:

                    self.cleanup()

                except Exception:

                    raise RetentionError(
                        "Workspace initialisation failed "
                        "and cleanup could not be verified."
                    ) from None

            if isinstance(error, OSError):

                raise RetentionError(
                    "Unable to create temporary workspace."
                ) from None

            raise

        self._active = True

        return self

    # --------------------------------------------------------
    # DIRECTORY ACCESS
    # --------------------------------------------------------

    def directory(self, name: str) -> Path:

        if not self._active:

            raise RetentionError(
                "Workspace is not active."
            )

        if name not in WORKSPACE_DIRECTORIES:

            raise RetentionError(
                "Unknown workspace directory."
            )

        self._verify_workspace()

        directory = self.path / name

        reject_symbolic_links(directory)

        if (
            directory_identity(directory)
            != self._directory_identities[name]
        ):

            raise RetentionError(
                "Workspace subdirectory identity "
                "has changed."
            )

        verify_private_directory(directory)

        return directory

    # --------------------------------------------------------
    # SAFE FILE PATH
    # --------------------------------------------------------

    def file_path(
        self,
        directory: str,
        filename: str,
    ) -> Path:

        validated_name = validate_filename(filename)

        parent = self.directory(directory)

        candidate = parent / validated_name

        if candidate.parent != parent:

            raise RetentionError(
                "Invalid workspace file location."
            )

        reject_symbolic_links(candidate)

        if candidate.exists():

            information = candidate.lstat()

            if not stat.S_ISREG(information.st_mode):

                raise RetentionError(
                    "Workspace file must be a regular file."
                )

            if information.st_nlink != 1:

                raise RetentionError(
                    "Hard-linked workspace files "
                    "are not permitted."
                )

        return candidate

    def _release_lease(self) -> None:
        """Release the workspace lease once, if present."""
        lease = self._lease
        self._lease = None
        if lease is not None:
            lease.release()

    # --------------------------------------------------------
    # CLEANUP
    # --------------------------------------------------------

    def cleanup(self) -> None:

        try:

            if self.path is None:
                return

            reject_symbolic_links(self.path)

            if not self.path.exists():

                self._active = False

                return

            self._verify_workspace()

            # Refuse recursive deletion on platforms where
            # shutil cannot provide symlink-resistant removal.
            if (
                os.name == "posix"
                and not shutil.rmtree.avoids_symlink_attacks
            ):

                raise RetentionError(
                    "Secure recursive cleanup "
                    "is unavailable on this platform."
                )

            shutil.rmtree(self.path)

            if (
                self.path.exists()
                or self.path.is_symlink()
            ):

                raise RetentionError(
                    "Workspace cleanup could not be verified."
                )


        except OSError as error:

            raise RetentionError(
                "Unable to remove temporary workspace. "
                f"Error type: {type(error).__name__}. "
                f"Error code: {error.errno}."
            ) from None


        finally:
            self._active = False
            self._release_lease()


    # --------------------------------------------------------
    # CONTEXT EXIT
    # --------------------------------------------------------

    def __exit__(
        self,
        exc_type,
        exc_value,
        traceback,
    ) -> bool:

        try:

            if not self.cleanup_enabled:

                return False

            if (
                exc_type is not None
                and self.retain_on_failure
            ):

                return False

            self.cleanup()

        finally:

            self._active = False

            self._release_lease()

        return False
