"""Temporary workspace and data retention management."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from exceltrust.exceptions import RetentionError
from exceltrust.governance.security import (
    safe_join,
    validate_filename,
)


class TemporaryWorkspace:
    """Manage an isolated, run-specific temporary workspace."""

    def __init__(
        self,
        root: str | Path,
        run_id: str,
        cleanup: bool = True,
        retain_on_failure: bool = False,
    ):

        self.root = Path(root).resolve()
        self.run_id = validate_filename(run_id)

        self.cleanup_enabled = cleanup
        self.retain_on_failure = retain_on_failure

        self.path: Path | None = None
        self._active = False

    def __enter__(self) -> TemporaryWorkspace:

        if self._active:
            raise RetentionError(
                "Workspace is already active."
            )

        try:

            self.root.mkdir(
                parents=True,
                exist_ok=True,
            )

            self.path = Path(
                tempfile.mkdtemp(
                    prefix=f"run_{self.run_id}_",
                    dir=self.root,
                )
            )

            for name in (
                "downloads",
                "staging",
                "processed",
            ):

                (self.path / name).mkdir()

        except OSError as exc:

            if self.path is not None:
                shutil.rmtree(
                    self.path,
                    ignore_errors=True,
                )

            raise RetentionError(
                "Unable to create temporary workspace."
            ) from exc

        self._active = True

        return self

    def directory(self, name: str) -> Path:

        if not self._active or self.path is None:
            raise RetentionError(
                "Workspace is not active."
            )

        if name not in {
            "downloads",
            "staging",
            "processed",
        }:
            raise RetentionError(
                "Unknown workspace directory."
            )

        directory = safe_join(self.path, name)

        if not directory.is_dir():
            raise RetentionError(
                "Workspace directory is missing."
            )

        return directory

    def file_path(
        self,
        directory: str,
        filename: str,
    ) -> Path:

        return safe_join(
            self.directory(directory),
            filename,
        )

    def cleanup(self) -> None:

        if self.path is None:
            return

        if self.path.is_symlink():
            raise RetentionError(
                "Workspace cannot be a symbolic link."
            )

        if self.path.parent != self.root:
            raise RetentionError(
                "Workspace is outside its approved root."
            )

        if not self.path.name.startswith(
            f"run_{self.run_id}_"
        ):
            raise RetentionError(
                "Workspace ownership check failed."
            )

        try:

            if self.path.exists():
                shutil.rmtree(self.path)

        except OSError as exc:

            raise RetentionError(
                "Unable to remove temporary workspace."
            ) from exc

        self._active = False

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

        return False
