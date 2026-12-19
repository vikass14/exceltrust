"""Real offline WorkbookProcessor -> batch merge -> long-format report."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import pandas as pd
from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import TransformationError, RetentionError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import BatchMergeArtifact, BatchMergeProcessor, MergeInput
from exceltrust.orchestration.duplicate_report import DuplicateReportProcessor
from exceltrust.orchestration.long_report import LongFormatProcessor
from exceltrust.orchestration.workbook_processor import WorkbookProcessor
from exceltrust.transformations.merging import DataMerger


class TestLongReportIntegration(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = TemporaryWorkspace(self.root / "work", "long-test")
        self.workspace.__enter__()
        self.addCleanup(self.workspace.__exit__, None, None, None)
        config = PipelineConfig.model_validate({
            "source": {"type": "local", "local_path": str(self.root / "input")},
            "destination": {"type": "local", "use_source_folder": True},
            "processing": {"engine": "openpyxl", "values_only": True,
                           "recalculate_formulas": False, "allow_cached_formula_values": True},
        })
        self.processor = WorkbookProcessor(config)
        self.long = LongFormatProcessor()
        self.originals = []

    def merge(self):
        items = []
        for number, rows in enumerate(
            [[("001", "North", 10, None), ("002", "South", 0, False)],
             [("001", "West", 15, 20), (None, "North", 2, 3)]], 1
        ):
            name = f"source_{number}.xlsx"
            source = self.workspace.file_path("downloads", name)
            candidate = self.workspace.file_path("processed", name)
            book = Workbook()
            book.active.title = "Data"
            book.active.append(["ID", "Region", "ScoreA", "ScoreB"])
            for row in rows:
                book.active.append(row)
            book.save(source)
            book.close()
            checksum = sha256_file(source)
            self.originals.append((source, checksum))
            outcome = self.processor.process(source, candidate, expected_source_checksum=checksum)
            self.assertTrue(outcome.can_publish, outcome.rejection_reasons)
            items.append(MergeInput(name, outcome))
        return BatchMergeProcessor().merge(self.workspace, items, sheet_name="Data")

    def reshape(self, merged, **changes):
        options = {"id_columns": ["ID"], "value_columns": ["ScoreA", "ScoreB"]}
        options.update(changes)
        return self.long.reshape(self.workspace, merged, **options)

    def assert_no_report(self):
        self.assertFalse(self.workspace.file_path("staging", "long.xlsx").exists())
        self.assertFalse(list(self.workspace.directory("staging").glob(".long_*")))

    def test_end_to_end_preserves_merged_and_original_workbooks(self):
        merged = self.merge()
        duplicate = DuplicateReportProcessor().report(self.workspace, merged, key_columns=["ID"])
        artifact = self.reshape(merged)
        self.assertEqual(artifact.rows, 8)
        self.assertEqual(artifact.columns, 7)
        self.assertEqual(artifact.summary["missing_identifier_source_rows"], 1)
        self.assertEqual(artifact.summary["missing_measurement_values"], 1)
        self.assertEqual(sha256_file(artifact.path), artifact.sha256)
        self.assertEqual(artifact.merged_sha256, merged.sha256)
        self.assertEqual(sha256_file(merged.path), merged.sha256)
        self.assertEqual(sha256_file(duplicate.path), duplicate.sha256)
        for source, checksum in self.originals:
            self.assertEqual(sha256_file(source), checksum)
        book = load_workbook(artifact.path, data_only=False)
        try:
            self.assertEqual(book.sheetnames, ["long", "summary", "column_roles"])
            rows = list(book["long"].values)
            self.assertEqual(rows[0], ("ID", "Region", "_source_file", "_source_sheet",
                                      "_source_row", "variable", "value"))
            self.assertEqual(rows[1], ("001", "North", "source_1.xlsx", "Data", 1, "ScoreA", 10))
            self.assertIsNone(rows[5][-1])
            self.assertIs(rows[6][-1], False)
            self.assertIsNone(rows[4][0])
            roles = dict(list(book["column_roles"].values)[1:])
            self.assertEqual(roles["Region"], "context")
            self.assertEqual(roles["ScoreA"], "measurement")
        finally:
            book.close()

    def test_single_measure_custom_names(self):
        artifact = self.reshape(self.merge(), value_columns=["ScoreA"],
                                variable_name="measure", value_name="observed")
        self.assertEqual(artifact.rows, 4)
        book = load_workbook(artifact.path)
        try:
            headers = list(book["long"].values)[0]
            self.assertIn("ScoreB", headers)
            self.assertEqual(headers[-2:], ("measure", "observed"))
        finally:
            book.close()

    def test_literal_formula_like_text_preserved(self):
        # Use the existing merge writer to test this stage independently of
        # formula-cache/engine limitations of source workbook conversion.
        data = pd.DataFrame({"ID": ["001"], "ScoreA": ["=1+1"], "ScoreB": ["#N/A"]}, dtype=object)
        result = DataMerger().append({("source.xlsx", "Data"): data})
        path = self.workspace.file_path("staging", "merged.xlsx")
        BatchMergeProcessor._write_and_verify(path, result.data)
        merged = BatchMergeArtifact(path, sha256_file(path), path.stat().st_size, 1, 6, result)
        artifact = self.reshape(merged)
        book = load_workbook(artifact.path, data_only=False)
        try:
            sheet = book["long"]
            self.assertEqual(sheet["F2"].value, "=1+1")
            self.assertEqual(sheet["F2"].data_type, "s")
            self.assertEqual(sheet["F3"].value, "#N/A")
            self.assertEqual(sheet["F3"].data_type, "s")
        finally:
            book.close()

    def test_ignores_mutable_in_memory_merge_result(self):
        merged = self.merge()
        merged.result.data = merged.result.data.iloc[0:0].copy()
        self.assertEqual(self.reshape(merged).rows, 8)

    def test_invalid_selection_creates_no_report(self):
        with self.assertRaises(TransformationError):
            self.reshape(self.merge(), value_columns=["not_a_column"])
        self.assert_no_report()

    def test_input_fingerprint_mismatch(self):
        merged = self.merge()
        with merged.path.open("ab") as stream:
            stream.write(b"modified")
        with self.assertRaises(TransformationError):
            self.reshape(merged)
        self.assert_no_report()

    def test_evidence_shape_mismatch(self):
        merged = self.merge()
        with self.assertRaises(TransformationError):
            self.reshape(replace(merged, rows=merged.rows + 1))
        self.assert_no_report()

    def test_outside_workspace_refused(self):
        merged = self.merge()
        outside = self.root / "outside.xlsx"
        outside.write_bytes(merged.path.read_bytes())
        with self.assertRaises(TransformationError):
            self.reshape(replace(merged, path=outside))
        self.assert_no_report()

    def test_symlink_refused(self):
        merged = self.merge()
        target = merged.path.with_name("target.xlsx")
        merged.path.rename(target)
        merged.path.symlink_to(target)
        with self.assertRaises(RetentionError):
            self.reshape(merged)
        self.assert_no_report()

    def test_existing_output_unchanged(self):
        merged = self.merge()
        path = self.workspace.file_path("staging", "long.xlsx")
        path.write_bytes(b"existing")
        with self.assertRaises(TransformationError):
            self.reshape(merged)
        self.assertEqual(path.read_bytes(), b"existing")

    def test_output_budget(self):
        merged = self.merge()
        self.long = LongFormatProcessor(max_cells=60)
        with self.assertRaises(TransformationError):
            self.reshape(merged)
        self.assert_no_report()

    def test_output_verification_failure_cleans_temp(self):
        merged = self.merge()
        with patch.object(self.long, "_write_and_verify", side_effect=TransformationError("simulated")):
            with self.assertRaises(TransformationError):
                self.reshape(merged)
        self.assert_no_report()

    def test_input_changed_during_report_generation(self):
        merged = self.merge()
        write = self.long._write_and_verify

        def mutate(path, tables):
            write(path, tables)
            with merged.path.open("ab") as stream:
                stream.write(b"modified")

        with patch.object(self.long, "_write_and_verify", side_effect=mutate):
            with self.assertRaises(TransformationError):
                self.reshape(merged)
        self.assert_no_report()


if __name__ == "__main__":
    main()
