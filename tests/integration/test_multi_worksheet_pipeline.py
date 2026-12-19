"""Real offline two-workbook tests of all worksheet artifact sets."""
import json
from importlib.util import find_spec
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import PipelineError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.orchestration.local_multi_batch import LocalMultiBatchExecutor
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan


class TestMultiWorksheetPipeline(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "inputs"
        self.target = self.root / "outputs"
        self.source.mkdir()
        self.target.mkdir()
        for i in (1, 2):
            book = Workbook()
            orders = book.active
            orders.title = "Orders" if i == 1 else "Sales"
            if i == 2:
                orders.append(["Sales report"])
            orders.append(["ID" if i == 1 else "Order ID", "Jan", "Feb"])
            orders.append(["001", 10, 12])
            orders.append([f"00{i+1}", i, 20])
            returns = book.create_sheet("Returns")
            returns.append(["ID", "Amount"])
            returns.append([f"00{i}", i])
            notes = book.create_sheet("Notes")
            notes.append(["Synthetic note"])
            book.save(self.source / f"source_{i}.xlsx")
            book.close()
        self.config = PipelineConfig.model_validate({
            "source": {"type": "local", "local_path": self.source, "extensions": [".xlsx"]},
            "destination": {"type": "local", "local_path": self.target},
            "processing": {"engine": "openpyxl", "values_only": True,
                           "recalculate_formulas": False, "allow_cached_formula_values": True},
            "orchestration": {"working_directory": self.root / "work"},
        })
        self.payload = {
            "worksheets": [
                {"worksheet_id": "orders", "sheet_name": "Orders",
                 "source_layouts": {"source_2.xlsx": {"sheet_name": "Sales", "header_row": 2}},
                 "harmonisation": {"canonical_columns": ["ID", "Jan", "Feb"],
                                    "required_columns": ["ID", "Jan", "Feb"],
                                    "source_mappings": {"source_2.xlsx": {"Order ID": "ID"}}},
                 "duplicate_key_columns": ["ID"],
                 "long_id_columns": ["ID"], "long_value_columns": ["Jan", "Feb"],
                 "notes_sheets": ["Notes"], "require_notes": True,
                 "validation_rules": {"rules": [{"name": "valid_amount", "type": "range",
                                               "column": "Jan", "minimum": 0, "maximum": 100}]}},
                {"worksheet_id": "returns", "sheet_name": "Returns"},
            ]
        }
        self.originals = {p: sha256_file(p) for p in self.source.iterdir()}

    def execute(self):
        result = LocalMultiBatchExecutor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True
        )
        for path, digest in self.originals.items():
            self.assertEqual(sha256_file(path), digest)
        return result

    def compile_reusable_profile(self):
        from exceltrust.orchestration.project_profiles import (
            ProjectBindings, ProjectProfile, compile_project_profile, initialise_bindings,
            write_compiled_plan,
        )
        from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan

        template = json.loads(json.dumps(self.payload))
        orders = template["worksheets"][0]
        legacy_layout = orders.pop("source_layouts")["source_2.xlsx"]
        legacy_mapping = orders["harmonisation"].pop("source_mappings")["source_2.xlsx"]
        profile = ProjectProfile.model_validate({
            "profile_id": "reusable_orders",
            "roles": [{"role_id": "standard"}, {"role_id": "legacy"}],
            "template": template,
            "worksheet_roles": {
                "orders": {"source_roles": ["standard", "legacy"],
                           "role_layouts": {"legacy": legacy_layout},
                           "role_mappings": {"legacy": legacy_mapping}},
                "returns": {"source_roles": ["standard"]},
            },
        })
        binding = initialise_bindings(profile).model_dump(mode="json")
        binding["sources"] = {"standard": ["source_1.xlsx"], "legacy": ["source_2.xlsx"]}
        compiled = compile_project_profile(profile, ProjectBindings.model_validate(binding))
        path = self.root / "compiled.json"
        write_compiled_plan(compiled, path)
        self.payload = load_multi_worksheet_plan(path).model_dump(mode="json")
        return compiled

    def assess(self, **options):
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        result = WorkbookCompatibilityAssessor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), **options)
        self.assertFalse(list(self.target.iterdir()))
        for path, digest in self.originals.items():
            self.assertEqual(sha256_file(path), digest)
        self.assertFalse(list((self.root / "work").glob("run_*")))
        return result

    def approved_rehearsal(self, *, allow_warnings=False):
        from exceltrust.orchestration.assessment_evidence import AssessmentEvidence, approve_evidence
        report = self.assess(rehearse=True, capture_approval_evidence=True)
        self.assertTrue(report["passed"], report)
        evidence = AssessmentEvidence.model_validate(report["approval_evidence"])
        self.assertNotIn(".xlsx", evidence.model_dump_json())
        self.assertNotIn("Synthetic note", evidence.model_dump_json())
        return approve_evidence(evidence, expected_sha256=evidence.fingerprint(), confirm=True,
                                accept_rule_warnings=allow_warnings)

    def verify_acceptance_run(self, result, *, check_sources=False, digest=None, root=None):
        from exceltrust.orchestration.local_batch_verification import LocalBatchVerifier
        return LocalBatchVerifier(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload),
            root if root is not None else result["output_directory"],
            manifest_sha256=digest if digest is not None else result["manifest_sha256"],
            verify_current_sources=check_sources,
        )

    def test_acceptance_local_profile_approval_publication_and_verification(self):
        from exceltrust.orchestration.assessment_evidence import load_approval, write_record
        self.assertIsNotNone(self.compile_reusable_profile())
        approval = self.approved_rehearsal()
        private = self.root / "evidence"
        private.mkdir(mode=0o700)
        path = private / "approval.json"
        digest = write_record(approval, path)
        result = LocalMultiBatchExecutor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True,
            approval=load_approval(path, digest))
        self.assertTrue(result["passed"], result)
        root = Path(result["output_directory"])
        before = {p.relative_to(root): (p.stat().st_mtime_ns, sha256_file(p))
                  for p in root.rglob("*") if p.is_file()}
        verified = self.verify_acceptance_run(result, check_sources=True)
        self.assertTrue(verified["passed"], verified)
        self.assertTrue(verified["manifest_verified"])
        self.assertTrue(verified["published_artifacts_verified"])
        self.assertTrue(verified["current_sources_verified"])
        self.assertEqual(verified["verified_values_files"], 2)
        self.assertEqual(verified["verified_derived_files"], 13)
        self.assertEqual(verified["approval_reference"], approval.reference())
        self.assertEqual([s["report_count"] for s in verified["worksheets"]], [7, 6])
        self.assertEqual(before, {p.relative_to(root): (p.stat().st_mtime_ns, sha256_file(p))
                                  for p in root.rglob("*") if p.is_file()})
        for path in root.rglob("*.xlsx"):
            workbook = load_workbook(path, read_only=True, data_only=True)
            try:
                self.assertTrue(workbook.sheetnames)
                if path.name == "orders__merged.xlsx":
                    self.assertEqual(workbook.active["A2"].value, "001")
                    self.assertEqual(workbook.active.max_row, 5)
            finally:
                workbook.close()
        self.assertEqual({p: sha256_file(p) for p in self.source.iterdir()}, self.originals)

    def test_acceptance_wrong_manifest_pin(self):
        result = self.execute()
        report = self.verify_acceptance_run(result, digest="0" * 64)
        self.assertFalse(report["passed"])
        self.assertEqual(report["failure_stage"], "manifest")
        self.assertFalse(report["manifest_verified"])

    def test_acceptance_manifest_missing_and_outside_destination(self):
        result = self.execute()
        root = Path(result["output_directory"])
        (root / "BatchManifest.json").unlink()
        self.assertFalse(self.verify_acceptance_run(result)["passed"])
        report = self.verify_acceptance_run(result, root=self.source)
        self.assertFalse(report["passed"])
        self.assertEqual(report["failure_stage"], "run_directory")

    def test_acceptance_changed_artifact_same_length(self):
        result = self.execute()
        root = Path(result["output_directory"])
        path = root / "worksheets/orders/orders__merged.xlsx"
        old = path.read_bytes()
        path.write_bytes(bytes([old[0] ^ 1]) + old[1:])
        report = self.verify_acceptance_run(result)
        self.assertFalse(report["passed"])
        self.assertTrue(report["manifest_verified"])
        self.assertFalse(report["published_artifacts_verified"])
        self.assertEqual(report["failure_stage"], "artifact_integrity")

    def test_acceptance_missing_and_unexpected_artifact(self):
        result = self.execute()
        root = Path(result["output_directory"])
        path = root / "worksheets/orders/orders__merged.xlsx"
        raw = path.read_bytes()
        path.unlink()
        self.assertFalse(self.verify_acceptance_run(result)["passed"])
        path.write_bytes(raw)
        extra = root / "worksheets/orders/extra.xlsx"
        extra.write_bytes(raw)
        report = self.verify_acceptance_run(result)
        self.assertFalse(report["passed"])
        self.assertEqual(report["failure_stage"], "artifact_tree")

    @skipUnless(os.name == "posix", "POSIX links")
    def test_acceptance_symlink_and_hardlink_artifacts(self):
        result = self.execute()
        root = Path(result["output_directory"])
        path = root / "worksheets/orders/orders__merged.xlsx"
        copy = self.root / "copy.xlsx"
        path.rename(copy)
        path.symlink_to(copy)
        self.assertFalse(self.verify_acceptance_run(result)["passed"])
        path.unlink()
        os.link(copy, path)
        self.assertFalse(self.verify_acceptance_run(result)["passed"])

    def test_acceptance_pinned_but_invalid_manifest_structure(self):
        result = self.execute()
        root = Path(result["output_directory"])
        path = root / "BatchManifest.json"
        baseline = json.loads(path.read_text())
        from copy import deepcopy
        mutations = (
            lambda value: value["artifacts"][0].update(path="../outside.xlsx"),
            lambda value: value["artifacts"].pop(),
            lambda value: value["worksheets"][0]["sources"][0].update(rows=999),
            lambda value: value["worksheets"][0]["rule_checks"][0].update(status="failed"),
            lambda value: value.update(workspace_cleanup_verified=False),
        )
        for mutate in mutations:
            changed = deepcopy(baseline)
            mutate(changed)
            path.write_text(json.dumps(changed), encoding="utf-8")
            report = self.verify_acceptance_run(result, digest=sha256_file(path))
            self.assertFalse(report["passed"], report)
            self.assertEqual(report["failure_stage"], "manifest")

    def test_acceptance_verification_distinguishes_historical_and_current_sources(self):
        result = self.execute()
        source = self.source / "source_1.xlsx"
        book = load_workbook(source)
        book["Orders"]["B2"] = 11
        book.save(source)
        book.close()
        history = self.verify_acceptance_run(result)
        self.assertTrue(history["passed"], history)
        self.assertIsNone(history["current_sources_verified"])
        current = self.verify_acceptance_run(result, check_sources=True)
        self.assertFalse(current["passed"])
        self.assertTrue(current["published_artifacts_verified"])
        self.assertFalse(current["current_sources_verified"])
        self.assertEqual(current["failure_stage"], "current_sources")

    def test_acceptance_new_eligible_original_refused(self):
        result = self.execute()
        (self.source / "extra.xlsx").write_bytes((self.source / "source_1.xlsx").read_bytes())
        current = self.verify_acceptance_run(result, check_sources=True)
        self.assertFalse(current["passed"])
        self.assertFalse(current["current_sources_verified"])

    def test_acceptance_plan_drift_refused(self):
        result = self.execute()
        self.payload["worksheets"][0]["validation_rules"]["rules"][0]["maximum"] = 99
        self.assertFalse(self.verify_acceptance_run(result)["passed"])

    def test_acceptance_warning_gate_and_advanced_layout(self):
        path = self.source / "source_1.xlsx"
        book = load_workbook(path)
        sheet = book["Orders"]
        sheet.insert_rows(1)
        sheet["B1"] = "Spend"
        sheet.merge_cells("B1:C1")
        sheet["A1"] = "ID"
        sheet["A2"] = None
        sheet.merge_cells("A1:A2")
        book.save(path)
        book.close()
        self.originals[path] = sha256_file(path)
        spec = self.payload["worksheets"][0]
        spec["table_layout"] = {"header_rows": 2, "data_end_row": 4}
        spec["harmonisation"]["source_mappings"]["source_1.xlsx"] = {
            "Spend | Jan": "Jan", "Spend | Feb": "Feb"}
        spec["validation_rules"]["rules"][0].update(maximum=1, severity="warning")
        spec["allow_rule_warnings"] = True
        approval = self.approved_rehearsal(allow_warnings=True)
        result = LocalMultiBatchExecutor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True, approval=approval)
        self.assertTrue(result["passed"], result)
        report = self.verify_acceptance_run(result, check_sources=True)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["worksheets"][0]["rule_gate"], "review_required")

    @skipUnless(all(find_spec(n) for n in ("typer", "rich", "requests", "msal")),
                "Full CLI dependencies unavailable")
    def test_acceptance_verify_cli_success_and_refusal(self):
        from typer.testing import CliRunner
        import yaml
        from exceltrust.cli import app
        result = self.execute()
        config = self.root / "verify.yaml"
        config.write_text(yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8")
        plan = self.root / "verify.json"
        plan.write_text(json.dumps(self.payload), encoding="utf-8")
        args = ["verify-local-multi-batch", "--config", str(config), "--batch-plan", str(plan),
                "--output-directory", result["output_directory"], "--json",
                "--verify-current-sources", "--manifest-sha256"]
        runner = CliRunner()
        passed = runner.invoke(app, args + [result["manifest_sha256"]])
        self.assertEqual(passed.exit_code, 0, passed.output)
        self.assertTrue(json.loads(passed.output)["current_sources_verified"])
        refused = runner.invoke(app, args + ["0" * 64])
        self.assertEqual(refused.exit_code, 2, refused.output)
        self.assertFalse(json.loads(refused.output)["passed"])

    def test_approval_local_success_and_manifest(self):
        approval = self.approved_rehearsal()
        result = LocalMultiBatchExecutor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True, approval=approval)
        self.assertTrue(result["passed"], result)
        self.assertTrue(result["approval_verified"])
        manifest = json.loads((Path(result["output_directory"]) / "BatchManifest.json").read_text())
        self.assertEqual(manifest["approval"], approval.reference())

    def test_approval_refuses_source_content_change(self):
        approval = self.approved_rehearsal()
        path = self.source / "source_1.xlsx"
        book = load_workbook(path)
        book["Orders"]["B2"] = 11
        book.save(path)
        book.close()
        result = LocalMultiBatchExecutor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True, approval=approval)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "approval_verification")
        self.assertFalse(list(self.target.iterdir()))

    def test_approval_refuses_expiry_during_staging(self):
        from datetime import datetime
        from exceltrust.orchestration import assessment_evidence as module
        from exceltrust.orchestration.multi_worksheet import MultiWorksheetStager
        approval = self.approved_rehearsal()
        before = datetime.fromisoformat(approval.approved_at)
        after = datetime.fromisoformat(approval.expires_at)
        real = MultiWorksheetStager.stage
        with patch.object(module, "_now", return_value=before) as clock:
            def expire(stager, *args, **kwargs):
                result = real(stager, *args, **kwargs)
                clock.return_value = after
                return result
            with patch.object(MultiWorksheetStager, "stage", expire):
                result = LocalMultiBatchExecutor(self.config).run(
                    MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True, approval=approval)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "approval_verification")
        self.assertFalse(list(self.target.iterdir()))

    def test_approval_refuses_replaced_destination(self):
        approval = self.approved_rehearsal()
        self.target.rename(self.root / "previous_outputs")
        self.target.mkdir()
        result = LocalMultiBatchExecutor(self.config).run(
            MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True, approval=approval)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "approval_verification")
        self.assertFalse(list(self.target.iterdir()))

    def test_approval_refuses_changed_plan_before_processing(self):
        approval = self.approved_rehearsal()
        self.payload["worksheets"][0]["validation_rules"]["rules"][0]["maximum"] = 99
        with self.assertRaises(PipelineError):
            LocalMultiBatchExecutor(self.config).run(MultiWorksheetPlan.model_validate(self.payload),
                                                     confirm_publication=True, approval=approval)
        self.assertFalse(list(self.target.iterdir()))

    def test_approval_requires_full_rehearsal_and_failed_run_has_no_evidence(self):
        from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
        with self.assertRaises(PipelineError):
            WorkbookCompatibilityAssessor(self.config).run(
                MultiWorksheetPlan.model_validate(self.payload), capture_approval_evidence=True)
        self.payload["worksheets"][0]["validation_rules"]["rules"][0]["maximum"] = 1
        result = self.assess(rehearse=True, capture_approval_evidence=True)
        self.assertFalse(result["passed"])
        self.assertNotIn("approval_evidence", result)

    def test_approval_cleanup_failure_has_no_evidence(self):
        from exceltrust.governance.retention import TemporaryWorkspace
        original = TemporaryWorkspace.__exit__
        def fail(workspace, *args):
            original(workspace, *args)
            raise OSError("Synthetic cleanup failure")
        with patch.object(TemporaryWorkspace, "__exit__", fail):
            result = self.assess(rehearse=True, capture_approval_evidence=True)
        self.assertFalse(result["passed"])
        self.assertNotIn("approval_evidence", result)

    @skipUnless(all(find_spec(n) for n in ("typer", "rich", "requests", "msal")),
                "Full CLI dependencies unavailable")
    def test_approval_cli_end_to_end(self):
        from typer.testing import CliRunner
        import yaml
        from exceltrust.cli import app
        folder = self.root / "evidence"
        folder.mkdir(mode=0o700)
        config = self.root / "config.yaml"
        config.write_text(yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps(self.payload), encoding="utf-8")
        evidence, approval = folder / "evidence.json", folder / "approval.json"
        runner = CliRunner()
        arguments = ["--config", str(config), "--batch-plan", str(plan), "--json"]
        assessment = runner.invoke(app, ["assess-workbooks", *arguments, "--rehearse",
                                         "--evidence-out", str(evidence)])
        self.assertEqual(assessment.exit_code, 0, assessment.output)
        digest = json.loads(assessment.output)["evidence_sha256"]
        reviewed = runner.invoke(app, ["approve-assessment", "--evidence", str(evidence),
                                       "--evidence-sha256", digest, "--approval-out", str(approval),
                                       "--confirm-approval", "--json"])
        self.assertEqual(reviewed.exit_code, 0, reviewed.output)
        approval_hash = json.loads(reviewed.output)["approval_sha256"]
        refused = runner.invoke(app, ["run-local-multi-batch", *arguments, "--confirm-publication",
                                      "--approval", str(approval)])
        self.assertEqual(refused.exit_code, 1, refused.output)
        accepted = runner.invoke(app, ["run-local-multi-batch", *arguments, "--confirm-publication",
                                       "--approval", str(approval), "--approval-sha256", approval_hash])
        self.assertEqual(accepted.exit_code, 0, accepted.output)
        self.assertTrue(json.loads(accepted.output)["approval_verified"])

    def test_compatibility_structural_read_only(self):
        with patch("exceltrust.orchestration.workbook_compatibility.MultiWorksheetStager.stage") as stage:
            result = self.assess()
            stage.assert_not_called()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["validated_files"], 2)
        self.assertTrue(result["original_sources_verified"])
        self.assertTrue(result["workspace_cleanup_verified"])
        self.assertFalse(result["staging_verified"])
        self.assertFalse(result["publication_attempted"])
        self.assertNotIn("Synthetic note", json.dumps(result))
        self.assertNotIn("source_2.xlsx", json.dumps(result))

    def test_compatibility_full_rehearsal(self):
        self.compile_reusable_profile()
        result = self.assess(rehearse=True, include_plan_labels=True)
        self.assertTrue(result["passed"], result)
        self.assertTrue(result["staging_verified"])
        self.assertEqual([x["rehearsal"]["rows"] for x in result["worksheets"]], [4, 1])
        self.assertIn("source_2.xlsx", json.dumps(result))
        self.assertFalse(result["journal_created"])
        self.assertEqual(result["published_files"], 0)

    def test_compatibility_missing_columns_and_redaction(self):
        path = self.source / "source_1.xlsx"
        book = load_workbook(path)
        book["Orders"]["B1"] = "PrivateField"
        book.save(path)
        book.close()
        self.originals[path] = sha256_file(path)
        result = self.assess()
        self.assertFalse(result["passed"])
        self.assertEqual(result["assessment_status"], "incompatible")
        self.assertIn("required_columns_missing", json.dumps(result))
        self.assertNotIn("PrivateField", json.dumps(result))
        result = self.assess(include_plan_labels=True)
        self.assertIn('"Jan"', json.dumps(result))
        self.assertNotIn("PrivateField", json.dumps(result))

    def test_compatibility_sheet_and_notes_absent(self):
        self.payload["worksheets"][1]["sheet_name"] = "AbsentSheet"
        self.payload["worksheets"][0]["notes_sheets"] = ["AbsentNote"]
        result = self.assess()
        self.assertFalse(result["passed"])
        self.assertIn("worksheet_missing", json.dumps(result))
        self.assertIn("required_notes_missing", json.dumps(result))
        self.assertNotIn("AbsentNote", json.dumps(result))

    def test_compatibility_rehearsal_enforces_business_rules(self):
        self.payload["worksheets"][0]["validation_rules"]["rules"][0]["maximum"] = 1
        self.assertTrue(self.assess()["passed"])
        result = self.assess(rehearse=True)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "worksheet_staging")

    def test_compatibility_extra_source_refused_before_workspace(self):
        self.compile_reusable_profile()
        path = self.source / "private_extra.xlsx"
        path.write_bytes((self.source / "source_1.xlsx").read_bytes())
        self.originals[path] = sha256_file(path)
        result = self.assess()
        self.assertFalse(result["passed"])
        self.assertEqual(result["source_selection"]["unexpected_count"], 1)
        self.assertFalse(result["workspace_created"])
        self.assertNotIn(path.name, json.dumps(result))

    def test_compatibility_cleanup_failure_blocks_success(self):
        from exceltrust.governance.retention import TemporaryWorkspace
        original = TemporaryWorkspace.__exit__

        def fail(workspace, *args):
            original(workspace, *args)
            raise OSError("Synthetic cleanup failure.")

        with patch.object(TemporaryWorkspace, "__exit__", fail):
            result = self.assess(rehearse=True)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "workspace_cleanup")
        self.assertFalse(result["workspace_cleanup_verified"])

    @skipUnless(all(find_spec(n) for n in ("typer", "rich", "requests", "msal")),
                "Full CLI dependencies unavailable")
    def test_compatibility_cli_success_and_refusal(self):
        from typer.testing import CliRunner
        import yaml
        from exceltrust.cli import app

        config = self.root / "config.yaml"
        config.write_text(yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps(self.payload), encoding="utf-8")
        args = ["assess-workbooks", "--config", str(config), "--batch-plan", str(plan), "--json"]
        runner = CliRunner()
        success = runner.invoke(app, args + ["--rehearse"])
        self.assertEqual(success.exit_code, 0, success.output)
        self.assertTrue(json.loads(success.output)["staging_verified"])
        self.payload["worksheets"][1]["sheet_name"] = "Absent"
        plan.write_text(json.dumps(self.payload), encoding="utf-8")
        blocked = runner.invoke(app, args)
        self.assertEqual(blocked.exit_code, 2, blocked.output)
        self.assertFalse(json.loads(blocked.output)["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_compatibility_advanced_merged_headers(self):
        path = self.source / "source_1.xlsx"
        book = load_workbook(path)
        sheet = book["Orders"]
        sheet.insert_rows(1)
        sheet["B1"] = "Spend"
        sheet.merge_cells("B1:C1")
        sheet["A1"] = "ID"
        sheet["A2"] = None
        sheet.merge_cells("A1:A2")
        book.save(path)
        book.close()
        self.originals[path] = sha256_file(path)
        spec = self.payload["worksheets"][0]
        spec["table_layout"] = {"header_rows": 2, "data_end_row": 4}
        spec["harmonisation"]["source_mappings"]["source_1.xlsx"] = {
            "Spend | Jan": "Jan", "Spend | Feb": "Feb"}
        result = self.assess(rehearse=True)
        self.assertTrue(result["passed"], result)

    def test_compatibility_refuses_changed_original(self):
        from exceltrust.orchestration import workbook_compatibility as module
        real = module.assess_layouts

        def change_after_scan(*args, **kwargs):
            result = real(*args, **kwargs)
            with (self.source / "source_1.xlsx").open("ab") as stream:
                stream.write(b"changed")
            return result

        with patch.object(module, "assess_layouts", side_effect=change_after_scan):
            result = module.WorkbookCompatibilityAssessor(self.config).run(
                MultiWorksheetPlan.model_validate(self.payload))
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "final_source_verification")
        self.assertFalse(list(self.target.iterdir()))
        self.assertTrue(result["workspace_cleanup_verified"])

    def test_compiled_project_profile_publishes_verified_subset(self):
        compiled = self.compile_reusable_profile()
        result = self.execute()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["plan_hash"], compiled.batch_plan_hash)
        root = Path(result["output_directory"])
        manifest = json.loads((root / "BatchManifest.json").read_text())
        self.assertEqual([s["rows"] for s in manifest["worksheets"]], [4, 1])
        self.assertEqual([s["source_file"] for s in manifest["worksheets"][1]["sources"]],
                         ["source_1.xlsx"])
        self.assertTrue(result["workspace_cleanup_verified"])

    def test_compiled_profile_extra_workbook_fails_discovery(self):
        self.compile_reusable_profile()
        extra = self.source / "unexpected.xlsx"
        extra.write_bytes((self.source / "source_1.xlsx").read_bytes())
        self.originals[extra] = sha256_file(extra)
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "discovery")
        self.assertFalse(list(self.target.iterdir()))

    def test_complete_batch(self):
        result = self.execute()
        self.assertTrue(result["passed"], result)
        self.assertTrue(result["workspace_cleanup_verified"])
        self.assertEqual(result["published_values_files"], 2)
        self.assertEqual(result["published_derived_files"], 13)
        root = Path(result["output_directory"])
        manifest = json.loads((root / "BatchManifest.json").read_text())
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(len(manifest["artifacts"]), 15)
        self.assertEqual([s["rows"] for s in manifest["worksheets"]], [4, 2])
        self.assertEqual(manifest["worksheets"][0]["sources"][1]["header_row"], 2)
        self.assertEqual(manifest["worksheets"][0]["sources"][1]["sheet"], "Sales")
        for entry in manifest["artifacts"]:
            path = root / entry["path"]
            self.assertEqual(sha256_file(path), entry["sha256"])
            self.assertEqual(path.stat().st_size, entry["size_bytes"])
        merged = root / "worksheets/orders/orders__merged.xlsx"
        workbook = load_workbook(merged, read_only=True)
        try:
            self.assertEqual(workbook.active["A2"].value, "001")
            self.assertEqual(workbook.active.max_row, 5)
        finally:
            workbook.close()
        self.assertFalse(list((self.root / "work").glob("run_*")))

    def test_advanced_header_preservation_and_evidence(self):
        path = self.source / "source_1.xlsx"
        book = load_workbook(path)
        sheet = book["Orders"]
        sheet.insert_rows(1)
        sheet["B1"] = "Spend"
        sheet.merge_cells("B1:C1")
        sheet["A1"] = "ID"
        sheet["A2"] = None
        sheet.merge_cells("A1:A2")
        book.save(path)
        book.close()
        self.originals[path] = sha256_file(path)
        spec = self.payload["worksheets"][0]
        spec["table_layout"] = {"header_rows": 2, "data_end_row": 4}
        spec["harmonisation"]["source_mappings"]["source_1.xlsx"] = {
            "Spend | Jan": "Jan", "Spend | Feb": "Feb",
        }
        result = self.execute()
        self.assertTrue(result["passed"], result)
        root = Path(result["output_directory"])
        manifest = json.loads((root / "BatchManifest.json").read_text())
        sources = manifest["worksheets"][0]["sources"]
        self.assertEqual(sources[0]["table_layout"]["header_rows"], 2)
        self.assertNotIn("table_layout", sources[1])
        folder = root / "worksheets/orders"
        book = load_workbook(folder / "orders__merged.xlsx", read_only=True)
        try:
            self.assertEqual(book.active["A2"].value, "001")
            self.assertEqual(book.active["B2"].value, 10)
            self.assertEqual(book.active.max_row, 5)
        finally:
            book.close()
        report = next(folder.glob("*ProcessingSummary.xlsx"))
        book = load_workbook(report, read_only=True)
        try:
            rows = list(book["worksheet_layouts"].values)
            self.assertEqual(rows[1][:8], ("source_1.xlsx", "Orders", 1, 2, 3, 4, 1, 3))
        finally:
            book.close()

    def test_invalid_advanced_layout_blocks_all_publication(self):
        self.payload["worksheets"][0]["table_layout"] = {"header_rows": 2}
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_explicit_confirmation(self):
        with self.assertRaises(PipelineError):
            LocalMultiBatchExecutor(self.config).run(MultiWorksheetPlan.model_validate(self.payload))
        self.assertFalse(list(self.target.iterdir()))

    def test_missing_sheet_fails_before_publication(self):
        self.payload["worksheets"][1]["sheet_name"] = "Absent"
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "worksheet_staging")
        self.assertFalse(list(self.target.iterdir()))

    def test_rule_failure_blocks_all_publication(self):
        self.payload["worksheets"][0]["validation_rules"]["rules"][0]["maximum"] = 1
        result = self.execute()
        self.assertFalse(result["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_warning_requires_permission(self):
        rule = self.payload["worksheets"][0]["validation_rules"]["rules"][0]
        rule.update(maximum=1, severity="warning")
        self.assertFalse(self.execute()["passed"])
        self.payload["worksheets"][0]["allow_rule_warnings"] = True
        result = self.execute()
        self.assertTrue(result["passed"], result)
        manifest = json.loads((Path(result["output_directory"]) / "BatchManifest.json").read_text())
        self.assertEqual(manifest["worksheets"][0]["rule_gate"], "review_required")

    def test_combined_cell_limit(self):
        self.payload["max_total_merged_cells"] = 10
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_combined_output_limit(self):
        self.payload["max_total_output_bytes"] = 100
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_repeat_runs_use_different_directories(self):
        a = self.execute()
        b = self.execute()
        self.assertTrue(a["passed"], a)
        self.assertTrue(b["passed"], b)
        self.assertNotEqual(a["output_directory"], b["output_directory"])

    def test_partial_publication_not_complete(self):
        original = AtomicPublisher.publish

        def fail(publisher, source, target, checksum):
            if Path(target).parent.parent.name == "worksheets":
                raise OSError("Synthetic publication failure.")
            return original(publisher, source, target, checksum)

        with patch.object(AtomicPublisher, "publish", fail):
            result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["run_status"], "manual_review")
        self.assertFalse((Path(result["output_directory"]) / "BatchManifest.json").exists())

    def test_source_link_rejected(self):
        os.symlink(self.source / "source_1.xlsx", self.source / "alias.xlsx")
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_explicit_source_subset(self):
        self.payload["worksheets"][0]["include_sources"] = ["source_2.xlsx"]
        self.payload["worksheets"][1]["include_sources"] = ["source_1.xlsx"]
        result = self.execute()
        self.assertTrue(result["passed"], result)
        manifest = json.loads((Path(result["output_directory"]) / "BatchManifest.json").read_text())
        self.assertEqual([sheet["rows"] for sheet in manifest["worksheets"]], [2, 1])
        self.assertEqual(manifest["worksheets"][0]["sources"][0]["source_file"], "source_2.xlsx")

    def test_missing_required_notes(self):
        self.payload["worksheets"][0]["notes_sheets"] = ["Absent"]
        self.assertFalse(self.execute()["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_changed_original_refused(self):
        from exceltrust.orchestration.multi_worksheet import MultiWorksheetStager
        original = MultiWorksheetStager.stage

        def tamper(stager, workspace, inputs, plan):
            result = original(stager, workspace, inputs, plan)
            with (self.source / "source_1.xlsx").open("ab") as stream:
                stream.write(b"synthetic change")
            return result

        with patch.object(MultiWorksheetStager, "stage", tamper):
            result = LocalMultiBatchExecutor(self.config).run(
                MultiWorksheetPlan.model_validate(self.payload), confirm_publication=True
            )
        self.assertFalse(result["passed"])
        self.assertFalse(list(self.target.iterdir()))

    def test_workspace_cleanup_failure_has_no_completion(self):
        from exceltrust.governance.retention import TemporaryWorkspace
        original = TemporaryWorkspace.__exit__

        def fail(workspace, *args):
            original(workspace, *args)
            raise OSError("Synthetic cleanup failure.")

        with patch.object(TemporaryWorkspace, "__exit__", fail):
            result = self.execute()
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_stage"], "workspace_cleanup")
        self.assertFalse((Path(result["output_directory"]) / "BatchManifest.json").exists())

    @skipUnless(all(find_spec(n) for n in ("typer", "rich", "requests", "msal")),
                "Full CLI dependencies unavailable")
    def test_cli_confirmation_and_success(self):
        from typer.testing import CliRunner
        import yaml
        from exceltrust.cli import app

        config = self.root / "config.yaml"
        config.write_text(yaml.safe_dump(self.config.model_dump(mode="json")), encoding="utf-8")
        plan = self.root / "plan.json"
        plan.write_text(json.dumps(self.payload), encoding="utf-8")
        args = ["run-local-multi-batch", "--config", str(config),
                "--batch-plan", str(plan), "--json"]
        runner = CliRunner()
        refused = runner.invoke(app, args)
        self.assertEqual(refused.exit_code, 1, refused.output)
        accepted = runner.invoke(app, args + ["--confirm-publication"])
        self.assertEqual(accepted.exit_code, 0, accepted.output)
        self.assertTrue(json.loads(accepted.output)["passed"])
