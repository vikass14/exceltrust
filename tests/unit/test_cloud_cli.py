"""CLI contracts with simulated publication and actual local journal inspection."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from typer.testing import CliRunner

from exceltrust.cli import app
from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.cloud_run_store import CloudRunStore


@unittest.skipUnless(os.name == "posix", "Cloud journal CLI tests require POSIX")
class TestCloudCLI(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "workspace"
        self.settings = SimpleNamespace(
            orchestration=SimpleNamespace(working_directory=self.root),
            configuration_hash=lambda: "a" * 64,
        )
        self.runner = CliRunner()
        self.config = ["--config", "synthetic-config.yaml"]
        self.summary = {
            "run_id": "1" * 32, "configuration_hash": "a" * 64,
            "source_type": "onedrive", "execution_mode": "cloud_publication",
            "publication_enabled": True, "passed": True, "run_status": "completed",
            "discovered_files": 2, "processed_files": 2, "published_files": 2,
            "rejected_files": 0, "failed_files": 0, "unprocessed_files": 0,
            "cleanup_failures": 0, "output_root_verified": True,
            "reconciliation_required": False, "journal_completed": True,
            "unresolved_mutations": 0,
            "results": [{"private_name": "private-workbook.xlsx"}],
            "private_url": "https://private.example/token",
        }
        config_patch = patch("exceltrust.cli.load_config", return_value=self.settings)
        pipeline_patch = patch("exceltrust.cli.ExcelTrustPipeline")
        self.load_config = config_patch.start()
        self.pipeline = pipeline_patch.start()
        self.addCleanup(pipeline_patch.stop)
        self.addCleanup(config_patch.stop)
        self.pipeline.return_value.publish_cloud.return_value = self.summary

    def invoke(self, command, *args):
        return self.runner.invoke(app, [command, *self.config, *args])

    def test_help_lists_new_and_existing_commands(self):
        result = self.runner.invoke(app, ["--help"])
        self.assertEqual(result.exit_code, 0, result.output)
        for command in ("publish-cloud", "recover-cloud", "preview-cloud", "recover", "run"):
            self.assertIn(command, result.output)

    def test_missing_confirmation_no_configuration_or_pipeline(self):
        result = self.invoke("publish-cloud")
        self.assertEqual(result.exit_code, 1, result.output)
        self.load_config.assert_not_called()
        self.pipeline.assert_not_called()
        self.assertIn("confirmation", result.output.lower())

    def test_explicit_confirmation_passes_to_pipeline(self):
        result = self.invoke("publish-cloud", "--confirm-publication")
        self.assertEqual(result.exit_code, 0, result.output)
        self.pipeline.assert_called_once_with(self.settings)
        self.pipeline.return_value.publish_cloud.assert_called_once_with(confirm_publication=True)
        self.assertIn("ExcelTrust Cloud Publication", result.output)
        self.assertNotIn("private-workbook.xlsx", result.output)

    def test_json_allowlist_omits_private_fields(self):
        result = self.invoke("publish-cloud", "--confirm-publication", "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertEqual(payload["published_files"], 2)
        self.assertNotIn("results", payload)
        self.assertNotIn("private_url", payload)
        self.assertNotIn("private-workbook.xlsx", result.output)

    def test_rejected_workbooks_exit_two(self):
        self.summary.update(
            passed=False, run_status="completed_with_errors", published_files=1,
            rejected_files=1,
        )
        result = self.invoke("publish-cloud", "--confirm-publication", "--json")
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(json.loads(result.output)["rejected_files"], 1)

    def test_no_discovered_files_exit_two(self):
        self.summary.update(
            passed=False, run_status="no_files", discovered_files=0, processed_files=0,
            published_files=0,
        )
        result = self.invoke("publish-cloud", "--confirm-publication")
        self.assertEqual(result.exit_code, 2, result.output)

    def test_unresolved_outcome_never_returns_success(self):
        self.summary.update(reconciliation_required=True, journal_completed=False, unresolved_mutations=1)
        result = self.invoke("publish-cloud", "--confirm-publication", "--json")
        self.assertEqual(result.exit_code, 2, result.output)

    def test_publication_exception_is_redacted_exit_one(self):
        self.pipeline.return_value.publish_cloud.side_effect = PipelineError("PRIVATE_TEST_TOKEN")
        result = self.invoke("publish-cloud", "--confirm-publication", "--json")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(json.loads(result.output)["error_type"], "PipelineError")
        self.assertNotIn("PRIVATE_TEST_TOKEN", result.output)

    def test_failed_configuration_is_redacted(self):
        self.load_config.side_effect = ValueError("PRIVATE_CONFIG_PATH")
        result = self.invoke("publish-cloud", "--confirm-publication")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertNotIn("PRIVATE_CONFIG_PATH", result.output)
        self.pipeline.assert_not_called()

    def test_recovery_without_store_never_constructs_pipeline(self):
        result = self.invoke("recover-cloud", "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.output)
        self.assertFalse(payload["remote_checked"])
        self.assertFalse(payload["store_exists"])
        self.assertFalse(self.root.exists())
        self.pipeline.assert_not_called()

    def test_run_listing_and_filtered_inspection_exit_two(self):
        run_id = "1" * 32
        with CloudRunStore(self.root).session() as store:
            journal = store.create(run_id, "a" * 64)
        before = journal.path.read_bytes()
        result = self.invoke("recover-cloud", "--json")
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertEqual(json.loads(result.output)["blocking_entries"], 1)
        selected = self.invoke("recover-cloud", "--run-id", run_id, "--json")
        self.assertEqual(selected.exit_code, 2, selected.output)
        self.assertEqual(json.loads(selected.output)["runs"][0]["run_id"], run_id)
        self.assertEqual(journal.path.read_bytes(), before)
        self.pipeline.assert_not_called()

    def test_completed_run_inspection_success(self):
        with CloudRunStore(self.root).session() as store:
            journal = store.create("1" * 32, "a" * 64)
            store.complete(journal)
        result = self.invoke("recover-cloud", "--run-id", "1" * 32, "--json")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(json.loads(result.output)["runs"][0]["status"], "sealed")

    def test_missing_run_exit_one(self):
        result = self.invoke("recover-cloud", "--run-id", "1" * 32, "--json")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(json.loads(result.output)["error_type"], "CheckpointError")

    def test_recovery_does_not_accept_apply(self):
        result = self.invoke("recover-cloud", "--apply")
        self.assertNotEqual(result.exit_code, 0)
        self.load_config.assert_not_called()
        self.pipeline.assert_not_called()

    def test_preview_does_not_publish(self):
        self.pipeline.return_value.preview_cloud.return_value = {
            "run_id": "1" * 32, "source_type": "onedrive", "discovered_files": 1,
            "validated_files": 1, "rejected_files": 0, "failed_files": 0,
            "unprocessed_files": 0, "published_files": 0,
            "configuration_hash": "a" * 64, "passed": True,
        }
        result = self.invoke("preview-cloud")
        self.assertEqual(result.exit_code, 0, result.output)
        self.pipeline.return_value.preview_cloud.assert_called_once_with()
        self.pipeline.return_value.publish_cloud.assert_not_called()
