"""Bounded structural diagnostics do not disclose observed source labels."""
import json
from unittest import TestCase

from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan
from exceltrust.orchestration.workbook_compatibility import _check_columns, _source_set


class TestWorkbookCompatibility(TestCase):
    def plan(self, **worksheet):
        return MultiWorksheetPlan.model_validate({
            "worksheets": [{"worksheet_id": "records", "sheet_name": "Data", **worksheet}]
        })

    def test_explicit_missing_source_is_redacted(self):
        plan = self.plan(include_sources=["declared.xlsx"])
        result, selected = _source_set(plan, ("private.xlsx",), False)
        self.assertIsNone(selected)
        self.assertEqual(result["missing_declared_count"], 1)
        self.assertEqual(result["unexpected_count"], 1)
        self.assertNotIn(".xlsx", json.dumps(result))
        result, selected = _source_set(plan, ("private.xlsx",), True)
        self.assertIn("declared.xlsx", json.dumps(result))
        self.assertNotIn("private.xlsx", json.dumps(result))

    def test_case_insensitive_duplicate_sources(self):
        result, selected = _source_set(self.plan(), ("Data.xlsx", "data.xlsx"), False)
        self.assertIsNone(selected)
        self.assertEqual(result["duplicate_label_count"], 1)

    def test_unbound_plan_does_not_flag_extra_workbooks(self):
        result, selected = _source_set(self.plan(), ("a.xlsx", "b.xlsx"), False)
        self.assertEqual(selected["records"], ("a.xlsx", "b.xlsx"))
        self.assertIsNone(result["unexpected_count"])
        self.assertTrue(result["matched"])

    def test_strict_schema_mismatch_counts_only(self):
        _, issues = _check_columns(self.plan().worksheets[0], "a.xlsx",
                                   ["ID", "PrivateField"], {"ID", "Amount"}, True)
        self.assertEqual(issues, [{"code": "strict_schema_mismatch", "severity": "error",
                                  "missing_count": 1, "extra_count": 1}])

    def test_optional_and_retained_extra_columns_warn(self):
        sheet = self.plan(harmonisation={"canonical_columns": ["ID", "Amount"],
                                         "required_columns": ["ID"],
                                         "keep_unmapped": True}).worksheets[0]
        schema, issues = _check_columns(sheet, "a.xlsx", ["ID", "PrivateField"], None, True)
        self.assertEqual(schema, {"ID", "Amount", "PrivateField"})
        self.assertTrue(all(item["severity"] == "warning" for item in issues))
        self.assertNotIn("PrivateField", json.dumps(issues))
        self.assertIn("Amount", json.dumps(issues))

    def test_mapping_collision_and_absent_mapping(self):
        sheet = self.plan(harmonisation={"canonical_columns": ["ID", "Amount"],
                                         "required_columns": ["ID", "Amount"],
                                         "source_mappings": {"a.xlsx": {"LegacyID": "ID", "Cost": "Amount"}}}
                          ).worksheets[0]
        _, issues = _check_columns(sheet, "a.xlsx", ["ID", "LegacyID"], None, False)
        self.assertEqual({i["code"] for i in issues}, {
            "mapping_source_missing", "mapping_target_collision", "required_columns_missing"})
