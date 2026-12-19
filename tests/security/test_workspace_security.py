
from __future__ import annotations

import os
import stat

import pytest

from exceltrust.exceptions import RetentionError
from exceltrust.governance.retention import (
    TemporaryWorkspace,
)


# ============================================================
# WORKSPACE LIFECYCLE
# ============================================================


def test_workspace_created_and_removed(tmp_path):

    root = tmp_path / "workspace"

    with TemporaryWorkspace(root, "test-run") as workspace:

        path = workspace.path

        assert path.is_dir()

        for name in [
            "downloads",
            "staging",
            "processed",
        ]:

            assert workspace.directory(name).is_dir()

    assert not path.exists()


def test_cleanup_after_processing_failure(tmp_path):

    root = tmp_path / "workspace"

    with pytest.raises(RuntimeError):

        with TemporaryWorkspace(root, "test-run") as workspace:

            path = workspace.path

            candidate = workspace.file_path(
                "downloads",
                "partial.xlsx",
            )

            candidate.write_bytes(b"partial content")

            raise RuntimeError("Simulated processing failure")

    assert not path.exists()


def test_cleanup_after_keyboard_interrupt(tmp_path):

    root = tmp_path / "workspace"

    with pytest.raises(KeyboardInterrupt):

        with TemporaryWorkspace(root, "test-run") as workspace:

            path = workspace.path

            raise KeyboardInterrupt()

    assert not path.exists()


def test_workspace_cannot_be_reused(tmp_path):

    workspace = TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    )

    with workspace:
        pass

    with pytest.raises(RetentionError):

        with workspace:
            pass


def test_inactive_workspace_rejected(tmp_path):

    workspace = TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    )

    with pytest.raises(RetentionError):

        workspace.directory("downloads")


def test_unknown_directory_rejected(tmp_path):

    with TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    ) as workspace:

        with pytest.raises(RetentionError):

            workspace.directory("unknown")


# ============================================================
# PERMISSIONS
# ============================================================


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX permissions required",
)
def test_private_workspace_permissions(tmp_path):

    with TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    ) as workspace:

        paths = [
            workspace.path,
            workspace.directory("downloads"),
            workspace.directory("staging"),
            workspace.directory("processed"),
        ]

        for path in paths:

            permissions = stat.S_IMODE(
                path.stat().st_mode
            )

            assert permissions == 0o700


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX permissions required",
)
def test_insecure_root_rejected(tmp_path):

    root = tmp_path / "workspace"

    root.mkdir()

    root.chmod(0o777)

    with pytest.raises(RetentionError):

        with TemporaryWorkspace(root, "test-run"):
            pass


# ============================================================
# SYMBOLIC LINK PROTECTION
# ============================================================


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symbolic links required",
)
def test_symlink_root_rejected(tmp_path):

    real = tmp_path / "real"
    real.mkdir()

    linked = tmp_path / "linked"

    linked.symlink_to(
        real,
        target_is_directory=True,
    )

    with pytest.raises(RetentionError):

        with TemporaryWorkspace(linked, "test-run"):
            pass


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symbolic links required",
)
def test_symlink_ancestor_rejected(tmp_path):

    real = tmp_path / "real"
    real.mkdir()

    linked = tmp_path / "linked"

    linked.symlink_to(
        real,
        target_is_directory=True,
    )

    with pytest.raises(RetentionError):

        with TemporaryWorkspace(
            linked / "workspace",
            "test-run",
        ):
            pass


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symbolic links required",
)
def test_symlink_file_rejected(tmp_path):

    outside = tmp_path / "outside.xlsx"

    outside.write_bytes(b"original content")

    with TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    ) as workspace:

        linked = (
            workspace.directory("downloads")
            / "linked.xlsx"
        )

        linked.symlink_to(outside)

        with pytest.raises(RetentionError):

            workspace.file_path(
                "downloads",
                "linked.xlsx",
            )

    assert outside.read_bytes() == b"original content"


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symbolic links required",
)
def test_symlink_directory_rejected(tmp_path):

    outside = tmp_path / "outside"
    outside.mkdir()

    original = outside / "original.xlsx"
    original.write_bytes(b"original content")

    with TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    ) as workspace:

        directory = workspace.directory("downloads")

        directory.rmdir()

        directory.symlink_to(
            outside,
            target_is_directory=True,
        )

        with pytest.raises(RetentionError):

            workspace.directory("downloads")

    assert original.read_bytes() == b"original content"


