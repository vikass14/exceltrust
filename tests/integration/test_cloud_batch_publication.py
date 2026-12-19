"""Real XLSX transforms, private staging and durable journal; fake remote connector."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.exceptions import CheckpointError, PipelineError
from exceltrust.models import FileMetadata
from exceltrust.orchestration.cloud_batch_execution import CloudBatchPublicationExecutor, ARTIFACT_FOLDERS
from exceltrust.orchestration.cloud_batch_plan import CloudBatchPlan
from exceltrust.orchestration.cloud_inspection import CloudRunInspector
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
from exceltrust.orchestration.cloud_recovery import CloudRecoveryInspector
from exceltrust.connectors.remote_verification import RemoteVerificationEvidence


def workbook_bytes(*, alternative=False, formula=False, sheet_name="Data"):
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name
    sheet.append(["Identifier" if alternative else "ID", "Score", "Flag"])
    sheet.append(["001", 10, False])
    sheet.append(["002", "=1+1" if formula else 0, True])
    notes = book.create_sheet("Notes")
    notes.append(["Synthetic notes"])
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


class OfflineConnector:
    output_drive_id = "destination-drive"
    output_parent_id = "destination-anchor"

    def __init__(self, config):
        self.config = config
        self.sources = []
        self.originals = {}
        self.folders = {}
        self.uploaded = {}
        self.operations = []
        self.closed = False
        self.changed = set()
        self.fail_role = None
        self.change_on_role = None
        self.wrong_receipt_role = None
        self.close_failure = False

    def add(self, name, content):
        item = f"source-{len(self.sources) + 1}"
        self.sources.append(FileMetadata(
            name=name, extension=".xlsx", size_bytes=len(content), source_type=self.config.source.type,
            remote_item_id=item, drive_id="source-drive", etag="version-1",
        ))
        self.originals[item] = content

    def connect(self):
        pass

    def close(self):
        self.closed = True
        if self.close_failure:
            raise OSError("Sensitive simulated close failure")

    def list_files(self):
        return self.sources

    def verify_source(self, source):
        return source.remote_item_id not in self.changed

    def download(self, source, path):
        data = self.originals[source.remote_item_id]
        Path(path).write_bytes(data)
        source.sha256 = sha256(data).hexdigest()

    def journal(self):
        root = Path(self.config.orchestration.working_directory)
        paths = list(root.glob("cloud-publications/*/*/journal.sqlite"))
        assert len(paths) == 1
        path = paths[0]
        return CloudPublicationJournal(path, path.parent.name, path.parent.parent.name)

    def claimed(self, name, parent, kind):
        records = [r for r in self.journal().records() if r.status == "attempting"]
        assert len(records) == 1
        intent = records[0].intent
        assert intent.kind == kind and intent.name == name and intent.parent_id == parent
        return intent

    def create_named_output_folder(self, name):
        return self.create_output_subfolder(self.output_parent_id, name)

    def create_output_subfolder(self, parent_id, name):
        self.claimed(name, parent_id, "folder")
        identity = f"folder-{len(self.folders) + 1}"
        self.folders[identity] = RemoteFolderIdentity(self.output_drive_id, identity, parent_id, name)
        self.operations.append(("folder", name))
        return identity

    def verify_output_folder(self, folder_id):
        return self.folders[folder_id]

    def upload(self, local_path, folder_id, filename, *, expected_checksum):
        data = Path(local_path).read_bytes()
        assert sha256(data).hexdigest() == expected_checksum
        assert filename not in self.uploaded
        kind = "derived_file" if filename in {v[1] for v in ARTIFACT_FOLDERS.values()} else "file"
        intent = self.claimed(filename, folder_id, kind)
        if kind == "derived_file":
            assert len(intent.sources) == len(self.sources)
            assert intent.source is None
        self.uploaded[filename] = (folder_id, data)
        self.operations.append(("upload", filename))
        if filename == self.change_on_role:
            self.changed.add(self.sources[-1].remote_item_id)
        if filename == self.fail_role:
            raise TimeoutError("Sensitive synthetic uncertain upload")
        return FileMetadata(
            name=filename, extension=".xlsx", size_bytes=len(data),
            sha256="a" * 64 if filename == self.wrong_receipt_role else expected_checksum,
            source_type=self.config.source.type, drive_id=self.output_drive_id,
            remote_item_id=f"output-{len(self.uploaded)}", etag="verified-version",
        )


@unittest.skipUnless(os.name == "posix", "Cloud publication requires POSIX")
class TestCloudBatchPublication(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "private"
        self.root.mkdir(mode=0o700)
        self.config = PipelineConfig.model_validate({
            "source": {"type": "onedrive", "drive_id": "source-drive",
                       "folder_item_id": "source-anchor", "extensions": [".xlsx"], "recursive": False},
            "destination": {"type": "onedrive", "use_source_folder": False, "drive_id": "destination-drive",
                            "folder_item_id": "destination-anchor", "timestamped_folder": True,
                            "overwrite": False, "filename_suffix": "_values_only", "folder_prefix": "BATCH"},
            "processing": {"engine": "openpyxl", "values_only": True, "recalculate_formulas": False,
                           "allow_cached_formula_values": True, "max_workers": 1},
            "orchestration": {"working_directory": str(self.root), "skip_duplicate_content": False},
        })
        # Only authentication/network preflight is bypassed; configuration
        # models and all other local execution safeguards are real.
        preflight = patch("exceltrust.orchestration.connector_runtime.ConnectorRuntime.validate_configuration")
        preflight.start()
        self.addCleanup(preflight.stop)
        self.connector = OfflineConnector(self.config)
        self.connector.add("first.xlsx", workbook_bytes())
        self.connector.add("second.xlsx", workbook_bytes())
        self.plan = CloudBatchPlan(
            sheet_name="Data", duplicate_key_columns=["ID"], long_id_columns=["ID"],
            long_value_columns=["Score", "Flag"], notes_sheets=["Notes"], require_notes=True,
        )

    def execute(self, plan=None, *, confirm=True):
        executor = CloudBatchPublicationExecutor(self.config, connector_factory=lambda config: self.connector)
        return executor.run(plan or self.plan, confirm_publication=confirm)

    def test_success_all_outputs_and_lineage(self):
        originals = deepcopy(self.connector.originals)
        result = self.execute()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["published_values_files"], 2)
        self.assertEqual(result["published_derived_files"], 7)
        self.assertEqual(len(self.connector.folders), 7)
        self.assertTrue(result["workspace_cleanup_verified"])
        self.assertTrue(self.connector.closed)
        self.assertEqual(self.connector.originals, originals)
        self.assertEqual(set(self.connector.uploaded),
                         {"first_values_only.xlsx", "second_values_only.xlsx",
                          *(v[1] for v in ARTIFACT_FOLDERS.values())})
        for role, (folder, filename) in ARTIFACT_FOLDERS.items():
            parent, data = self.connector.uploaded[filename]
            self.assertEqual(self.connector.folders[parent].name, folder)
            with BytesIO(data) as stream:
                book = load_workbook(stream, read_only=True, data_only=False)
                try:
                    self.assertFalse(any(cell.data_type == "f" for sheet in book for row in sheet for cell in row))
                    if role == "merged":
                        self.assertEqual(book["merged"].max_row, 5)
                    if role == "long":
                        self.assertEqual(book["long"].max_row, 9)
                finally:
                    book.close()
        journal = self.connector.journal()
        self.assertEqual(len(journal.records()), 16)
        for record in journal.records():
            if record.intent.kind == "derived_file":
                self.assertEqual(len(record.intent.sources), 2)
                self.assertEqual(record.intent.batch_plan_hash, self.plan.fingerprint())
                self.assertEqual(record.receipt.source_checksum, record.intent.lineage_checksum)
                self.assertEqual(record.receipt.sha256, sha256(self.connector.uploaded[record.intent.name][1]).hexdigest())
        self.assertFalse(CloudRunInspector(self.root, self.config.configuration_hash()).inspect()["review_required"])
        self.assertFalse(list(self.root.glob("run_*")))

    def test_confirmation_required(self):
        with self.assertRaises(PipelineError):
            self.execute(confirm=False)
        self.assertFalse(self.connector.operations)

    def test_rejected_input_no_remote_writes(self):
        content = workbook_bytes(formula=True)
        self.connector.originals["source-2"] = content
        self.connector.sources[1].size_bytes = len(content)
        result = self.execute()
        self.assertFalse(result["passed"], result)
        self.assertFalse(result["reconciliation_required"])
        self.assertFalse(self.connector.operations)

    def test_missing_selected_sheet_no_writes(self):
        result = self.execute(self.plan.model_copy(update={"sheet_name": "Missing"}))
        self.assertFalse(result["passed"])
        self.assertFalse(self.connector.operations)
        self.assertFalse(list(self.root.glob("run_*")))

    def test_batch_limit_no_writes(self):
        result = self.execute(self.plan.model_copy(update={"max_sources": 1}))
        self.assertFalse(result["passed"])
        self.assertFalse(self.connector.operations)

    def test_output_budget_no_writes(self):
        result = self.execute(self.plan.model_copy(update={"max_cells_per_stage": 10}))
        self.assertFalse(result["passed"])
        self.assertFalse(self.connector.operations)

    def test_harmonisation(self):
        content = workbook_bytes(alternative=True)
        self.connector.originals["source-2"] = content
        self.connector.sources[1].size_bytes = len(content)
        payload = self.plan.model_dump()
        payload["harmonisation"] = {
            "canonical_columns": ["ID", "Score", "Flag"], "required_columns": ["ID"],
            "source_mappings": {"second.xlsx": {"Identifier": "ID"}},
        }
        result = self.execute(CloudBatchPlan.model_validate(payload))
        self.assertTrue(result["passed"], result)

    def test_uncertain_derived_upload_blocks_future_writes(self):
        self.connector.fail_role = "duplicates.xlsx"
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertTrue(result["reconciliation_required"])
        self.assertTrue(result["workspace_cleanup_verified"])
        self.assertEqual(set(self.connector.uploaded),
                         {"first_values_only.xlsx", "second_values_only.xlsx", "merged.xlsx", "duplicates.xlsx"})
        self.assertEqual(sum(r.status == "uncertain" for r in self.connector.journal().records()), 1)
        self.assertTrue(CloudRunInspector(self.root, self.config.configuration_hash()).inspect()["review_required"])
        operations = list(self.connector.operations)
        self.assertFalse(self.execute()["passed"])
        self.assertEqual(operations, self.connector.operations)

    def test_second_original_changes_after_derived_upload(self):
        self.connector.change_on_role = "merged.xlsx"
        result = self.execute()
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["published_derived_files"], 0)
        self.assertNotIn("duplicates.xlsx", self.connector.uploaded)

    def test_wrong_derived_receipt(self):
        self.connector.wrong_receipt_role = "merged.xlsx"
        result = self.execute()
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["published_derived_files"], 0)

    def test_connector_close_failure_prevents_seal(self):
        self.connector.close_failure = True
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["published_derived_files"], 7)
        self.assertFalse((self.connector.journal().path.parent / "complete.json").exists())

    def test_all_sources_required_for_recovery(self):
        result = self.execute()
        self.assertTrue(result["passed"], result)
        journal = self.connector.journal()
        derived = [record for record in journal.records() if record.intent.kind == "derived_file"]
        seen = []
        def source_probe(source):
            seen.append(source.item_id)
            return source.item_id != "source-2"
        decisions = CloudRecoveryInspector(journal).assess(
            verify_source=source_probe,
            verify_file=lambda expected: RemoteVerificationEvidence(
                expected, expected.sha256, expected.size_bytes, True
            ),
        )
        self.assertTrue(all(d.action == "manual_review" for d in decisions if d.kind == "derived_file"))
        self.assertIn("source-2", seen)
        self.assertEqual(len(derived), 7)
        decisions = CloudRecoveryInspector(journal).assess(
            verify_source=lambda source: True,
            verify_file=lambda expected: RemoteVerificationEvidence(
                expected, expected.sha256, expected.size_bytes, True
            ),
        )
        self.assertTrue(all(d.action == "skip" for d in decisions if d.kind == "derived_file"))

    def test_journal_refuses_incomplete_or_conflicting_lineage(self):
        result = self.execute()
        self.assertTrue(result["passed"], result)
        journal = self.connector.journal()
        intent = next(r.intent for r in journal.records() if r.intent.kind == "derived_file")
        for altered in (
            replace(intent, operation_id="new-intent", sources=intent.sources[:1]),
            replace(intent, operation_id="new-intent", batch_plan_hash="f" * 64),
            replace(intent, operation_id="new-intent", sources=(*intent.sources, intent.sources[0])),
        ):
            with self.assertRaises(CheckpointError):
                journal.register(altered)
        self.assertEqual(len(journal.records()), 16)
