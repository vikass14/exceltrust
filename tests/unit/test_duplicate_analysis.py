from datetime import datetime
from unittest import TestCase, main

from exceltrust.exceptions import TransformationError
from exceltrust.transformations.duplicates import DuplicateAnalyzer


class TestDuplicateAnalyzer(TestCase):
    columns = ("ID", "Visit", "Score", "_source_file", "_source_sheet", "_source_row")

    def row(self, identifier, visit, score, number, file="first.xlsx"):
        return (identifier, visit, score, file, "Data", number)

    def analyse(self, rows, keys=None):
        return DuplicateAnalyzer().analyse(self.columns, rows, key_columns=keys)

    def test_exact_duplicates_exclude_provenance(self):
        result = self.analyse([
            self.row("001", 1, 10, 1),
            self.row("001", 1, 10, 1, "second.xlsx"),
            self.row("002", 1, 10, 2),
        ])
        self.assertEqual(result.exact_groups[0].members, (0, 1))
        self.assertEqual(result.summary["exact_duplicate_rows"], 2)
        self.assertEqual(result.summary["exact_duplicate_groups"], 1)
        self.assertEqual(result.summary["exact_excess_rows"], 1)
        self.assertEqual(result.summary["rows_removed"], 0)
        self.assertIsNone(result.summary["key_duplicate_rows"])

    def test_composite_key_conflict_and_overlap(self):
        rows = [
            self.row("001", 1, 10, 1),
            self.row("001", 1, 10, 2),
            self.row("001", 1, 20, 3),
            self.row("001", 2, 10, 4),
        ]
        result = self.analyse(rows, ["ID", "Visit"])
        self.assertEqual(result.key_groups[0].classification, "conflicting_values")
        self.assertEqual(result.key_groups[0].members, (0, 1, 2))
        self.assertEqual(result.summary["key_conflict_rows"], 3)
        self.assertEqual(result.summary["exact_and_key_duplicate_rows"], 2)
        self.assertEqual(result.summary["unique_complete_key_rows"], 1)

    def test_subset_differs_from_full_row_comparison(self):
        rows = [self.row("A", 1, 10, 1), self.row("B", 1, 10, 2)]
        result = self.analyse(rows, ["Visit", "Score"])
        self.assertEqual(result.summary["exact_duplicate_rows"], 0)
        self.assertEqual(result.summary["key_duplicate_rows"], 2)
        self.assertEqual(result.summary["key_conflict_groups"], 1)

    def test_exact_key_match_group(self):
        result = self.analyse([self.row("A", 1, 9, i) for i in (1, 2)], ["ID"])
        self.assertEqual(result.key_groups[0].classification, "exact_match")
        self.assertEqual(result.summary["key_conflict_groups"], 0)

    def test_missing_keys_never_form_key_duplicate_group(self):
        result = self.analyse([
            self.row(None, 1, 9, 1),
            self.row(None, 1, 9, 2),
            self.row(" ", None, 9, 3),
            self.row("A", 1, 9, 4),
        ], ["ID", "Visit"])
        self.assertEqual(result.missing_keys, ((0, 1), (1, 1), (2, 2)))
        self.assertEqual(result.summary["exact_duplicate_rows"], 2)
        self.assertEqual(result.summary["missing_key_rows"], 3)
        self.assertEqual(result.summary["key_duplicate_rows"], 0)
        self.assertEqual(result.summary["unique_complete_key_rows"], 1)

    def test_type_aware_numeric_and_text_keys(self):
        values = [1, 1.0, True, "1", "001", False, 0]
        result = self.analyse([self.row(v, 1, 9, i) for i, v in enumerate(values, 1)], ["ID"])
        self.assertEqual(len(result.key_groups), 1)
        self.assertEqual(result.key_groups[0].members, (0, 1))
        self.assertEqual(result.summary["exact_duplicate_rows"], 2)

    def test_case_and_nonblank_whitespace_are_significant(self):
        values = ["ABC", "abc", "ABC ", " ABC"]
        result = self.analyse([self.row(v, 1, 9, i) for i, v in enumerate(values, 1)], ["ID"])
        self.assertFalse(result.key_groups)

    def test_datetime_distinct_from_text(self):
        rows = [self.row(datetime(2024, 1, 1), 1, 9, 1),
                self.row("2024-01-01", 1, 9, 2)]
        self.assertFalse(self.analyse(rows, ["ID"]).key_groups)

    def test_zero_and_false_are_not_missing(self):
        result = self.analyse([self.row(0, False, 9, 1)], ["ID", "Visit"])
        self.assertEqual(result.summary["complete_key_rows"], 1)
        self.assertFalse(result.missing_keys)

    def test_multiple_groups_ordered_by_first_appearance(self):
        result = self.analyse([
            self.row("B", 1, 9, 1), self.row("A", 1, 9, 2),
            self.row("A", 1, 9, 3), self.row("B", 1, 9, 4),
        ])
        self.assertEqual([g.members for g in result.exact_groups], [(0, 3), (1, 2)])
        self.assertEqual([g.group_id for g in result.exact_groups], [1, 2])

    def test_invalid_key_selection(self):
        for keys in ([], ["ID", "ID"], ["unknown"], ["_source_row"], "ID", 2, {"ID"}):
            with self.subTest(keys=keys), self.assertRaises(TransformationError):
                self.analyse([], keys)

    def test_invalid_provenance(self):
        for number in (0, -1, True, "1"):
            with self.subTest(number=number), self.assertRaises(TransformationError):
                self.analyse([self.row("A", 1, 9, number)])

    def test_duplicate_provenance_refused(self):
        with self.assertRaises(TransformationError):
            self.analyse([self.row("A", 1, 9, 1), self.row("B", 1, 9, 1)])

    def test_malformed_records(self):
        with self.assertRaises(TransformationError):
            self.analyse([("A", 1)])
        with self.assertRaises(TransformationError):
            self.analyse([self.row("A", 1, float("inf"), 1)])

    def test_invalid_schema(self):
        for columns in (("ID",), (*self.columns, "ID"), (*self.columns, "_duplicate_class")):
            with self.subTest(columns=columns), self.assertRaises(TransformationError):
                DuplicateAnalyzer().analyse(columns, [])

    def test_no_input_rows_has_zero_counts(self):
        result = self.analyse([], ["ID"])
        self.assertEqual(result.summary["total_rows"], 0)
        self.assertEqual(result.summary["missing_key_rows"], 0)
        self.assertEqual(result.summary["unique_complete_key_rows"], 0)

    def test_analysis_does_not_modify_input(self):
        rows = [self.row("A", 1, 9, 1), self.row("A", 1, 9, 2)]
        before = list(rows)
        self.analyse(rows, ["ID"])
        self.assertEqual(rows, before)


if __name__ == "__main__":
    main()
