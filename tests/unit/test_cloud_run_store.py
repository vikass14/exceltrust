"""Offline run-store boundaries and crash/restart protection."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_journal import CloudMutationIntent, CloudMutationReceipt
from exceltrust.orchestration.cloud_run_store import CloudRunStore


@unittest.skipUnless(os.name == "posix", "Cloud run store requires POSIX")
class TestCloudRunStore(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "workspace"
        self.run_id = "1" * 32
        self.config_hash = "a" * 64

    def test_new_run_is_private_and_persistent(self):
        with CloudRunStore(self.root).session() as store:
            journal = store.create(self.run_id, self.config_hash)
            self.assertEqual(journal.path.parent.stat().st_mode & 0o777, 0o700)
            store.complete(journal)
            self.assertTrue((journal.path.parent / "complete.json").is_file())
        with CloudRunStore(self.root).session() as store:
            second = store.create("2" * 32, self.config_hash)
            store.complete(second)

    def test_unsealed_empty_journal_blocks_future_runs(self):
        with CloudRunStore(self.root).session() as store:
            store.create(self.run_id, self.config_hash)
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session():
                self.fail("Unsealed journal accepted")

    def test_abrupt_exit_releases_lock_but_blocks_new_runs(self):
        script = """
import os, sys
from pathlib import Path
from exceltrust.orchestration.cloud_run_store import CloudRunStore
with CloudRunStore(Path(sys.argv[1])).session() as store:
    store.create("1"*32, "a"*64)
    os._exit(9)
"""
        completed = subprocess.run(
            [sys.executable, "-c", script, str(self.root)], capture_output=True, timeout=15,
        )
        self.assertEqual(completed.returncode, 9, completed.stderr.decode(errors="replace"))
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session():
                self.fail("Interrupted run reused")

    def test_lock_blocks_concurrent_store(self):
        with CloudRunStore(self.root).session():
            with self.assertRaises(CheckpointError):
                with CloudRunStore(self.root).session():
                    self.fail("Second writer acquired lock")

    def test_prepared_or_attempting_cannot_be_sealed(self):
        with CloudRunStore(self.root).session() as store:
            journal = store.create(self.run_id, self.config_hash)
            intent = CloudMutationIntent(
                "operation", "folder", "drive", "anchor", "run", folder_role="root",
            )
            journal.register(intent)
            with self.assertRaises(CheckpointError):
                store.complete(journal)
            journal.begin(intent)
            with self.assertRaises(CheckpointError):
                store.complete(journal)

    def test_verified_receipts_can_be_sealed(self):
        with CloudRunStore(self.root).session() as store:
            journal = store.create(self.run_id, self.config_hash)
            intent = CloudMutationIntent(
                "operation", "folder", "drive", "anchor", "run", folder_role="root",
            )
            journal.register(intent)
            journal.begin(intent)
            journal.confirm(CloudMutationReceipt("operation", "drive", "anchor", "run", "folder"))
            store.complete(journal)
        with CloudRunStore(self.root).session():
            pass

    def test_corrupted_completion_blocks_runs(self):
        with CloudRunStore(self.root).session() as store:
            journal = store.create(self.run_id, self.config_hash)
            store.complete(journal)
        (journal.path.parent / "complete.json").write_text("{}")
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session():
                self.fail("Corrupted seal accepted")

    def test_prior_run_under_other_configuration_still_blocks(self):
        with CloudRunStore(self.root).session() as store:
            store.create(self.run_id, self.config_hash)
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session() as store:
                store.create("2" * 32, "b" * 64)

    def test_symlink_root_rejected(self):
        real = self.root.parent / "real"
        real.mkdir(mode=0o700)
        self.root.symlink_to(real, target_is_directory=True)
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session():
                self.fail("Symlink accepted")

    def test_shared_root_rejected(self):
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session():
                self.fail("Shared root accepted")

    def test_run_id_cannot_be_reused(self):
        with CloudRunStore(self.root).session() as store:
            journal = store.create(self.run_id, self.config_hash)
            store.complete(journal)
        with CloudRunStore(self.root).session() as store:
            with self.assertRaises(CheckpointError):
                store.create(self.run_id, self.config_hash)

    def test_lock_symlink_rejected(self):
        with CloudRunStore(self.root).session():
            pass
        lock = self.root / "cloud-publications" / ".lock"
        lock.unlink()
        victim = self.root / "victim"
        victim.write_text("preserved")
        lock.symlink_to(victim)
        with self.assertRaises(CheckpointError):
            with CloudRunStore(self.root).session():
                self.fail("Unsafe lock accepted")
        self.assertEqual(victim.read_text(), "preserved")
