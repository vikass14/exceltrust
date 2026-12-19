"""Real processing, explicit harmonisation, merging and report generation."""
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
from exceltrust.orchestration.long_report import LongFormatProcessor
from exceltrust.orchestration.schema_report import SchemaReportProcessor
from exceltrust.orchestration.workbook_processor import WorkbookProcessor
from exceltrust.transformations.batch_harmonisation import HarmonisationPlan


class TestSchemaHarmonisationIntegration(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = TemporaryWorkspace(self.root / "work", "schema-test")
        self.workspace.__enter__()
        self.addCleanup(self.workspace.__exit__, None, None, None)
        config = PipelineConfig.model_validate({
            "source": {"type": "local", "local_path": str(self.root / "input")},
            "destination": {"type": "local", "use_source_folder": True},
            "processing": {"engine": "openpyxl", "values_only": True,
                           "recalculate_formulas": False, "allow_cached_formula_values": True},
        })
        self.processor = WorkbookProcessor(config)
        self.reporter = SchemaReportProcessor()
        self.originals = []

    def inputs(self):
        items = []
        fixtures = [
            ("a.xlsx", ["Participant", "Score A", "Score B", "Region"], [
                ("001", 10, None, "North"), ("002", 0, False, "South"),
            ]),
            ("b.xlsx", ["ID", "A", "B", "Status"], [
                ("001", 15, 20, "Active"), (None, 2, 3, "Closed"),
            ]),
        ]
        for name, headers, rows in fixtures:
            source = self.workspace.file_path("downloads", name)
            destination = self.workspace.file_path("processed", name)
            book = Workbook()
            book.active.title = "Data"
            book.active.append(headers)
            for row in rows:
                book.active.append(row)
            book.save(source)
            book.close()
            checksum = sha256_file(source)
            self.originals.append((source, checksum))
            outcome = self.processor.process(source, destination, expected_source_checksum=checksum)
            self.assertTrue(outcome.can_publish, outcome.rejection_reasons)
            items.append(MergeInput(name, outcome))
        return items

    def plan(self, **changes):
        kwargs = {
            "canonical_columns": ["ID", "score_a", "score_b", "optional"],
            "required_columns": ["ID", "score_a", "score_b"],
            "source_mappings": {
                "a.xlsx": {"Participant": "ID", "Score A": "score_a", "Score B": "score_b"},
                "b.xlsx": {"A": "score_a", "B": "score_b"},
            },
            "keep_unmapped": True,
        }
        kwargs.update(changes)
        return HarmonisationPlan(**kwargs)

    def merge(self):
        return BatchMergeProcessor().merge(self.workspace, self.inputs(), sheet_name="Data",
                                           harmonisation=self.plan())

    def report(self, artifact, **changes):
        return self.reporter.report(self.workspace, artifact, **changes)

    def assert_no_schema(self):
        self.assertFalse(self.workspace.file_path("staging", "schema.xlsx").exists())
        self.assertFalse(list(self.workspace.directory("staging").glob(".schema_*")))

    def test_end_to_end_schema_and_downstream_transforms(self):
        merged = self.merge()
        self.assertEqual(merged.rows, 4)
        self.assertEqual(merged.columns, 9)
        self.assertEqual(len(merged.column_mappings), 12)
        self.assertIn("union_missing_added", {m.status for m in merged.column_mappings})
        original_hash = merged.sha256

        schema = self.report(merged)
        duplicates = DuplicateReportProcessor().report(self.workspace, merged, key_columns=["ID"])
        long = LongFormatProcessor().reshape(
            self.workspace, merged, id_columns=["ID"], value_columns=["score_a", "score_b"]
        )
        self.assertEqual(long.rows, 8)
        self.assertEqual(duplicates.summary["key_duplicate_rows"], 2)
        self.assertEqual(schema.merged_sha256, original_hash)
        self.assertEqual(sha256_file(schema.path), schema.sha256)
        self.assertEqual(sha256_file(merged.path), original_hash)
        for source, checksum in self.originals:
            self.assertEqual(sha256_file(source), checksum)

        book = load_workbook(schema.path, data_only=False)
        try:
            self.assertEqual(book.sheetnames, ["schema", "source_coverage", "summary"])
            rows = list(book["schema"].values)
            named = {row[0]: dict(zip(rows[0], row, strict=True)) for row in rows[1:]}
            self.assertEqual(named["ID"]["unique_values"], 2)
            self.assertEqual(named["ID"]["missing"], 1)
            self.assertEqual(named["score_b"]["observed_type"], "mixed")
            self.assertEqual(named["optional"]["observed_type"], "empty")
            self.assertEqual(book["source_coverage"].max_row, 13)
        finally:
            book.close()

    def test_strict_default_still_rejects_schema_differences(self):
        with self.assertRaises(TransformationError):
            BatchMergeProcessor().merge(self.workspace, self.inputs(), sheet_name="Data")
        self.assertFalse(self.workspace.file_path("staging", "merged.xlsx").exists())

    def test_unmapped_columns_refused_without_permission(self):
        with self.assertRaises(TransformationError):
            BatchMergeProcessor().merge(self.workspace, self.inputs(), sheet_name="Data",
                                         harmonisation=self.plan(keep_unmapped=False))
        self.assertFalse(self.workspace.file_path("staging", "merged.xlsx").exists())

    def test_optional_padding_is_visible_in_merged_data(self):
        merged = self.merge()
        book = load_workbook(merged.path)
        try:
            rows = list(book["merged"].values)
            self.assertEqual(rows[0], ("ID", "score_a", "score_b", "optional", "Region", "Status",
                                      "_source_file", "_source_sheet", "_source_row"))
            self.assertEqual(rows[1][:6], ("001", 10, None, None, "North", None))
            self.assertEqual(rows[3][:6], ("001", 15, 20, None, None, "Active"))
            self.assertIs(rows[2][2], False)
        finally:
            book.close()

    def test_schema_reads_verified_file_not_mutable_dataframe(self):
        artifact = self.merge()
        artifact.result.data = artifact.result.data.iloc[0:0].copy()
        self.assertEqual(self.report(artifact).summary["total_rows"], 4)

    def test_modified_input_refused(self):
        artifact = self.merge()
        with artifact.path.open("ab") as stream:
            stream.write(b"modified")
        with self.assertRaises(TransformationError):
            self.report(artifact)
        self.assert_no_schema()

    def test_outside_workspace_refused(self):
        artifact = self.merge()
        outside = self.root / "outside.xlsx"
        outside.write_bytes(artifact.path.read_bytes())
        with self.assertRaises(TransformationError):
            self.report(replace(artifact, path=outside))
        self.assert_no_schema()

    def test_symlink_refused(self):
        artifact = self.merge()
        target = artifact.path.with_name("target.xlsx")
        artifact.path.rename(target)
        artifact.path.symlink_to(target)
        with self.assertRaises(RetentionError):
            self.report(artifact)
        self.assert_no_schema()

    def test_existing_report_not_overwritten(self):
        artifact = self.merge()
        path = self.workspace.file_path("staging", "schema.xlsx")
        path.write_bytes(b"existing")
        with self.assertRaises(TransformationError):
            self.report(artifact)
        self.assertEqual(path.read_bytes(), b"existing")

    def test_schema_report_budget(self):
        artifact = self.merge()
        self.reporter = SchemaReportProcessor(max_cells=60)
        with self.assertRaises(TransformationError):
            self.report(artifact)
        self.assert_no_schema()

    def test_output_failure_cleans_temp(self):
        artifact = self.merge()
        with patch.object(self.reporter, "_write_and_verify", side_effect=TransformationError("simulated")):
            with self.assertRaises(TransformationError):
                self.report(artifact)
        self.assert_no_schema()

    def test_changed_input_after_report_generation_refused(self):
        artifact = self.merge()
        write = self.reporter._write_and_verify

        def mutate(path, tables):
            write(path, tables)
            with artifact.path.open("ab") as stream:
                stream.write(b"changed")

        with patch.object(self.reporter, "_write_and_verify", side_effect=mutate):
            with self.assertRaises(TransformationError):
                self.report(artifact)
        self.assert_no_schema()


if __name__ == "__main__":
    main()
