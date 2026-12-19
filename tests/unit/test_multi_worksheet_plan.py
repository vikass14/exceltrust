"""Strict and independently fingerprinted configuration."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from pydantic import ValidationError

from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan, load_multi_worksheet_plan


def plan(**kwargs):
    return MultiWorksheetPlan.model_validate({
        "worksheets": [{"worksheet_id": "orders", "sheet_name": "Orders", **kwargs}]
    })


class TestMultiWorksheetPlan(TestCase):
    def test_defaults(self):
        result = plan()
        self.assertEqual(result.select(("a.xlsx", "b.xlsx")), {"orders": ("a.xlsx", "b.xlsx")})
        self.assertEqual(len(result.fingerprint()), 64)

    def test_layout_fingerprint_changes(self):
        self.assertNotEqual(plan().fingerprint(), plan(header_row=2).fingerprint())
        self.assertEqual(plan().fingerprint(), plan(header_row=1).fingerprint())

    def test_invalid_fields(self):
        for params in (
            {"header_row": True}, {"header_row": 0}, {"sheet_name": "Bad/Sheet"},
            {"worksheet_id": "../unsafe"}, {"worksheet_id": "con"},
            {"worksheet_id": "UPPER"}, {"long_id_columns": ["ID"]},
            {"long_id_columns": ["ID"], "long_value_columns": ["ID"]},
            {"duplicate_key_columns": ["_source_row"]}, {"require_notes": True},
            {"include_sources": ["A.xlsx", "a.xlsx"]},
            {"include_sources": ["../bad.xlsx"]},
            {"allow_rule_warnings": True}, {"unexpected": True},
        ):
            with self.subTest(params=params), self.assertRaises(ValidationError):
                plan(**params)

    def test_duplicate_worksheet_ids(self):
        with self.assertRaises(ValidationError):
            MultiWorksheetPlan(worksheets=(plan().worksheets[0], plan().worksheets[0]))

    def test_unselected_source_rejected(self):
        with self.assertRaises(PipelineError):
            plan(include_sources=["a.xlsx"]).select(("a.xlsx", "b.xlsx"))

    def test_unknown_override_rejected(self):
        with self.assertRaises(PipelineError):
            plan(source_layouts={"unknown.xlsx": {"sheet_name": "Data"}}).select(("a.xlsx",))

    def test_rule_cannot_access_provenance(self):
        with self.assertRaises(ValidationError):
            plan(validation_rules={"rules": [
                {"name": "bad", "type": "not_null", "column": "_source_row"}
            ]})

    def test_duplicate_json_key_rejected(self):
        with TemporaryDirectory() as directory:
            p = Path(directory) / "plan.json"
            p.write_text('{"worksheets":[],"worksheets":[]}', encoding="utf-8")
            with self.assertRaises(PipelineError):
                load_multi_worksheet_plan(p)

    def test_load_round_trip(self):
        with TemporaryDirectory() as directory:
            p = Path(directory) / "plan.json"
            original = plan()
            p.write_text(json.dumps(original.model_dump(mode="json")), encoding="utf-8")
            self.assertEqual(load_multi_worksheet_plan(p).fingerprint(), original.fingerprint())
