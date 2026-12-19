from datetime import datetime
from unittest import TestCase, main
from unittest.mock import patch

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.schema import SchemaGenerator
from exceltrust.transformations.schema_profile import (
    SCHEMA_COLUMNS,
    COVERAGE_COLUMNS,
    ObservedSchemaProfiler,
)


class TestSchemaProfile(TestCase):
    columns = ("id", "value", "optional", "_source_file", "_source_sheet", "_source_row")

    def rows(self):
        return [
            ("001", True, None, "a.xlsx", "Data", 1),
            ("002", 1, None, "a.xlsx", "Data", 2),
            ("003", "1", None, "b.xlsx", "Data", 1),
            (None, None, None, "b.xlsx", "Data", 2),
        ]

    def profile(self, rows=None):
        return ObservedSchemaProfiler().profile(self.columns, self.rows() if rows is None else rows)

    def named(self, profile):
        return {row[0]: dict(zip(SCHEMA_COLUMNS, row, strict=True)) for row in profile.schema}

    def test_type_aware_uniqueness_and_missingness(self):
        result = self.named(self.profile())
        self.assertEqual(result["value"]["observed_type"], "mixed")
        self.assertEqual(result["value"]["observed_types"], "bool, number, text")
        self.assertEqual(result["value"]["unique_values"], 3)
        self.assertEqual(result["value"]["missing_percentage"], 25.0)
        self.assertFalse(result["id"]["is_observed_unique"])
        self.assertEqual(result["_source_row"]["role"], "provenance")

    def test_empty_column_and_summary(self):
        profile = self.profile()
        result = self.named(profile)
        self.assertEqual(result["optional"]["observed_type"], "empty")
        self.assertEqual(result["optional"]["non_missing"], 0)
        self.assertEqual(result["optional"]["missing_percentage"], 100)
        self.assertEqual(profile.summary["empty_business_columns"], 1)
        self.assertEqual(profile.summary["mixed_business_columns"], 1)
        self.assertEqual(profile.summary["source_worksheets"], 2)

    def test_source_coverage(self):
        profile = self.profile()
        rows = [dict(zip(COVERAGE_COLUMNS, row, strict=True)) for row in profile.source_coverage]
        self.assertEqual(len(rows), 6)
        match = next(row for row in rows if row["source_file"] == "b.xlsx" and row["column_name"] == "id")
        self.assertEqual(match["total_rows"], 2)
        self.assertEqual(match["non_missing"], 1)
        self.assertEqual(match["missing"], 1)

    def test_numeric_equivalence_and_zero_not_missing(self):
        result = self.named(self.profile([
            ("A", 1, None, "a.xlsx", "Data", 1),
            ("B", 1.0, None, "a.xlsx", "Data", 2),
            ("C", 0, None, "a.xlsx", "Data", 3),
        ]))
        self.assertEqual(result["value"]["observed_type"], "number")
        self.assertEqual(result["value"]["unique_values"], 2)
        self.assertEqual(result["value"]["missing"], 0)
        self.assertTrue(result["id"]["is_observed_unique"])

    def test_dates_distinct_from_text(self):
        result = self.named(self.profile([
            ("A", datetime(2024, 1, 1), None, "a.xlsx", "Data", 1),
            ("B", "2024-01-01", None, "a.xlsx", "Data", 2),
        ]))
        self.assertEqual(result["value"]["observed_types"], "datetime, text")
        self.assertEqual(result["value"]["unique_values"], 2)

    def test_literal_blank_string_is_observed_not_missing(self):
        result = self.named(self.profile([(" ", 0, None, "a.xlsx", "Data", 1)]))
        self.assertEqual(result["id"]["missing"], 0)
        self.assertEqual(result["id"]["observed_type"], "text")

    def test_no_sample_values_or_ranges(self):
        profile = self.profile()
        self.assertNotIn("001", str(profile.schema))
        self.assertNotIn("minimum", SCHEMA_COLUMNS)
        self.assertNotIn("maximum", SCHEMA_COLUMNS)

    def test_duplicate_provenance_rejected(self):
        with self.assertRaises(TransformationError):
            self.profile([self.rows()[0], self.rows()[0]])

    def test_invalid_schema_and_record_width(self):
        with self.assertRaises(TransformationError):
            ObservedSchemaProfiler().profile(("bad",), [("A",)])
        with self.assertRaises(TransformationError):
            self.profile([("A",)])

    def test_budget_rejected_before_engine(self):
        with patch.object(SchemaGenerator, "generate") as engine:
            with self.assertRaises(TransformationError):
                ObservedSchemaProfiler(max_cells=40).profile(self.columns, self.rows())
            engine.assert_not_called()

    def test_schema_engine_completeness_error_detected(self):
        original = SchemaGenerator.generate

        def changed(instance, *args, **kwargs):
            result = original(instance, *args, **kwargs)
            result.loc[0, "missing"] = 999
            return result

        with patch.object(SchemaGenerator, "generate", changed):
            with self.assertRaises(TransformationError):
                self.profile()


if __name__ == "__main__":
    main()
