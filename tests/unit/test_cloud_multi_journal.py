"""Durable complete-run expectations and worksheet-scoped lineage."""
from copy import deepcopy
from dataclasses import asdict, replace
import os
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.cloud_journal import (
    CloudMutationIntent, CloudMutationReceipt, CloudPublicationJournal, JournalSource, DERIVED_TARGETS,
)
from exceltrust.orchestration.cloud_multi_manifest import expected_targets
from exceltrust.orchestration.cloud_run_store import CloudRunStore


def manifest():
    sources = [JournalSource("onedrive", "source-drive", f"source-{n}", "v1",
                             f"source{n}.xlsx", "a"*64, 100) for n in (1, 2)]
    return {
        "version": 1, "batch_plan_hash": "b"*64,
        "drive_id": "destination-drive", "anchor_id": "anchor", "root_name": "Run",
        "values": [{"source": asdict(s), "filename": s.name, "sha256": "c"*64, "size_bytes": 99}
                   for s in sources],
        "worksheets": [
            {"worksheet_id": wid, "sources": [
                {"source_file": s.name, "source_sheet": "Data", "header_row": 1, "rows": 2}
                for s in subset
            ], "rows": 2*len(subset), "columns": 5, "rule_gate": "not_configured", "rule_checks": [],
             "artifacts": [{"role": role, "sha256": "d"*64, "size_bytes": 123}
                           for role in DERIVED_TARGETS if role != "long" or wid == "orders"]}
            for wid, subset in (("orders", sources), ("returns", sources[1:]))
        ],
    }


