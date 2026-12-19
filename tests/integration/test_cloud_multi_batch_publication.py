"""Synthetic cloud connector exercises real staging, publication and journal."""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.exceptions import PipelineError
from exceltrust.models import FileMetadata
from exceltrust.orchestration.cloud_inspection import CloudRunInspector
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
from exceltrust.orchestration.cloud_multi_batch_execution import CloudMultiBatchPublicationExecutor
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan


def workbook_bytes(second=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "Sales" if second else "Orders"
    if second:
        sheet.append(["Title"])
    sheet.append(["Order Number" if second else "ID", "January", "February"])
    sheet.append(["001", 10, 12])
    sheet.append(["002" if second else "003", 20, 22])
    returns = book.create_sheet("Returns")
    returns.append(["ReturnID", "Amount"])
    returns.append(["R001", 5])
    notes = book.create_sheet("Notes")
    notes.append(["Synthetic"])
    with BytesIO() as stream:
        book.save(stream)
        content = stream.getvalue()
    book.close()
    return content


class OfflineMultiConnector:
    output_drive_id = "destination-drive"
    output_parent_id = "destination-anchor"

    def __init__(self, config):
        self.config = config
        self.originals = {}
        self.sources = []
        self.folders = {}
        self.uploaded = {}
        self.operations = []
        self.fail_upload = None
        self.bad_receipt = None
        self.source_changes = None
        self.changed = False
        self.close_failure = False
        self.closed = False
        for n, name in enumerate(("first.xlsx", "second.xlsx")):
            identity = f"source-{n}"
            data = workbook_bytes(bool(n))
            self.originals[identity] = data
            self.sources.append(FileMetadata(
                name=name, extension=".xlsx", size_bytes=len(data), source_type=config.source.type,
                remote_item_id=identity, drive_id="source-drive", etag="original-version",
            ))

    def connect(self): pass

    def close(self):
        self.closed = True
        if self.close_failure:
            raise OSError("Synthetic connector close failure")

    def list_files(self): return self.sources

    def verify_source(self, source):
        return not (self.changed and source.remote_item_id == "source-1")

    def download(self, source, path):
        data = self.originals[source.remote_item_id]
        Path(path).write_bytes(data)
        source.sha256 = sha256(data).hexdigest()

    def journal(self):
        path, = Path(self.config.orchestration.working_directory).glob("cloud-publications/*/*/journal.sqlite")
        return CloudPublicationJournal(path, path.parent.name, path.parent.parent.name)

    def claimed(self, name, parent, kind):
        journal = self.journal()
        attempted = [r for r in journal.records() if r.status == "attempting"]
        assert len(attempted) == 1
        intent = attempted[0].intent
        assert (intent.name, intent.parent_id, intent.kind) == (name, parent, kind)
        # Every remote mutation must have an already-durable full manifest.
        assert journal.multi_batch_summary()["expected_operations"] == 20
        return intent

    def create_named_output_folder(self, name):
        return self.create_output_subfolder(self.output_parent_id, name)

    def create_output_subfolder(self, parent_id, name):
        self.claimed(name, parent_id, "folder")
        identity = f"folder-{len(self.folders)+1}"
        self.folders[identity] = RemoteFolderIdentity(self.output_drive_id, identity, parent_id, name)
        self.operations.append(("folder", name))
        return identity

    def verify_output_folder(self, folder_id):
        return self.folders[folder_id]

    def upload(self, local_path, folder_id, filename, *, expected_checksum):
        data = Path(local_path).read_bytes()
        assert sha256(data).hexdigest() == expected_checksum
        kind = "file" if self.folders[folder_id].name == "values" else "derived_file"
        intent = self.claimed(filename, folder_id, kind)
        if kind == "derived_file":
            assert intent.worksheet_id == self.folders[folder_id].name
        key = (folder_id, filename)
        assert key not in self.uploaded
        self.uploaded[key] = data
        self.operations.append(("upload", filename))
        if filename == self.source_changes:
            self.changed = True
        if filename == self.fail_upload:
            raise TimeoutError("Synthetic lost response after upload")
        return FileMetadata(
            name=filename, extension=".xlsx", size_bytes=len(data),
            sha256="f"*64 if filename == self.bad_receipt else expected_checksum,
            source_type=self.config.source.type, drive_id=self.output_drive_id,
            remote_item_id=f"output-{len(self.uploaded)}", etag="verified-version",
        )


@skipUnless(os.name == "posix", "Private cloud journal requires POSIX")
class TestCloudMultiBatchPublication(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "private"
        self.root.mkdir(mode=0o700)
        self.config = PipelineConfig.model_validate({
            "source": {"type": "onedrive", "drive_id": "source-drive", "folder_item_id": "source-anchor",
                       "extensions": [".xlsx"], "recursive": False},
            "destination": {"type": "onedrive", "drive_id": "destination-drive",
                            "folder_item_id": "destination-anchor", "timestamped_folder": True,
                            "use_source_folder": False, "overwrite": False},
            "processing": {"engine": "openpyxl", "values_only": True, "recalculate_formulas": False,
                           "allow_cached_formula_values": True, "max_workers": 1},
            "orchestration": {"working_directory": str(self.root), "skip_duplicate_content": False},
        })
        preflight = patch("exceltrust.orchestration.connector_runtime.ConnectorRuntime.validate_configuration")
        preflight.start()
        self.addCleanup(preflight.stop)
        self.connector = OfflineMultiConnector(self.config)
        self.payload = {"worksheets": [
            {"worksheet_id": "orders", "sheet_name": "Orders",
             "source_layouts": {"second.xlsx": {"sheet_name": "Sales", "header_row": 2}},
             "harmonisation": {"canonical_columns": ["ID", "January", "February"],
                              "required_columns": ["ID", "January", "February"],
                              "source_mappings": {"second.xlsx": {"Order Number": "ID"}}},
             "duplicate_key_columns": ["ID"], "long_id_columns": ["ID"],
             "long_value_columns": ["January", "February"], "notes_sheets": ["Notes"],
             "validation_rules": {"rules": [{"name": "positive", "type": "range",
                                           "column": "January", "minimum": 0, "maximum": 100}]}},
            {"worksheet_id": "returns", "sheet_name": "Returns", "include_sources": ["second.xlsx"]},
        ]}

    def execute(self, confirm=True):
        originals = deepcopy(self.connector.originals)
        result = CloudMultiBatchPublicationExecutor(
            self.config, connector_factory=lambda config: self.connector
        ).run(MultiWorksheetPlan.model_validate(self.payload), confirm_publication=confirm)
        self.assertEqual(self.connector.originals, originals)
        return result

    def approved_cloud_rehearsal(self):
        from exceltrust.orchestration.assessment_evidence import AssessmentEvidence, approve_evidence
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        result = WorkbookCompatibilityAssessor(
            self.config, connector_factory=lambda config: self.connector
        ).run(MultiWorksheetPlan.model_validate(self.payload), rehearse=True, capture_approval_evidence=True)
        self.assertTrue(result["passed"], result)
        self.assertFalse(self.connector.operations)
        self.assertFalse((self.root / "cloud-publications").exists())
        evidence = AssessmentEvidence.model_validate(result["approval_evidence"])
        return approve_evidence(evidence, expected_sha256=evidence.fingerprint(), confirm=True)

    def run_approved_cloud(self, approval):
        return CloudMultiBatchPublicationExecutor(
            self.config, connector_factory=lambda config: self.connector
        ).run(MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True, approval=approval)

    def test_acceptance_approved_cloud_inspection_is_read_only(self):
        approval = self.approved_cloud_rehearsal()
        result = self.run_approved_cloud(approval)
        self.assertTrue(result["passed"], result)
        statuses = dict(self.connector.uploaded)
        operations = list(self.connector.operations)
        report = CloudRunInspector(self.root, self.config.configuration_hash()).inspect(result["run_id"])
        self.assertFalse(report["review_required"])
        run = report["runs"][0]
        self.assertEqual(run["status"], "sealed")
        self.assertEqual(run["multi_batch"]["approval"], approval.reference())
        self.assertEqual(run["verified_operations"], 20)
        self.assertTrue(all(operation["action"] == "recorded_verified" for operation in run["operations"]))
        self.assertEqual(self.connector.operations, operations)
        self.assertEqual(self.connector.uploaded, statuses)

    def test_acceptance_approved_cloud_interruption_requires_manual_review(self):
        approval = self.approved_cloud_rehearsal()
        self.connector.fail_upload = "returns__merged.xlsx"
        result = self.run_approved_cloud(approval)
        self.assertFalse(result["passed"])
        self.assertTrue(result["approval_verified"])
        before = list(self.connector.operations)
        inspection = CloudRunInspector(self.root, self.config.configuration_hash()).inspect(result["run_id"])
        self.assertTrue(inspection["review_required"])
        self.assertEqual(inspection["runs"][0]["status"], "unsealed")
        self.assertGreater(inspection["runs"][0]["unresolved_operations"], 0)
        self.assertEqual(inspection["runs"][0]["multi_batch"]["approval"], approval.reference())
        self.assertFalse(self.run_approved_cloud(approval)["passed"])
        self.assertEqual(self.connector.operations, before)

    def test_approval_cloud_success_and_durable_reference(self):
        approval = self.approved_cloud_rehearsal()
        result = self.run_approved_cloud(approval)
        self.assertTrue(result["passed"], result)
        self.assertTrue(result["approval_verified"])
        self.assertEqual(result["multi_batch"]["approval"], approval.reference())
        journal = self.connector.journal()
        self.assertEqual(journal.multi_batch_summary()["approval"], approval.reference())

    def test_approval_cloud_changed_etag_refused_before_mutations(self):
        approval = self.approved_cloud_rehearsal()
        self.connector.sources[0].etag = "new-version"
        result = self.run_approved_cloud(approval)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "approval_verification")
        self.assertFalse(self.connector.operations)

    def test_approval_cloud_changed_destination_refused_before_mutations(self):
        approval = self.approved_cloud_rehearsal()
        self.connector.output_parent_id = "other-anchor"
        result = self.run_approved_cloud(approval)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "approval_verification")
        self.assertFalse(self.connector.operations)

    def test_approval_cloud_source_set_changes_after_staging(self):
        approval = self.approved_cloud_rehearsal()
        first = deepcopy(self.connector.sources)
        changed = deepcopy(self.connector.sources)
        changed[0].etag = "new-after-stage"
        with patch.object(self.connector, "list_files", side_effect=[first, changed]):
            result = self.run_approved_cloud(approval)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "approval_verification")
        self.assertFalse(self.connector.operations)

    def test_approval_cloud_close_failure_has_no_evidence(self):
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        self.connector.close_failure = True
        result = WorkbookCompatibilityAssessor(
            self.config, connector_factory=lambda config: self.connector
        ).run(MultiWorksheetPlan.model_validate(self.payload), rehearse=True, capture_approval_evidence=True)
        self.assertFalse(result["passed"])
        self.assertNotIn("approval_evidence", result)
        self.assertFalse(self.connector.operations)

    def test_compatibility_rehearsal_cloud_no_mutations(self):
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        originals = deepcopy(self.connector.originals)
        result = WorkbookCompatibilityAssessor(
            self.config, connector_factory=lambda config: self.connector
        ).run(MultiWorksheetPlan.model_validate(self.payload), rehearse=True)
        self.assertTrue(result["passed"], result)
        self.assertTrue(result["staging_verified"])
        self.assertTrue(result["original_sources_verified"])
        self.assertEqual(self.connector.operations, [])
        self.assertEqual(self.connector.originals, originals)
        self.assertTrue(self.connector.closed)
        self.assertFalse((self.root / "cloud-publications").exists())

    def test_compatibility_cloud_changed_version_refused(self):
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        download = self.connector.download

        def changed(source, path):
            download(source, path)
            source.etag = "different-version"

        with patch.object(self.connector, "download", side_effect=changed):
            result = WorkbookCompatibilityAssessor(
                self.config, connector_factory=lambda config: self.connector
            ).run(MultiWorksheetPlan.model_validate(self.payload))
        self.assertFalse(result["passed"])
        self.assertEqual(self.connector.operations, [])
        self.assertTrue(self.connector.closed)

    def test_compatibility_cloud_close_failure(self):
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        self.connector.close_failure = True
        result = WorkbookCompatibilityAssessor(
            self.config, connector_factory=lambda config: self.connector
        ).run(MultiWorksheetPlan.model_validate(self.payload))
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "connector_close")
        self.assertEqual(self.connector.operations, [])

    def test_advanced_layout_is_sealed_in_cloud_journal(self):
        source = next(s for s in self.connector.sources if s.name == "first.xlsx")
        identity = source.remote_item_id
        book = load_workbook(BytesIO(self.connector.originals[identity]))
        sheet = book["Orders"]
        sheet.insert_rows(1)
        sheet["A1"] = "ID"
        sheet["A2"] = None
        sheet.merge_cells("A1:A2")
        sheet["B1"] = "Spend"
        sheet.merge_cells("B1:C1")
        with BytesIO() as stream:
            book.save(stream)
            data = stream.getvalue()
        book.close()
        self.connector.originals[identity] = data
        source.size_bytes = len(data)
        spec = self.payload["worksheets"][0]
        spec["table_layout"] = {"header_rows": 2}
        spec["harmonisation"]["source_mappings"]["first.xlsx"] = {
            "Spend | January": "January", "Spend | February": "February",
        }
        result = self.execute()
        self.assertTrue(result["passed"], result)
        journal = self.connector.journal()
        self.assertEqual(len(journal.completion_records()), 20)
        evidence = journal._multi_manifest["worksheets"][0]["sources"]
        self.assertEqual(evidence[0]["table_layout"]["header_rows"], 2)
        self.assertNotIn("table_layout", evidence[1])
        self.assertEqual(journal.multi_batch_summary()["missing_operations"], 0)

    def test_compiled_profile_uses_existing_cloud_journal(self):
        from exceltrust.orchestration.project_profiles import (
            ProjectBindings, ProjectProfile, compile_project_profile, initialise_bindings,
        )
        template = deepcopy(self.payload)
        orders, returns = template["worksheets"]
        legacy_layout = orders.pop("source_layouts")["second.xlsx"]
        legacy_mapping = orders["harmonisation"].pop("source_mappings")["second.xlsx"]
        returns.pop("include_sources")
        profile = ProjectProfile.model_validate({
            "profile_id": "reusable_cloud_orders",
            "roles": [{"role_id": "standard"}, {"role_id": "legacy"}],
            "template": template,
            "worksheet_roles": {
                "orders": {"source_roles": ["standard", "legacy"],
                           "role_layouts": {"legacy": legacy_layout},
                           "role_mappings": {"legacy": legacy_mapping}},
                "returns": {"source_roles": ["legacy"]},
            },
        })
        binding = initialise_bindings(profile).model_dump(mode="json")
        binding["sources"] = {"standard": ["first.xlsx"], "legacy": ["second.xlsx"]}
        compiled = compile_project_profile(profile, ProjectBindings.model_validate(binding))
        self.payload = compiled.plan.model_dump(mode="json")
        result = self.execute()
        self.assertTrue(result["passed"], result)
        journal = self.connector.journal()
        self.assertEqual(len(journal.completion_records()), 20)
        self.assertEqual(journal._multi_manifest["batch_plan_hash"], compiled.batch_plan_hash)
        self.assertEqual(journal._multi_manifest["worksheets"][1]["sources"][0]["source_file"],
                         "second.xlsx")

    def test_success_two_worksheet_sets_and_subset_lineage(self):
        result = self.execute()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["published_values_files"], 2)
        self.assertEqual(result["published_derived_files"], 13)
        self.assertEqual(len(self.connector.folders), 5)
        self.assertTrue(result["workspace_cleanup_verified"])
        self.assertTrue(self.connector.closed)
        journal = self.connector.journal()
        self.assertEqual(len(journal.completion_records()), 20)
        self.assertTrue((journal.path.parent / "complete.json").exists())
        self.assertEqual(result["multi_batch"]["missing_operations"], 0)
        for record in journal.records():
            intent = record.intent
            if intent.kind == "derived_file":
                self.assertEqual(len(intent.sources), 2 if intent.worksheet_id == "orders" else 1)
                self.assertEqual(sha256(self.connector.uploaded[(intent.parent_id, intent.name)]).hexdigest(),
                                 intent.expected_checksum)
                if intent.worksheet_id == "returns":
                    self.assertEqual(intent.sources[0].name, "second.xlsx")
        order_bytes = next(data for (folder, name), data in self.connector.uploaded.items()
                           if name == "orders__merged.xlsx")
        with BytesIO(order_bytes) as stream:
            book = load_workbook(stream, read_only=True)
            try:
                self.assertEqual(book.active.max_row, 5)
                self.assertEqual(book.active["A2"].value, "001")
            finally:
                book.close()
        report = CloudRunInspector(self.root, self.config.configuration_hash()).inspect(result["run_id"])
        self.assertFalse(report["review_required"])
        self.assertEqual(report["runs"][0]["multi_batch"]["expected_operations"], 20)
        self.assertNotIn("second.xlsx", json.dumps(report))

    def test_confirmation_required(self):
        with self.assertRaises(PipelineError):
            self.execute(confirm=False)
        self.assertFalse(self.connector.operations)

    def test_missing_sheet_before_mutation(self):
        self.payload["worksheets"][1]["sheet_name"] = "Missing"
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertFalse(self.connector.operations)
        self.assertFalse(list(self.root.glob("cloud-publications/*/*/journal.sqlite")))

    def test_business_rule_refusal_before_mutation(self):
        self.payload["worksheets"][0]["validation_rules"]["rules"][0]["maximum"] = 1
        self.assertFalse(self.execute()["passed"])
        self.assertEqual(self.connector.operations, [])

    def test_explicit_warning_preserved_in_manifest(self):
        self.payload["worksheets"][0]["validation_rules"]["rules"][0].update(maximum=1, severity="warning")
        self.payload["worksheets"][0]["allow_rule_warnings"] = True
        result = self.execute()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["multi_batch"]["worksheets"][0]["rule_gate"], "review_required")

    def test_uncertain_upload_blocks_new_runs_and_reports_missing(self):
        self.connector.fail_upload = "returns__merged.xlsx"
        result = self.execute()
        self.assertFalse(result["passed"], result)
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["published_derived_files"], 7)
        self.assertGreater(result["multi_batch"]["missing_operations"], 0)
        self.assertFalse((self.connector.journal().path.parent / "complete.json").exists())
        n = len(self.connector.operations)
        retry = self.execute()
        self.assertEqual(retry["failure_stage"], "run_store")
        self.assertEqual(len(self.connector.operations), n)
        report = CloudRunInspector(self.root, self.config.configuration_hash()).inspect(result["run_id"])
        self.assertTrue(report["review_required"])
        self.assertEqual(report["runs"][0]["status"], "unsealed")
        self.assertEqual(report["runs"][0]["unresolved_operations"], 6)

    def test_bad_receipt_blocks_later_uploads(self):
        self.connector.bad_receipt = "orders__merged.xlsx"
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["published_derived_files"], 0)

    def test_original_changes_after_upload(self):
        self.connector.source_changes = "orders__merged.xlsx"
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["published_derived_files"], 0)

    def test_close_failure_prevents_seal_even_if_all_artifacts_verified(self):
        self.connector.close_failure = True
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "connector_close")
        self.assertEqual(result["published_derived_files"], 13)
        self.assertFalse((self.connector.journal().path.parent / "complete.json").exists())

    def test_total_source_budget_before_mutation(self):
        self.payload["max_total_source_bytes"] = 1
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(self.connector.operations)

    def test_output_budget_before_mutation(self):
        self.payload["max_total_output_bytes"] = 1
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(self.connector.operations)

    @skipUnless(all(find_spec(name) for name in ("typer", "rich", "requests", "msal")),
                "Full CLI dependencies unavailable")
    def test_cli_refusal_and_success(self):
        import yaml
        from typer.testing import CliRunner
        from exceltrust.cli import app

        config_path = self.root / "config.yaml"
        config_path.write_text(yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8")
        plan_path = self.root / "plan.json"
        plan_path.write_text(json.dumps(self.payload), encoding="utf-8")
        args = ["publish-cloud-multi-batch", "--config", str(config_path), "--batch-plan",
                str(plan_path), "--json"]
        runner = CliRunner()
        denied = runner.invoke(app, args)
        self.assertEqual(denied.exit_code, 1, denied.output)
        # Inject only the connector factory; keep the actual CLI loaders and executor.
        with patch("exceltrust.orchestration.cloud_multi_batch_execution.CloudMultiBatchPublicationExecutor",
                   side_effect=lambda loaded: CloudMultiBatchPublicationExecutor(
                       loaded, connector_factory=lambda config: self.connector)):
            accepted = runner.invoke(app, args + ["--confirm-publication"])
        self.assertEqual(accepted.exit_code, 0, accepted.output)
        self.assertTrue(json.loads(accepted.output)["passed"])

    def test_cleanup_failure_prevents_completion(self):
        from exceltrust.governance.retention import TemporaryWorkspace
        original = TemporaryWorkspace.__exit__

        def cleanup_failure(workspace, *args):
            original(workspace, *args)
            raise OSError("Synthetic cleanup failure")

        with patch.object(TemporaryWorkspace, "__exit__", cleanup_failure):
            result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "workspace_cleanup")
        self.assertFalse(result["workspace_cleanup_verified"])
        self.assertFalse((self.connector.journal().path.parent / "complete.json").exists())

    def test_recovery_checks_only_contributing_sources_for_each_artifact(self):
        from exceltrust.connectors.remote_verification import RemoteVerificationEvidence
        from exceltrust.orchestration.cloud_recovery import CloudRecoveryInspector

        result = self.execute()
        self.assertTrue(result["passed"], result)
        journal = self.connector.journal()
        decisions = {decision.operation_id: decision for decision in CloudRecoveryInspector(journal).assess(
            verify_source=lambda source: source.name == "second.xlsx",
            verify_folder=lambda folder: folder,
            verify_file=lambda expected: RemoteVerificationEvidence(
                expected, expected.sha256, expected.size_bytes, True
            ),
        )}
        for record in journal.records():
            if record.intent.kind == "derived_file":
                self.assertEqual(decisions[record.intent.operation_id].action,
                                 "skip" if record.intent.worksheet_id == "returns" else "manual_review")
