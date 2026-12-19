"""Offline explicit configuration tests."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pydantic import ValidationError

from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.cloud_batch_plan import CloudBatchPlan, load_batch_plan


class TestCloudBatchPlan(unittest.TestCase):
    def payload(self):
        return {"sheet_name": "Data", "long_id_columns": ["ID"],
                "long_value_columns": ["Score"]}

    def test_valid_plan_and_stable_hash(self):
        payload = self.payload()
        first = CloudBatchPlan.model_validate(payload)
        second = CloudBatchPlan.model_validate(dict(reversed(list(payload.items()))))
        self.assertEqual(first.fingerprint(), second.fingerprint())
        self.assertNotEqual(first.fingerprint(),
                            CloudBatchPlan.model_validate({**payload, "header_row": 2}).fingerprint())

    def test_invalid_selections(self):
        for changes in (
            {"header_row": True}, {"sheet_name": "bad/name"}, {"sheet_name": " "},
            {"long_value_columns": []}, {"long_id_columns": []},
            {"long_value_columns": ["ID"]}, {"duplicate_key_columns": ["ID", "ID"]},
            {"require_notes": True}, {"notes_sheets": ["Notes", "Notes"]},
            {"max_sources": 0}, {"max_cells_per_stage": 3_000_001},
            {"unknown": True}, {"max_total_source_bytes": -1},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                CloudBatchPlan.model_validate({**self.payload(), **changes})

    def test_explicit_harmonisation(self):
        plan = CloudBatchPlan.model_validate({**self.payload(), "harmonisation": {
            "canonical_columns": ["ID", "Score"], "required_columns": ["ID"],
            "source_mappings": {"first.xlsx": {"Identifier": "ID"}},
        }})
        self.assertEqual(plan.harmonisation.to_plan().source_mappings["first.xlsx"]["Identifier"], "ID")

    def test_duplicate_json_keys_refused(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text('{"sheet_name":"Data","sheet_name":"Other"}')
            with self.assertRaises(PipelineError):
                load_batch_plan(path)

    def test_json_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(json.dumps(self.payload()))
            self.assertEqual(load_batch_plan(path).fingerprint(),
                             CloudBatchPlan.model_validate(self.payload()).fingerprint())
            path.write_bytes(b" " * 1_048_577)
            with self.assertRaises(PipelineError):
                load_batch_plan(path)