@skipUnless(os.name == "posix", "Private journal requires POSIX")
class TestCloudMultiJournal(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "private"
        self.root.mkdir(mode=0o700)
        self.manifest = manifest()
        self.targets = expected_targets(self.manifest)
        self.store = CloudRunStore(self.root)
        self.session = self.store.session()
        self.session.__enter__()
        self.addCleanup(self.session.__exit__, None, None, None)
        self.journal = self.store.create("1"*32, "2"*64, multi_manifest=self.manifest)
        self.ids = {}
        self.count = 0

    def intent(self, path):
        parent = self.ids.get(path[:-1])
        parent_parent = self.ids.get(path[:-2])
        if not path:
            parent, parent_parent, folder_name = "anchor", None, None
        elif len(path) == 1:
            parent, parent_parent, folder_name = self.ids[()], "anchor", "Run"
        else:
            folder_name = path[-2]
        return CloudMutationIntent(
            f"op-{self.count+1}", drive_id="destination-drive", parent_id=parent,
            folder_parent_id=parent_parent, folder_name=folder_name, **self.targets[path],
        )

    def commit(self, path):
        intent = self.intent(path)
        self.journal.register(intent)
        self.journal.begin(intent)
        self.count += 1
        item = f"item-{self.count}"
        fields = {} if intent.kind == "folder" else {
            "etag": "verified", "sha256": intent.expected_checksum, "size_bytes": intent.expected_size,
            "source_checksum": intent.lineage_checksum,
        }
        self.journal.confirm(CloudMutationReceipt(
            intent.operation_id, intent.drive_id, intent.parent_id, intent.name, item, **fields,
        ))
        self.ids[path] = item
        return intent

    def prefix(self):
        for path, target in self.targets.items():
            if target["kind"] in {"folder", "file"}:
                self.commit(path)

    def test_complete_and_reopen(self):
        self.prefix()
        for path, target in self.targets.items():
            if target["kind"] == "derived_file":
                self.commit(path)
        self.store.complete(self.journal)
        reopened = CloudPublicationJournal(self.journal.path, "1"*32, "2"*64)
        self.assertEqual(len(reopened.completion_records()), 20)
        summary = reopened.multi_batch_summary()
        self.assertEqual(summary["missing_operations"], 0)
        self.assertEqual([s["source_count"] for s in summary["worksheets"]], [2, 1])
        self.assertEqual([len(s["verified_artifact_roles"]) for s in summary["worksheets"]], [7, 6])
        self.assertNotIn("source1.xlsx", repr(summary))

    def test_verified_partial_run_cannot_seal(self):
        self.prefix()
        self.assertTrue(all(record.status == "verified" for record in self.journal.records()))
        with self.assertRaises(CheckpointError):
            self.store.complete(self.journal)
        self.assertFalse((self.journal.path.parent / "complete.json").exists())
        self.assertEqual(self.journal.multi_batch_summary()["missing_operations"], 13)

    def test_unplanned_folder_refused(self):
        self.commit(())
        intent = self.intent(("values",))
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(intent, name="unexpected"))
        self.assertEqual(len(self.journal.records()), 1)

    def test_wrong_root_refused(self):
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(self.intent(()), name="Other"))

    def test_wrong_subset_and_checksum_refused(self):
        self.prefix()
        intent = self.intent(("worksheets", "returns", "returns__merged.xlsx"))
        orders = self.intent(("worksheets", "orders", "orders__merged.xlsx"))
        for invalid in (
            replace(intent, sources=orders.sources),
            replace(intent, expected_checksum="e"*64),
            replace(intent, batch_plan_hash="e"*64),
            replace(intent, worksheet_id="orders"),
            replace(intent, expected_size=124),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(CheckpointError):
                self.journal.register(invalid)

    def test_derived_before_all_values_refused(self):
        for path, target in self.targets.items():
            if target["kind"] == "folder":
                self.commit(path)
        with self.assertRaises(CheckpointError):
            self.journal.register(self.intent(("worksheets", "orders", "orders__merged.xlsx")))

    def test_wrong_parent_tree_refused(self):
        self.commit(())
        self.commit(("values",))
        planned = self.intent(("worksheets",))
        invalid = replace(planned, parent_id=self.ids[("values",)], folder_parent_id=self.ids[()],
                          folder_name="values")
        with self.assertRaises(CheckpointError):
            self.journal.register(invalid)

    def test_same_role_is_distinct_by_worksheet(self):
        self.prefix()
        one = self.commit(("worksheets", "orders", "orders__merged.xlsx"))
        two = self.commit(("worksheets", "returns", "returns__merged.xlsx"))
        self.assertNotEqual(one.lineage_checksum, two.lineage_checksum)
        self.assertEqual(len(two.contributing_sources), 1)
        with self.assertRaises(CheckpointError):
            self.journal.register(replace(two, operation_id="another-op"))

    def test_wrong_lineage_receipt_cannot_confirm(self):
        self.prefix()
        intent = self.intent(("worksheets", "returns", "returns__merged.xlsx"))
        self.journal.register(intent)
        self.journal.begin(intent)
        with self.assertRaises(CheckpointError):
            self.journal.confirm(CloudMutationReceipt(
                intent.operation_id, intent.drive_id, intent.parent_id, intent.name, "remote-file",
                "etag", intent.expected_checksum, intent.expected_size, "f"*64,
            ))
        self.assertEqual(self.journal.records()[-1].status, "attempting")

    def test_manifest_copied_not_mutable(self):
        self.manifest["root_name"] = "Changed after create"
        self.commit(())
        self.assertEqual(self.journal.records()[0].intent.name, "Run")

    def test_invalid_plan_manifests(self):
        variants = []
        for mutation in (
            lambda m: m["worksheets"][0]["artifacts"].pop(0),
            lambda m: m["worksheets"][0]["sources"].reverse(),
            lambda m: m["worksheets"][1].update(worksheet_id="orders"),
            lambda m: m["worksheets"][0].update(rows=999),
            lambda m: m["worksheets"][0].update(rule_gate="rejected"),
        ):
            changed = deepcopy(self.manifest)
            mutation(changed)
            variants.append(changed)
        for changed in variants:
            with self.subTest(changed=changed), self.assertRaises(CheckpointError):
                expected_targets(changed)

    def test_persisted_context_corruption_refused(self):
        self.commit(())
        with sqlite3.connect(self.journal.path) as db:
            body = db.execute("SELECT body FROM context WHERE id=1").fetchone()[0]
            payload = json.loads(body)
            payload["multi_manifest"]["root_name"] = "Changed"
            db.execute("UPDATE context SET body=? WHERE id=1", (json.dumps(payload),))
        with self.assertRaises(CheckpointError):
            CloudPublicationJournal(self.journal.path, "1"*32, "2"*64)
