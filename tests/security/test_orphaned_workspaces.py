
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

from exceltrust.exceptions import RetentionError

from exceltrust.governance.retention import (
    TemporaryWorkspace,
)

from exceltrust.governance.orphaned_workspaces import (
    MARKER_NAME,
    LOCK_NAME,
    WorkspaceLease,
    OrphanWorkspaceManager,
)


pytestmark = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX workspace locking required",
)


# ============================================================
# FIXTURES
# ============================================================


@pytest.fixture
def root(tmp_path):

    path = tmp_path / "workspace"

    path.mkdir(mode=0o700)

    return path


def create_abandoned_workspace(
    root,
    name="run_synthetic_abandoned",
    age_hours=48,
    retained=False,
):

    path = root / name

    path.mkdir(mode=0o700)

    lease = WorkspaceLease(path)

    lease.acquire(
        run_id="synthetic",
        retained=retained,
    )

    marker_path = path / MARKER_NAME

    marker = json.loads(
        marker_path.read_text()
    )

    marker["created_at"] = (
        time.time() - age_hours * 3600
    )

    marker_path.write_text(
        json.dumps(marker)
    )

    lease.release()

    downloads = path / "downloads"

    downloads.mkdir(mode=0o700)

    (downloads / "synthetic.xlsx").write_bytes(
        b"Synthetic temporary content"
    )

    return path


# ============================================================
# POLICY VALIDATION
# ============================================================


@pytest.mark.parametrize(
    "age",
    [
        0,
        -1,
        True,
        float("nan"),
        float("inf"),
        "24",
    ],
)
def test_invalid_retention_age(root, age):

    with pytest.raises(ValueError):

        OrphanWorkspaceManager(
            root,
            minimum_age_hours=age,
        )


def test_deletion_requires_confirmation(root):

    manager = OrphanWorkspaceManager(root)

    with pytest.raises(
        RetentionError,
        match="Explicit confirmation",
    ):

        manager.run(dry_run=False)


# ============================================================
# DRY RUN AND DELETION
# ============================================================


def test_dry_run_preserves_workspace(root):

    path = create_abandoned_workspace(root)

    result = OrphanWorkspaceManager(root).run()

    assert result.dry_run is True

    assert result.inspected == 1

    assert result.eligible == 1

    assert result.deleted == 0

    assert path.exists()


def test_confirmed_cleanup(root):

    path = create_abandoned_workspace(root)

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.deleted == 1

    assert result.failed == 0

    assert not path.exists()


def test_recent_workspace_preserved(root):

    path = create_abandoned_workspace(
        root,
        age_hours=1,
    )

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.deleted == 0

    assert result.findings[0].status == "recent"

    assert path.exists()


def test_retained_workspace_preserved(root):

    path = create_abandoned_workspace(
        root,
        retained=True,
    )

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.findings[0].status == "retained"

    assert path.exists()


# ============================================================
# ACTIVE WORKSPACE PROTECTION
# ============================================================


def test_active_workspace_protected(root):

    with TemporaryWorkspace(
        root,
        "active-test",
    ) as workspace:

        path = workspace.path

        marker_path = path / MARKER_NAME

        marker = json.loads(
            marker_path.read_text()
        )

        marker["created_at"] = (
            time.time() - 48 * 3600
        )

        marker_path.write_text(
            json.dumps(marker)
        )

        result = OrphanWorkspaceManager(root).run(
            dry_run=False,
            confirm=True,
        )

        assert result.deleted == 0

        assert result.findings[0].status == "active"

        assert path.exists()

    assert not path.exists()


def test_forced_process_termination(root):

    script = """
import sys
import time

from exceltrust.governance.retention import (
    TemporaryWorkspace,
)

with TemporaryWorkspace(
    sys.argv[1],
    "crash-test",
) as workspace:

    print(workspace.path.name, flush=True)

    time.sleep(60)
"""

    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            str(root),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    try:

        deadline = time.monotonic() + 10

        marker_paths = []

        while time.monotonic() < deadline:

            marker_paths = list(
                root.glob(
                    f"run_crash-test_*/{MARKER_NAME}"
                )
            )

            if marker_paths:

                try:

                    json.loads(
                        marker_paths[0].read_text()
                    )

                    break

                except json.JSONDecodeError:

                    pass

            if process.poll() is not None:

                pytest.fail(
                    "Workspace subprocess exited early."
                )

            time.sleep(0.05)

        else:

            pytest.fail(
                "Workspace creation timed out."
            )

        path = marker_paths[0].parent

        process.kill()

        process.communicate(timeout=10)

        assert path.exists()

        marker_path = path / MARKER_NAME

        marker = json.loads(
            marker_path.read_text()
        )

        marker["created_at"] = (
            time.time() - 48 * 3600
        )

        marker_path.write_text(
            json.dumps(marker)
        )

        result = OrphanWorkspaceManager(root).run(
            dry_run=False,
            confirm=True,
        )

        assert result.deleted == 1

        assert not path.exists()

    finally:

        if process.poll() is None:

            process.kill()

        process.communicate(timeout=10)