# ============================================================
# HARD LINK PROTECTION
# ============================================================


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX hard links required",
)
def test_hard_link_rejected(tmp_path):

    outside = tmp_path / "outside.xlsx"

    outside.write_bytes(b"original content")

    with TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    ) as workspace:

        linked = (
            workspace.directory("downloads")
            / "linked.xlsx"
        )

        os.link(outside, linked)

        with pytest.raises(RetentionError):

            workspace.file_path(
                "downloads",
                "linked.xlsx",
            )

    assert outside.read_bytes() == b"original content"


# ============================================================
# DIRECTORY IDENTITY
# ============================================================


def test_replaced_subdirectory_rejected(tmp_path):

    with TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    ) as workspace:

        directory = workspace.directory("downloads")

        directory.rename(
            workspace.path / "old_downloads"
        )

        directory.mkdir(mode=0o700)

        with pytest.raises(RetentionError):

            workspace.directory("downloads")


def test_replaced_workspace_rejected(tmp_path):

    workspace = TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    )

    workspace.__enter__()

    original_path = workspace.path

    moved_path = (
        original_path.parent / "moved_workspace"
    )

    original_path.rename(moved_path)

    original_path.mkdir(mode=0o700)

    with pytest.raises(RetentionError):

        workspace.cleanup()

    # The replacement directory must not be deleted.
    assert original_path.is_dir()

    original_path.rmdir()

    # Restore the genuine workspace for safe cleanup.
    moved_path.rename(original_path)

    workspace.cleanup()

    assert not original_path.exists()


# ============================================================
# CONCURRENT WORKSPACE ISOLATION
# ============================================================


def test_independent_workspaces(tmp_path):

    root = tmp_path / "workspace"

    with TemporaryWorkspace(
        root,
        "same-run",
    ) as first:

        with TemporaryWorkspace(
            root,
            "same-run",
        ) as second:

            assert first.path != second.path

            first_file = first.file_path(
                "downloads",
                "test.xlsx",
            )

            second_file = second.file_path(
                "downloads",
                "test.xlsx",
            )

            first_file.write_bytes(b"first")
            second_file.write_bytes(b"second")

            assert first_file.read_bytes() == b"first"

            assert second_file.read_bytes() == b"second"

            second_path = second.path

        assert not second_path.exists()

        assert first_file.exists()


# ============================================================
# CLEANUP FAILURE DETECTION
# ============================================================

def test_cleanup_failure_reported(
    tmp_path,
    monkeypatch,
):

    workspace = TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
    )

    workspace.__enter__()

    def failed_cleanup(path):

        raise PermissionError(
            "Simulated permission failure"
        )

    # Preserve the security capability attribute
    # expected by the production implementation.
    failed_cleanup.avoids_symlink_attacks = True

    with monkeypatch.context() as patch:

        patch.setattr(
            "exceltrust.governance.retention.shutil.rmtree",
            failed_cleanup,
        )

        with pytest.raises(
            RetentionError,
            match="Unable to remove temporary workspace",
        ):

            workspace.cleanup()

    # Failed cleanup must leave the workspace available
    # for a subsequent controlled cleanup attempt.
    assert workspace.path.exists()

    workspace.cleanup()

    assert not workspace.path.exists()



# ============================================================
# RETENTION CONFIGURATION
# ============================================================


def test_explicit_retention_on_failure(tmp_path):

    workspace = TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
        retain_on_failure=True,
    )

    with pytest.raises(RuntimeError):

        with workspace:

            path = workspace.path

            raise RuntimeError("Simulated failure")

    assert path.exists()

    workspace.cleanup()

    assert not path.exists()


def test_cleanup_disabled(tmp_path):

    workspace = TemporaryWorkspace(
        tmp_path / "workspace",
        "test-run",
        cleanup=False,
    )

    with workspace:

        path = workspace.path

    assert path.exists()

    workspace.cleanup()

    assert not path.exists()
