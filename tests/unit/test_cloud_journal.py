"""Run-bound publication intent and crash persistence tests; no cloud access."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_journal import (
    CloudMutationIntent, CloudMutationReceipt, CloudPublicationJournal, JournalSource,
)


@unittest.skipUnless(os.name == "posix", "Private journal requires POSIX")
class TestCloudJournal(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.path = self.directory / "journal.sqlite"
        self.journal = CloudPublicationJournal(self.path, "run-1", "a" * 64, create=True)
        self.root = CloudMutationIntent(
            "root-op", "folder", "drive", "anchor", "run-folder", folder_role="root",
        )
        self.root_receipt = CloudMutationReceipt("root-op", "drive", "anchor", "run-folder", "folder-id")
        self.source = JournalSource("onedrive", "drive", "source-item", "version-1", "source.xlsx", "b" * 64, 10)
        self.file = CloudMutationIntent(
            "file-op", "file", "drive", "folder-id", "output.xlsx", self.source,
            "c" * 64, 12, "anchor", "run-folder",
        )
        self.file_receipt = CloudMutationReceipt(
            "file-op", "drive", "folder-id", "output.xlsx", "new-file", "version-2",
            "c" * 64, 12, "b" * 64,
        )

    def reopen(self):
        return CloudPublicationJournal(self.path, "run-1", "a" * 64)

    def verify_root(self):
        self.journal.register(self.root)
        self.journal.begin(self.root)
        self.journal.confirm(self.root_receipt)

    def test_created_private_and_empty(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.reopen().records(), ())

    def test_no_implicit_create(self):
        missing = self.directory / "unknown.sqlite"
        with self.assertRaises(CheckpointError):
            CloudPublicationJournal(missing, "run-1", "a" * 64)
        self.assertFalse(missing.exists())

    def test_existing_journal_not_overwritten(self):
        self.journal.register(self.root)
        with self.assertRaises(CheckpointError):
            CloudPublicationJournal(self.path, "run-1", "a" * 64, create=True)
        self.assertEqual(self.reopen().records()[0].intent, self.root)

    def test_wrong_context(self):
        for run, checksum in (("other", "a" * 64), ("run-1", "9" * 64)):
            with self.subTest(run=run):
                with self.assertRaises(CheckpointError):
                    CloudPublicationJournal(self.path, run, checksum)

    def test_prepared_persists_and_register_is_idempotent(self):
        self.journal.register(self.root)
        self.reopen().register(self.root)
        self.assertEqual(len(self.reopen().records()), 1)
        self.assertEqual(self.reopen().records()[0].status, "prepared")

    def test_claim_requires_matching_intent(self):
        self.journal.register(self.root)
        with self.assertRaises(CheckpointError):
            self.journal.begin(replace(self.root, name="other"))
        self.assertEqual(self.reopen().records()[0].status, "prepared")

    def test_verified_receipts_persist(self):
        self.verify_root()
        self.journal.register(self.file)
        self.journal.begin(self.file)
        self.journal.confirm(self.file_receipt)
        records = {r.intent.operation_id: r for r in self.reopen().records()}
        self.assertEqual(records["file-op"].receipt, self.file_receipt)
        self.assertEqual(records["file-op"].status, "verified")

    def test_uncertain_blocks_new_mutations_after_reopen(self):
        self.journal.register(self.root)
        self.journal.begin(self.root)
        self.journal.mark_uncertain(self.root.operation_id)
        reopened = self.reopen()
        with self.assertRaises(CheckpointError):
            reopened.register(replace(self.root, operation_id="root-2"))
        with self.assertRaises(CheckpointError):
            reopened.begin(self.root)
        with self.assertRaises(CheckpointError):
            reopened.confirm(self.root_receipt)

    def test_verified_cannot_be_downgraded_or_replayed(self):
        self.verify_root()
        for call in (
            lambda: self.journal.begin(self.root),
            lambda: self.journal.mark_uncertain("root-op"),
            lambda: self.journal.confirm(self.root_receipt),
        ):
            with self.assertRaises(CheckpointError):
                call()
        self.assertEqual(self.reopen().records()[0].status, "verified")

    def test_file_needs_verified_folder(self):
        self.journal.register(self.root)
        with self.assertRaises(CheckpointError):
            self.journal.register(self.file)

    def test_wrong_folder_ancestry(self):
        self.verify_root()
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(self.file, folder_parent_id="other"))

    def test_only_one_run_root(self):
        self.verify_root()
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(self.root, operation_id="other", name="other-run"))

    def test_duplicate_casefold_target(self):
        self.verify_root()
        self.journal.register(self.file)
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(self.file, operation_id="other", name="OUTPUT.xlsx"))

    def test_receipt_mismatch_remains_attempting(self):
        self.verify_root()
        self.journal.register(self.file)
        self.journal.begin(self.file)
        for receipt in (
            replace(self.file_receipt, sha256="0" * 64),
            replace(self.file_receipt, size_bytes=999),
            replace(self.file_receipt, parent_id="other"),
            replace(self.file_receipt, item_id=self.source.item_id),
        ):
            with self.subTest(receipt=receipt):
                with self.assertRaises(CheckpointError):
                    self.journal.confirm(receipt)
        self.assertEqual(self.reopen().records()[-1].status, "attempting")

    def test_reused_remote_receipt_identity_rejected(self):
        self.verify_root()
        self.journal.register(self.file)
        self.journal.begin(self.file)
        self.journal.confirm(self.file_receipt)
        other = replace(self.file, operation_id="other", name="another.xlsx")
        self.journal.register(other)
        self.journal.begin(other)
        with self.assertRaises(CheckpointError):
            self.journal.confirm(replace(self.file_receipt, operation_id="other", name="another.xlsx"))

    def test_corrupted_record_detected(self):
        self.verify_root()
        with sqlite3.connect(self.path) as connection:
            connection.execute("UPDATE operations SET body='{}'")
        with self.assertRaises(CheckpointError):
            self.reopen()

    def test_permission_change_refused(self):
        self.path.chmod(0o644)
        with self.assertRaises(CheckpointError):
            self.reopen()

    def test_shared_parent_refused(self):
        self.directory.chmod(0o755)
        with self.assertRaises(CheckpointError):
            self.reopen()

    def test_journal_symlink_refused(self):
        link = self.directory / "link"
        link.symlink_to(self.path)
        with self.assertRaises(CheckpointError):
            CloudPublicationJournal(link, "run-1", "a" * 64)

    def test_journal_hardlink_refused(self):
        os.link(self.path, self.directory / "link")
        with self.assertRaises(CheckpointError):
            self.reopen()

    def test_concurrent_claim_only_one_winner(self):
        self.journal.register(self.root)
        def claim(_):
            try:
                self.reopen().begin(self.root)
                return True
            except CheckpointError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(claim, range(2))), 1)
        self.assertEqual(self.reopen().records()[0].status, "attempting")

    def test_abrupt_process_exit_after_claim(self):
        self.journal.register(self.root)
        script = """
import os, sys
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
j = CloudPublicationJournal(sys.argv[1], "run-1", "a" * 64)
j.begin(j.records()[0].intent)
os._exit(7)
"""
        process = subprocess.run([sys.executable, "-c", script, str(self.path)], capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 7, process.stderr.decode(errors="replace"))
        reopened = self.reopen()
        self.assertEqual(reopened.records()[0].status, "attempting")
        with self.assertRaises(CheckpointError):
            reopened.begin(self.root)

    def test_report_does_not_disclose_remote_identifiers(self):
        self.verify_root()
        self.journal.register(self.file)
        record = self.reopen().records()[-1]
        for secret in ("source-item", "source.xlsx", "output.xlsx", "version-1", "folder-id"):
            self.assertNotIn(secret, str(record.to_dict()))
            self.assertNotIn(secret, repr(record))