# ============================================================
# UNRECOGNISED DIRECTORY PROTECTION
# ============================================================


def test_unrelated_directory_preserved(root):

    path = root / "important_data"

    path.mkdir()

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.inspected == 0

    assert path.exists()


def test_missing_marker_protected(root):

    path = root / "run_unknown"

    path.mkdir(mode=0o700)

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.findings[0].status == "protected"

    assert path.exists()


def test_missing_lock_protected(root):

    path = create_abandoned_workspace(root)

    (path / LOCK_NAME).unlink()

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.findings[0].status == "protected"

    assert path.exists()


def test_corrupted_marker_protected(root):

    path = create_abandoned_workspace(root)

    (path / MARKER_NAME).write_text(
        "Invalid JSON"
    )

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.findings[0].status == "protected"

    assert path.exists()


def test_modified_identity_protected(root):

    path = create_abandoned_workspace(root)

    marker_path = path / MARKER_NAME

    marker = json.loads(
        marker_path.read_text()
    )

    marker["inode"] += 1

    marker_path.write_text(
        json.dumps(marker)
    )

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.findings[0].status == "protected"

    assert path.exists()


# ============================================================
# SYMBOLIC LINK PROTECTION
# ============================================================


def test_symlink_workspace_protected(
    root,
    tmp_path,
):

    outside = tmp_path / "outside"

    outside.mkdir()

    original = outside / "important.xlsx"

    original.write_bytes(b"Original content")

    linked = root / "run_synthetic_link"

    linked.symlink_to(
        outside,
        target_is_directory=True,
    )

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.deleted == 0

    assert result.findings[0].status == "protected"

    assert original.read_bytes() == b"Original content"


def test_symlink_marker_protected(
    root,
    tmp_path,
):

    path = create_abandoned_workspace(root)

    marker_path = path / MARKER_NAME

    outside = tmp_path / "outside.json"

    outside.write_bytes(
        marker_path.read_bytes()
    )

    marker_path.unlink()

    marker_path.symlink_to(outside)

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.findings[0].status == "protected"

    assert outside.exists()

    assert path.exists()


# ============================================================
# CLEANUP FAILURE
# ============================================================


def test_cleanup_failure_reported(
    root,
    monkeypatch,
):

    path = create_abandoned_workspace(root)

    def failed_cleanup(path):

        raise PermissionError(
            "SYNTHETIC_PRIVATE_PATH"
        )

    failed_cleanup.avoids_symlink_attacks = True

    monkeypatch.setattr(
        "exceltrust.governance.orphaned_workspaces."
        "shutil.rmtree",
        failed_cleanup,
    )

    result = OrphanWorkspaceManager(root).run(
        dry_run=False,
        confirm=True,
    )

    assert result.failed == 1

    assert result.deleted == 0

    assert path.exists()

    assert (
        "SYNTHETIC_PRIVATE_PATH"
        not in json.dumps(result.to_dict())
    )


# ============================================================
# SUMMARY ACCOUNTING
# ============================================================


def test_multiple_workspace_classifications(root):

    create_abandoned_workspace(
        root,
        name="run_synthetic_old",
        age_hours=48,
    )

    create_abandoned_workspace(
        root,
        name="run_synthetic_recent",
        age_hours=1,
    )

    create_abandoned_workspace(
        root,
        name="run_synthetic_retained",
        retained=True,
    )

    result = OrphanWorkspaceManager(root).run()

    assert result.inspected == 3

    assert result.eligible == 1

    assert result.deleted == 0

    statuses = {
        finding.status
        for finding in result.findings
    }

    assert statuses == {
        "eligible",
        "recent",
        "retained",
    }

    json.dumps(result.to_dict())
