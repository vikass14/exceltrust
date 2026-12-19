"""Offline inspection is non-mutating, redacted and fail-closed."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_inspection import CloudRunInspector
from exceltrust.orchestration.cloud_journal import CloudMutationIntent, CloudMutationReceipt
from exceltrust.orchestration.cloud_run_store import CloudRunStore


@unittest.skipUnless(os.name == "posix", "Cloud run-store inspection requires POSIX")
class TestCloudInspection(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "workspace"
        self.run_id = "1" * 32
        self.config_hash = "a" * 64
        self.inspector = CloudRunInspector(self.root, self.config_hash)

    def create(self, state=None, *, seal=False):
        with CloudRunStore(self.root).session() as store:
            journal = store.create(self.run_id, self.config_hash)
            intent = CloudMutationIntent(
                "synthetic-operation", "folder", "private-drive", "private-parent",
                "private-folder", folder_role="root",
            )
            if state is not None:
                journal.register(intent)
            if state in {"attempting", "uncertain", "verified"}:
                journal.begin(intent)
            if state == "uncertain":
                journal.mark_uncertain(intent.operation_id)
            if state == "verified":
                journal.confirm(CloudMutationReceipt(
                    intent.operation_id, intent.drive_id, intent.parent_id,
                    intent.name, "private-created-folder",
                ))
            if seal:
                store.complete(journal)
            return journal.path

    def test_missing_store_does_not_create_paths(self):
        result = self.inspector.inspect()
        self.assertFalse(result["store_exists"])
        self.assertFalse(result["review_required"])
        self.assertEqual(result["runs"], [])
        self.assertFalse(self.root.exists())

    def test_empty_existing_workspace_is_not_changed(self):
        self.root.mkdir(mode=0o700)
        self.assertFalse(self.inspector.inspect()["store_exists"])
        self.assertEqual(list(self.root.iterdir()), [])

    def test_writer_lock_refuses_inspection(self):
        with CloudRunStore(self.root).session():
            with self.assertRaises(CheckpointError):
                self.inspector.inspect()

    def test_shared_reader_blocks_writer(self):
        with CloudRunStore(self.root).session():
            pass
        with CloudRunStore(self.root).inspection() as exists:
            self.assertTrue(exists)
            self.assertTrue(self.inspector.inspect()["store_exists"])
            with self.assertRaises(CheckpointError):
                with CloudRunStore(self.root).session():
                    self.fail("Writer acquired lock during inspection")

    def test_sealed_run_is_recorded_not_currently_remote_verified(self):
        path = self.create("verified", seal=True)
        before = path.read_bytes()
        seal = (path.parent / "complete.json").read_bytes()
        result = self.inspector.inspect(self.run_id)
        row = result["runs"][0]
        self.assertFalse(result["remote_checked"])
        self.assertFalse(result["review_required"])
        self.assertEqual(row["status"], "sealed")
        self.assertEqual(row["operations"][0]["action"], "recorded_verified")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual((path.parent / "complete.json").read_bytes(), seal)
        for value in ("private-drive", "private-parent", "private-folder", "private-created-folder"):
            self.assertNotIn(value, str(result))

    def test_list_omits_details_until_run_selected(self):
        self.create("verified", seal=True)
        row = self.inspector.inspect()["runs"][0]
        self.assertEqual(row["verified_operations"], 1)
        self.assertEqual(row["operations"], [])

    def test_unsealed_empty_run_requires_review(self):
        path = self.create()
        before = path.read_bytes()
        report = self.inspector.inspect(self.run_id)
        self.assertTrue(report["review_required"])
        self.assertEqual(report["runs"][0]["status"], "unsealed")
        self.assertEqual(report["runs"][0]["unresolved_operations"], 0)
        self.assertFalse((path.parent / "complete.json").exists())
        self.assertEqual(path.read_bytes(), before)

    def test_prepared_run_is_not_attempted_but_still_blocked(self):
        self.create("prepared")
        report = self.inspector.inspect(self.run_id)
        self.assertTrue(report["review_required"])
        self.assertEqual(report["runs"][0]["operations"][0]["action"], "not_attempted")

    def test_uncertain_run_not_retried(self):
        path = self.create("uncertain")
        before = path.read_bytes()
        report = self.inspector.inspect(self.run_id)
        self.assertEqual(report["blocking_entries"], 1)
        self.assertEqual(report["runs"][0]["operations"][0]["action"], "manual_review")
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((path.parent / "complete.json").exists())

    def test_verified_but_unsealed_run_not_adopted(self):
        self.create("verified")
        result = self.inspector.inspect(self.run_id)
        self.assertTrue(result["review_required"])
        self.assertEqual(result["runs"][0]["operations"][0]["action"], "manual_review")

    def test_corrupted_marker_is_invalid(self):
        path = self.create("verified", seal=True)
        (path.parent / "complete.json").write_text("corrupt")
        report = self.inspector.inspect(self.run_id)
        self.assertTrue(report["review_required"])
        self.assertEqual(report["runs"][0]["status"], "invalid")

    def test_invalid_journal_is_reported_without_raw_details(self):
        path = self.create()
        path.write_bytes(b"private-corruption-marker")
        report = self.inspector.inspect(self.run_id)
        self.assertEqual(report["runs"][0]["status"], "invalid")
        self.assertNotIn("private-corruption-marker", str(report))
        self.assertNotIn(str(path), str(report))

    def test_inspection_finds_prior_configuration_runs(self):
        self.create()
        report = CloudRunInspector(self.root, "b" * 64).inspect(self.run_id)
        self.assertTrue(report["review_required"])
        self.assertFalse(report["runs"][0]["configuration_matches"])
        self.assertEqual(report["runs"][0]["configuration_hash"], self.config_hash)

    def test_invalid_or_missing_run_id_rejected(self):
        for value in ("../secret", "a" * 31, "b" * 32):
            with self.subTest(value=value):
                with self.assertRaises(CheckpointError):
                    self.inspector.inspect(value)
        self.assertFalse(self.root.exists())

    def test_malformed_entry_is_redacted_blocker(self):
        path = self.create(seal=True)
        (path.parent.parent / "private-unexpected-entry").mkdir()
        report = self.inspector.inspect()
        self.assertTrue(report["review_required"])
        self.assertEqual(report["blocking_entries"], 1)
        self.assertNotIn("private-unexpected-entry", str(report))

    def test_broken_symlink_store_rejected_without_creation(self):
        self.root.mkdir(mode=0o700)
        path = self.root / "cloud-publications"
        path.symlink_to(self.root / "missing", target_is_directory=True)
        with self.assertRaises(CheckpointError):
            self.inspector.inspect()
        self.assertFalse((self.root / "missing").exists())

    def test_missing_lock_is_not_recreated(self):
        self.create(seal=True)
        lock = self.root / "cloud-publications" / ".lock"
        lock.unlink()
        with self.assertRaises(CheckpointError):
            self.inspector.inspect()
        self.assertFalse(lock.exists())

    def test_filtered_sealed_run_does_not_hide_other_blockers(self):
        self.create(seal=True)
        with CloudRunStore(self.root).session() as store:
            store.create("2" * 32, "b" * 64)
        report = self.inspector.inspect(self.run_id)
        self.assertEqual(len(report["runs"]), 1)
        self.assertEqual(report["runs"][0]["status"], "sealed")
        self.assertTrue(report["review_required"])

    def test_duplicate_run_id_across_configurations_is_ambiguous(self):
        self.create(seal=True)
        with CloudRunStore(self.root).session() as store:
            other = store.create(self.run_id, "b" * 64)
            store.complete(other)
        with self.assertRaises(CheckpointError):
            self.inspector.inspect(self.run_id)
