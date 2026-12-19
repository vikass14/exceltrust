"""Offline tests using actual XLSX files, workspace leases and merge engine."""
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from exceltrust.exceptions import TransformationError, RetentionError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.models import ValidationResult, ValidationStatus
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, MergeInput
from exceltrust.orchestration.workbook_evidence import (
    REQUIRED_VALIDATION_CHECKS,
    WorkbookProcessingOutcome,
)


class TestBatchMerge(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = TemporaryWorkspace(Path(self.temp.name) / "work", "batch-test")
        self.workspace.__enter__()
        self.addCleanup(self.workspace.__exit__, None, None, None)
        self.processor = BatchMergeProcessor()

    def input(self, name, rows, *, title="Data", literal=True):
        target = self.workspace.file_path("processed", name)
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = title
        for row in rows:
            sheet.append(row)
            if literal:
                for cell in sheet[sheet.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
        workbook.save(target)
        workbook.close()
        evidence = WorkbookProcessingOutcome(
            source=target.with_name("original_" + name),
            destination=target,
            source_checksum="a" * 64,
            destination_checksum=sha256_file(target),
            source_size_bytes=target.stat().st_size,
            destination_size_bytes=target.stat().st_size,
            validation_results=tuple(
                ValidationResult(check_name=check, status=ValidationStatus.PASSED)
                for check in REQUIRED_VALIDATION_CHECKS
            ),
            can_publish=True,
            rejection_reasons=(),
        )
        return MergeInput(name, evidence)

    def merge(self, *items, **kwargs):
        return self.processor.merge(
            self.workspace, items, sheet_name="Data", **kwargs
        )

    def assert_unpublished(self):
        self.assertFalse(self.workspace.file_path("staging", "merged.xlsx").exists())
        self.assertEqual(list(self.workspace.directory("staging").iterdir()), [])

    def test_merge_preserves_values_rows_and_provenance(self):
        first = self.input("one.xlsx", [["id", "score"], ["001", 3], ["002", None]])
        second = self.input("two.xlsx", [["score", "id"], [3, "001"], [4, "003"]])
        hashes = [item.outcome.destination_checksum for item in (first, second)]
        artifact = self.merge(first, second)
        self.assertEqual(artifact.rows, 4)
        self.assertEqual(artifact.columns, 5)
        self.assertEqual(artifact.sha256, sha256_file(artifact.path))
        self.assertEqual(artifact.size_bytes, artifact.path.stat().st_size)
        self.assertEqual(artifact.result.data["id"].tolist(), ["001", "002", "001", "003"])
        self.assertEqual(artifact.result.data["_source_file"].tolist(),
                         ["one.xlsx", "one.xlsx", "two.xlsx", "two.xlsx"])
        self.assertEqual(artifact.result.data["_source_row"].tolist(), [1, 2, 1, 2])
        self.assertEqual(artifact.result.data["_source_sheet"].tolist(), ["Data"] * 4)
        self.assertEqual(len(artifact.result.duplicates), 2)
        self.assertEqual(artifact.result.report["input_rows"].tolist(), [2, 2])
        self.assertEqual([sha256_file(item.outcome.destination) for item in (first, second)], hashes)
        book = load_workbook(artifact.path, data_only=False)
        try:
            self.assertEqual(book["merged"]["A2"].value, "001")
            self.assertIsNone(book["merged"]["B3"].value)
        finally:
            book.close()

    def test_literal_formula_like_and_error_text(self):
        item = self.input("text.xlsx", [["id", "text"], [1, "=2+2"], [2, "#N/A"]])
        artifact = self.merge(item)
        workbook = load_workbook(artifact.path, data_only=False)
        try:
            for address, expected in [("B2", "=2+2"), ("B3", "#N/A")]:
                self.assertEqual(workbook["merged"][address].value, expected)
                self.assertEqual(workbook["merged"][address].data_type, "s")
        finally:
            workbook.close()

    def test_mixed_types(self):
        item = self.input("mixed.xlsx", [["id", "value"], [1, True],
                          [2, 0], [3, "0"], [4, datetime(2024, 1, 2)], [5, 1.25]])
        artifact = self.merge(item)
        self.assertEqual(artifact.rows, 5)
        self.assertIs(artifact.result.data.iloc[0, 1], True)

    def test_header_offset_and_blank_record(self):
        item = self.input("offset.xlsx", [["Report"], ["id"], [1], [None], [3]])
        artifact = self.merge(item, header_row=2)
        self.assertEqual(artifact.rows, 3)
        self.assertEqual(artifact.result.data["_source_row"].tolist(), [1, 2, 3])

    def test_rejected_candidate(self):
        item = self.input("rejected.xlsx", [["id"], [1]])
        item = replace(item, outcome=replace(item.outcome, can_publish=False))
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_missing_validation_check(self):
        item = self.input("missing_check.xlsx", [["id"], [1]])
        item = replace(item, outcome=replace(
            item.outcome, validation_results=item.outcome.validation_results[:-1]
        ))
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_warning_refused_even_if_flag_true(self):
        item = self.input("warning.xlsx", [["id"], [1]])
        warning = ValidationResult(check_name="extra", status=ValidationStatus.WARNING)
        item = replace(item, outcome=replace(
            item.outcome, validation_results=(*item.outcome.validation_results, warning)
        ))
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_modified_input(self):
        item = self.input("changed.xlsx", [["id"], [1]])
        with item.outcome.destination.open("ab") as stream:
            stream.write(b"modified")
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_same_size_corruption(self):
        item = self.input("changed.xlsx", [["id"], [1]])
        path = item.outcome.destination
        content = path.read_bytes()
        path.write_bytes(b"!" + content[1:])
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_outside_workspace(self):
        item = self.input("outside.xlsx", [["id"], [1]])
        outside = Path(self.temp.name) / "outside.xlsx"
        outside.write_bytes(item.outcome.destination.read_bytes())
        item = replace(item, outcome=replace(item.outcome, destination=outside))
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_link_rejected(self):
        item = self.input("link.xlsx", [["id"], [1]])
        source = item.outcome.destination
        target = source.with_name("target.xlsx")
        source.rename(target)
        source.symlink_to(target)
        with self.assertRaises(RetentionError):
            self.merge(item)
        self.assert_unpublished()

    def test_duplicate_input(self):
        item = self.input("one.xlsx", [["id"], [1]])
        with self.assertRaises(TransformationError):
            self.merge(item, item)
        self.assert_unpublished()

    def test_duplicate_source_label(self):
        first = self.input("one.xlsx", [["id"], [1]])
        second = replace(self.input("two.xlsx", [["id"], [2]]), source_file="ONE.xlsx")
        with self.assertRaises(TransformationError):
            self.merge(first, second)
        self.assert_unpublished()

    def test_schema_mismatch(self):
        first = self.input("one.xlsx", [["id"], [1]])
        second = self.input("two.xlsx", [["other"], [2]])
        with self.assertRaises(TransformationError):
            self.merge(first, second)
        self.assert_unpublished()

    def test_missing_sheet(self):
        item = self.input("wrong.xlsx", [["id"], [1]], title="Wrong")
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_bad_headers(self):
        for headers in (["id", "id"], ["id", None, "score"], ["_source_file"], [123]):
            with self.subTest(headers=headers):
                item = self.input("bad.xlsx", [headers, [1]])
                with self.assertRaises(TransformationError):
                    self.merge(item)
                self.assert_unpublished()

    def test_data_outside_header(self):
        item = self.input("outside_header.xlsx", [["id"], [1, 2]])
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_actual_formula_and_error_refused(self):
        for value in ("=1+1", "#DIV/0!"):
            with self.subTest(value=value):
                item = self.input("formula.xlsx", [["id"], [value]], literal=False)
                with self.assertRaises(TransformationError):
                    self.merge(item)
                self.assert_unpublished()

    def test_empty_inputs_and_header_only(self):
        with self.assertRaises(TransformationError):
            self.merge()
        item = self.input("empty.xlsx", [["id"]])
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_budget(self):
        self.processor = BatchMergeProcessor(max_cells=5)
        item = self.input("large.xlsx", [["id"], [1], [2]])
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assert_unpublished()

    def test_existing_output_unchanged(self):
        item = self.input("one.xlsx", [["id"], [1]])
        destination = self.workspace.file_path("staging", "merged.xlsx")
        destination.write_bytes(b"existing")
        with self.assertRaises(TransformationError):
            self.merge(item)
        self.assertEqual(destination.read_bytes(), b"existing")

    def test_output_validation_failure_cleans_temporary_file(self):
        item = self.input("one.xlsx", [["id"], [1]])
        with patch.object(self.processor, "_write_and_verify",
                          side_effect=TransformationError("simulated")):
            with self.assertRaises(TransformationError):
                self.merge(item)
        self.assert_unpublished()

    def test_changed_input_before_publication(self):
        item = self.input("one.xlsx", [["id"], [1]])
        write = self.processor._write_and_verify

        def mutate(path, data):
            write(path, data)
            with item.outcome.destination.open("ab") as stream:
                stream.write(b"changed")

        with patch.object(self.processor, "_write_and_verify", side_effect=mutate):
            with self.assertRaises(TransformationError):
                self.merge(item)
        self.assert_unpublished()


if __name__ == "__main__":
    main()
