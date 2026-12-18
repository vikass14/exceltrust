"""Offline real workbook processing, merge, duplicate diagnostics and staging."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import TransformationError, RetentionError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, MergeInput
from exceltrust.orchestration.duplicate_report import DuplicateReportProcessor
from exceltrust.orchestration.workbook_processor import WorkbookProcessor


class TestDuplicateReportIntegration(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = TemporaryWorkspace(self.root / "work", "duplicate-test")
        self.workspace.__enter__()
        self.addCleanup(self.workspace.__exit__, None, None, None)
        config = PipelineConfig.model_validate({
            "source": {"type": "local", "local_path": str(self.root / "input")},
            "destination": {"type": "local", "use_source_folder": True},
            "processing": {"engine": "openpyxl", "values_only": True,
                           "recalculate_formulas": False, "allow_cached_formula_values": True},
        })
        self.processor = WorkbookProcessor(config)
        self.reporter = DuplicateReportProcessor()
        self.originals = []

    def merge(self, rows=None):
        if rows is None:
            rows = [[("001", 1, 10), ("002", 1, 15), (None, 1, 3)],
                    [("001", 1, 10), ("001", 1, 20), (None, 1, 3)]]
        inputs = []
        for index, entries in enumerate(rows, 1):
            filename = f"source_{index}.xlsx"
            source = self.workspace.file_path("downloads", filename)
            target = self.workspace.file_path("processed", filename)
            book = Workbook()
            sheet = book.active
            sheet.title = "Data"
            sheet.append(["ID", "Visit", "Score"])
            for entry in entries:
                sheet.append(entry)
                # Set formula-looking synthetic strings to literal text.
                for cell in sheet[sheet.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
            book.save(source)
            book.close()
            self.originals.append((source, sha256_file(source)))
            outcome = self.processor.process(source, target, expected_source_checksum=sha256_file(source))
            self.assertTrue(outcome.can_publish, outcome.rejection_reasons)
            inputs.append(MergeInput(filename, outcome))
        return BatchMergeProcessor().merge(self.workspace, inputs, sheet_name="Data")

    def report(self, merged, **kwargs):
        return self.reporter.report(self.workspace, merged, **kwargs)

    def assert_no_report(self):
        self.assertFalse(self.workspace.file_path("staging", "duplicates.xlsx").exists())
        self.assertFalse(list(self.workspace.directory("staging").glob(".duplicates_*")))

    def test_end_to_end_report_preserves_inputs(self):
        merged = self.merge()
        original_hash = merged.sha256
        artifact = self.report(merged, key_columns=["ID", "Visit"])
        self.assertEqual(artifact.summary["total_rows"], 6)
        self.assertEqual(artifact.summary["exact_duplicate_groups"], 2)
        self.assertEqual(artifact.summary["exact_duplicate_rows"], 4)
        self.assertEqual(artifact.summary["key_duplicate_rows"], 3)
        self.assertEqual(artifact.summary["missing_key_rows"], 2)
        self.assertEqual(artifact.summary["key_conflict_rows"], 3)
        self.assertEqual(artifact.summary["rows_removed"], 0)
        self.assertEqual(sha256_file(artifact.path), artifact.sha256)
        self.assertEqual(artifact.merged_sha256, original_hash)
        self.assertEqual(sha256_file(merged.path), original_hash)
        for path, checksum in self.originals:
            self.assertEqual(sha256_file(path), checksum)
        book = load_workbook(artifact.path, data_only=False)
        try:
            self.assertEqual(book.sheetnames, [
                "summary", "key_columns", "exact_duplicates", "key_duplicates", "missing_keys"
            ])
            records = list(book["key_duplicates"].values)
            self.assertEqual(records[1][:6], ("001", 1, 10, "source_1.xlsx", "Data", 1))
            self.assertEqual(records[-1][-1], "conflicting_values")
            self.assertEqual(book["missing_keys"].max_row, 3)
            self.assertEqual(list(book["key_columns"].values), [("column",), ("ID",), ("Visit",)])
        finally:
            book.close()

    def test_exact_only_mode_has_header_only_key_sheets(self):
        artifact = self.report(self.merge())
        self.assertFalse(artifact.summary["key_analysis_enabled"])
        self.assertIsNone(artifact.summary["missing_key_rows"])
        book = load_workbook(artifact.path)
        try:
            self.assertEqual(book["key_duplicates"].max_row, 1)
            self.assertEqual(book["missing_keys"].max_row, 1)
        finally:
            book.close()

    def test_clean_data_report(self):
        artifact = self.report(self.merge([[("A", 1, 1), ("B", 1, 1)]]), key_columns=["ID"])
        self.assertEqual(artifact.summary["exact_duplicate_rows"], 0)
        self.assertEqual(artifact.summary["key_duplicate_rows"], 0)
        book = load_workbook(artifact.path)
        try:
            self.assertEqual(book["exact_duplicates"].max_row, 1)
            self.assertEqual(book["key_duplicates"].max_row, 1)
        finally:
            book.close()

    def test_literal_formula_like_report_text(self):
        # Existing workbook conversion may reinterpret literal formula text;
        # use a verified staged workbook from BatchMergeProcessor's writer
        # to exercise report output safety independently of that older engine.
        import pandas as pd
        from exceltrust.orchestration.batch_merge import BatchMergeArtifact
        from exceltrust.transformations.merging import DataMerger

        data = pd.DataFrame({"ID": ["=1+1", "=1+1"], "Score": ["#N/A", "#N/A"]}, dtype=object)
        result = DataMerger().append({("source.xlsx", "Data"): data})
        path = self.workspace.file_path("staging", "merged.xlsx")
        BatchMergeProcessor._write_and_verify(path, result.data)
        artifact = self.report(
            BatchMergeArtifact(path, sha256_file(path), path.stat().st_size, 2, 5, result),
            key_columns=["ID"],
        )
        book = load_workbook(artifact.path, data_only=False)
        try:
            for name in ("exact_duplicates", "key_duplicates"):
                sheet = book[name]
                self.assertEqual(sheet["A2"].value, "=1+1")
                self.assertEqual(sheet["A2"].data_type, "s")
                self.assertEqual(sheet["B2"].data_type, "s")
        finally:
            book.close()

    def test_report_ignores_mutable_in_memory_merge_result(self):
        merged = self.merge()
        merged.result.data = merged.result.data.iloc[0:0].copy()
        artifact = self.report(merged, key_columns=["ID"])
        self.assertEqual(artifact.summary["total_rows"], 6)

    def test_modified_merge_refused(self):
        merged = self.merge()
        with merged.path.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaises(TransformationError):
            self.report(merged)
        self.assert_no_report()

    def test_shape_evidence_mismatch(self):
        merged = self.merge()
        with self.assertRaises(TransformationError):
            self.report(replace(merged, rows=merged.rows + 1))
        self.assert_no_report()

    def test_outside_workspace_refused(self):
        merged = self.merge()
        outside = self.root / "outside.xlsx"
        outside.write_bytes(merged.path.read_bytes())
        with self.assertRaises(TransformationError):
            self.report(replace(merged, path=outside))
        self.assert_no_report()

    def test_symlink_refused(self):
        merged = self.merge()
        target = merged.path.with_name("target.xlsx")
        merged.path.rename(target)
        merged.path.symlink_to(target)
        with self.assertRaises(RetentionError):
            self.report(merged)
        self.assert_no_report()

    def test_existing_output_never_overwritten(self):
        merged = self.merge()
        destination = self.workspace.file_path("staging", "duplicates.xlsx")
        destination.write_bytes(b"existing")
        with self.assertRaises(TransformationError):
            self.report(merged)
        self.assertEqual(destination.read_bytes(), b"existing")

    def test_invalid_key_refused_before_writing(self):
        with self.assertRaises(TransformationError):
            self.report(self.merge(), key_columns=["missing"])
        self.assert_no_report()

    def test_report_output_budget(self):
        merged = self.merge()
        self.reporter = DuplicateReportProcessor(max_cells=60)
        with self.assertRaises(TransformationError):
            self.report(merged, key_columns=["ID", "Visit"])
        self.assert_no_report()

    def test_failure_removes_temporary_report(self):
        merged = self.merge()
        with patch.object(self.reporter, "_write_and_verify", side_effect=TransformationError("simulated")):
            with self.assertRaises(TransformationError):
                self.report(merged)
        self.assert_no_report()

    def test_merge_changed_after_report_generation(self):
        merged = self.merge()
        write = self.reporter._write_and_verify

        def mutate(path, tables):
            write(path, tables)
            with merged.path.open("ab") as stream:
                stream.write(b"changed")

        with patch.object(self.reporter, "_write_and_verify", side_effect=mutate):
            with self.assertRaises(TransformationError):
                self.report(merged)
        self.assert_no_report()


if __name__ == "__main__":
    main()
