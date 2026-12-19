"""Real XLSX layout extraction and conservative rejection tests."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from openpyxl import Workbook
from pydantic import ValidationError

from exceltrust.exceptions import TransformationError
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan
from exceltrust.orchestration.worksheet_layout import TableLayout, read_advanced_table


class TestWorksheetLayout(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.xlsx"

    def read(self, rows, merges=(), header=1, budget=10000, **layout):
        book = Workbook()
        try:
            for row in rows:
                book.active.append(row)
            for span in merges:
                book.active.merge_cells(span)
            book.save(self.path)
        finally:
            book.close()
        before = self.path.read_bytes()
        try:
            return read_advanced_table(
                self.path, "Sheet", header, TableLayout(**layout), budget
            )
        finally:
            self.assertEqual(before, self.path.read_bytes())

    def test_horizontal_and_vertical_header_merges(self):
        table = self.read(
            [["Report"], ["ID", "Spend", None], [None, "Jan", "Feb"],
             ["001", 10, 20], [None, None, None], ["002", 0, False]],
            ["A2:A3", "B2:C2"], header=2, header_rows=2,
        )
        self.assertEqual(list(table.columns), ["ID", "Spend | Jan", "Spend | Feb"])
        self.assertEqual(list(table.itertuples(index=False, name=None)),
                         [("001", 10, 20), (None, None, None), ("002", 0, False)])
        self.assertIs(table.iloc[2, 2], False)

    def test_explicit_rectangle_and_footer(self):
        table = self.read(
            [["Title"], ["meta", "ID", "Amount", "Notes"],
             ["meta", None, None, "ignored"], ["meta", "001", 5, "outside"],
             ["footer", "Totals", 5]],
            header=2, first_column=2, last_column=3, data_start_row=4, data_end_row=4,
        )
        self.assertEqual(list(table.columns), ["ID", "Amount"])
        self.assertEqual(list(table.itertuples(index=False, name=None)), [("001", 5)])

    def test_unmerged_blank_is_not_forward_filled(self):
        table = self.read([["Group", None], ["X", "Y"], [1, 2]], header_rows=2)
        self.assertEqual(list(table.columns), ["Group | X", "Y"])

    def test_three_levels_and_separator(self):
        table = self.read([["Group"], ["Period"], ["Metric"], [1]],
                          header_rows=3, header_separator=" / ")
        self.assertEqual(list(table.columns), ["Group / Period / Metric"])

    def test_duplicate_flattening_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["A", "A"], ["B", "B"], [1, 2]], header_rows=2)

    def test_reserved_header_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["_source_row"], [1]])

    def test_blank_column_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID", None, "X"], ["001", 1, 2]])

    def test_numeric_header_refused(self):
        with self.assertRaises(TransformationError):
            self.read([[2026], [1]])

    def test_data_spill_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID"], [1, 2]])

    def test_crossing_header_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID", "Group"], [1, None], [2, 3]], ["B1:B2"])

    def test_crossing_column_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID", "Group", None], [1, 2, 3]], ["B1:C1"], last_column=2)

    def test_merged_data_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID", "X"], [1, 2], [None, 3]], ["A2:A3"])

    def test_header_expansion_disabled(self):
        with self.assertRaises(TransformationError):
            self.read([["Group", None], ["X", "Y"], [1, 2]], ["A1:B1"],
                      header_rows=2, expand_merged_headers=False)

    def test_empty_anchor_refused(self):
        with self.assertRaises(TransformationError):
            self.read([[None, None], ["X", "Y"], [1, 2]], ["A1:B1"], header_rows=2)

    def test_gap_content_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID"], ["hidden"], [1]], data_start_row=3)

    def test_explicit_end_past_last_row_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["ID"], [1]], data_end_row=4)

    def test_formula_and_error_refused(self):
        for value in ("=1+1", "#DIV/0!"):
            with self.subTest(value=value), self.assertRaises(TransformationError):
                self.read([["ID"], [value]])

    def test_header_budget_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["A", "B"], ["X", "Y"], [1, 2]], header_rows=2, budget=3)

    def test_data_budget_refused(self):
        with self.assertRaises(TransformationError):
            self.read([["A", "B"], [1, 2]], budget=4)

    def test_dtd_refused_before_workbook_open(self):
        self.read([["ID"], [1]])
        copy = self.path.with_suffix(".tmp")
        with ZipFile(self.path) as source, ZipFile(copy, "w") as target:
            for member in source.infolist():
                data = source.read(member)
                if member.filename == "xl/worksheets/sheet1.xml":
                    data = b'<!DOCTYPE worksheet [<!ENTITY test "bad">]>' + data
                target.writestr(member, data)
        copy.replace(self.path)
        with self.assertRaises(TransformationError):
            read_advanced_table(self.path, "Sheet", 1, TableLayout(), 100)

    def test_layout_validation(self):
        for layout in ({"header_rows": True}, {"header_rows": 33}, {"first_column": 5, "last_column": 4},
                       {"data_start_row": 3, "data_end_row": 2}, {"header_separator": "\n"},
                       {"expand_merged_headers": 1}, {"unknown": 1}):
            with self.subTest(layout=layout), self.assertRaises(ValidationError):
                TableLayout(**layout)

    def test_plan_layout_and_backward_compatible_fingerprint(self):
        legacy = MultiWorksheetPlan.model_validate({"worksheets": [
            {"worksheet_id": "a", "sheet_name": "Sheet", "source_layouts": {
                "second.xlsx": {"sheet_name": "Other", "header_row": 2}}}]})
        payload = legacy.model_dump(mode="json")
        del payload["worksheets"][0]["table_layout"]
        del payload["worksheets"][0]["source_layouts"]["second.xlsx"]["table_layout"]
        expected = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()
        self.assertEqual(legacy.fingerprint(), expected)
        payload["worksheets"][0]["table_layout"] = {"header_rows": 2}
        advanced = MultiWorksheetPlan.model_validate(payload)
        self.assertNotEqual(advanced.fingerprint(), expected)
        self.assertIsNone(advanced.worksheets[0].source_layouts["second.xlsx"].table_layout)
        payload["worksheets"][0]["table_layout"]["data_start_row"] = 2
        with self.assertRaises(ValidationError):
            MultiWorksheetPlan.model_validate(payload)
