"""Derived journal constraints and backwards-compatible single-source records."""
from dataclasses import replace
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import unittest

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_journal import (
    CloudMutationIntent, CloudMutationReceipt, CloudPublicationJournal, JournalSource,
)


@unittest.skipUnless(os.name == "posix", "Private journal requires POSIX")
class TestCloudBatchJournal(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "journal.sqlite"
        self.journal = CloudPublicationJournal(self.path, "batch-run", "a" * 64, create=True)
        self.folder("root", "anchor", "Run", "run-folder")
        self.folder("values-op", "run-folder", "values", "values-id", child=True)
        self.folder("merge-op", "run-folder", "merged_outputs", "merge-id", child=True)
        self.folder("long-op", "run-folder", "long_outputs", "long-id", child=True)
        self.sources = tuple(
            JournalSource("onedrive", "source-drive", f"source-{n}", "etag",
                          f"original{n}.xlsx", "b" * 64, 10)
            for n in (1, 2)
        )
        for n, source in enumerate(self.sources):
            intent = CloudMutationIntent(
                f"value-{n}", "file", "drive", "values-id", f"value{n}.xlsx", source,
                "c" * 64, 13, "run-folder", "values",
            )
            self.commit(intent, f"value-file-{n}", source.sha256)
        self.derived = CloudMutationIntent(
            "derived-op", "derived_file", "drive", "merge-id", "merged.xlsx",
            expected_checksum="d" * 64, expected_size=20, folder_parent_id="run-folder",
            folder_name="merged_outputs", sources=self.sources, batch_plan_hash="e" * 64,
            artifact_role="merged",
        )

    def folder(self, operation, parent, name, item, child=False):
        intent = CloudMutationIntent(
            operation, "folder", "drive", parent, name,
            folder_parent_id="anchor" if child else None,
            folder_name="Run" if child else None,
            folder_role="child" if child else "root",
        )
        self.journal.register(intent)
        self.journal.begin(intent)
        self.journal.confirm(CloudMutationReceipt(operation, "drive", parent, name, item))

    def commit(self, intent, item, lineage):
        self.journal.register(intent)
        self.journal.begin(intent)
        self.journal.confirm(CloudMutationReceipt(
            intent.operation_id, intent.drive_id, intent.parent_id, intent.name, item,
            "new-version", intent.expected_checksum, intent.expected_size, lineage,
        ))

    def test_derived_roundtrip_and_legacy_compatibility(self):
        self.commit(self.derived, "published-merge", self.derived.lineage_checksum)
        reopened = CloudPublicationJournal(self.path, "batch-run", "a" * 64)
        records = reopened.records()
        record = next(r for r in records if r.intent.kind == "derived_file")
        self.assertEqual(record.intent, self.derived)
        self.assertEqual(record.receipt.source_checksum, self.derived.lineage_checksum)
        self.assertEqual(record.to_dict()["source_count"], 2)
        self.assertNotIn("original1.xlsx", repr(record.to_dict()))
        self.assertEqual(len([r for r in records if r.intent.kind == "file"]), 2)

    def test_missing_source_refused_before_claim(self):
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(self.derived, sources=self.sources[:1]))
        self.assertEqual(len(self.journal.records()), 6)

    def test_duplicate_source_and_wrong_role_refused(self):
        for intent in (
            replace(self.derived, sources=(self.sources[0], self.sources[0])),
            replace(self.derived, artifact_role="notes"),
            replace(self.derived, source=self.sources[0]),
        ):
            with self.subTest(intent=intent), self.assertRaises(CheckpointError):
                self.journal.register(intent)

    def test_wrong_receipt_lineage_refused(self):
        self.journal.register(self.derived)
        self.journal.begin(self.derived)
        with self.assertRaises(CheckpointError):
            self.journal.confirm(CloudMutationReceipt(
                self.derived.operation_id, "drive", "merge-id", "merged.xlsx", "published",
                "version", "d" * 64, 20, self.sources[0].sha256,
            ))
        self.assertEqual(self.journal.records()[-1].status, "attempting")

    def test_different_plan_or_source_order_refused(self):
        self.commit(self.derived, "published-merge", self.derived.lineage_checksum)
        next_intent = replace(
            self.derived, operation_id="new-long", parent_id="long-id",
            folder_name="long_outputs", name="long.xlsx", artifact_role="long",
        )
        for intent in (
            replace(next_intent, batch_plan_hash="f" * 64),
            replace(next_intent, sources=tuple(reversed(self.sources))),
        ):
            with self.assertRaises(CheckpointError):
                self.journal.register(intent)
        self.commit(next_intent, "published-long", next_intent.lineage_checksum)
