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
