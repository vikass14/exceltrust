from dataclasses import replace
from unittest import TestCase, main

from exceltrust.exceptions import TransformationError
from exceltrust.orchestration.batch_merge import BatchSourceEvidence
from exceltrust.orchestration.batch_report_evidence import verify_mapping_evidence
from exceltrust.orchestration.batch_reports import _check_tables, BatchReportsProcessor
from exceltrust.transformations.batch_harmonisation import ColumnMapping


class TestBatchReportEvidence(TestCase):
    def setUp(self):
        self.evidence = (
            BatchSourceEvidence("a.xlsx", "Data", "a_values.xlsx", "a"*64, "b"*64,
                                100, 100, 2, ("ID", "Age"), 1,
                                (("check", "passed", "info"),)),
        )
        self.columns = ("id", "age", "optional", "_source_file", "_source_sheet", "_source_row")
        self.mappings = (
            ColumnMapping("a.xlsx", "Data", "ID", "id", "mapped"),
            ColumnMapping("a.xlsx", "Data", "Age", "age", "mapped"),
            ColumnMapping("a.xlsx", "Data", None, "optional", "missing_added"),
        )

    def verify(self, mappings):
        return verify_mapping_evidence(self.evidence, mappings, self.columns)

    def test_valid_mapping_coverage(self):
        self.verify(self.mappings)

    def test_missing_original_or_target_refused(self):
        with self.assertRaises(TransformationError):
            self.verify(self.mappings[:-1])

    def test_repeated_target_refused(self):
        with self.assertRaises(TransformationError):
            self.verify((*self.mappings, self.mappings[0]))

    def test_false_padding_refused(self):
        bad = replace(self.mappings[2], source_column="Age")
        with self.assertRaises(TransformationError):
            self.verify((*self.mappings[:2], bad))

    def test_unknown_status_refused(self):
        bad = replace(self.mappings[0], status="invented")
        with self.assertRaises(TransformationError):
            self.verify((bad, *self.mappings[1:]))

    def test_false_unchanged_status_refused(self):
        bad = replace(self.mappings[0], status="unchanged")
        with self.assertRaises(TransformationError):
            self.verify((bad, *self.mappings[1:]))

    def test_wrong_source_refused(self):
        bad = replace(self.mappings[0], source_file="missing.xlsx")
        with self.assertRaises(TransformationError):
            self.verify((bad, *self.mappings[1:]))

    def test_provenance_target_refused(self):
        bad = replace(self.mappings[0], target_column="_source_file")
        with self.assertRaises(TransformationError):
            self.verify((bad, *self.mappings[1:]))

    def test_total_cell_budget_includes_headers(self):
        tables = {"one": (("a", "b"), [(1, 2)]), "two": (("x",), [(3,)])}
        self.assertEqual(_check_tables(tables, 6), 6)
        with self.assertRaises(TransformationError):
            _check_tables(tables, 5)

    def test_invalid_budget_refused(self):
        for budget in (0, -1, True, 1.5):
            with self.subTest(budget=budget), self.assertRaises(TransformationError):
                BatchReportsProcessor(max_cells=budget)


if __name__ == "__main__":
    main()
