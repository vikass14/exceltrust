"""Real workbook processing, harmonisation, merge and complete local report set."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import TransformationError, RetentionError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.publication import AtomicPublisher, PublicationError
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, MergeInput
from exceltrust.orchestration.batch_reports import BatchReportsProcessor, REPORT_NAMES
from exceltrust.orchestration.duplicate_report import DuplicateReportProcessor
from exceltrust.orchestration.long_report import LongFormatProcessor
from exceltrust.orchestration.schema_report import SchemaReportProcessor
from exceltrust.orchestration.workbook_processor import WorkbookProcessor
from exceltrust.transformations.batch_harmonisation import HarmonisationPlan


class TestBatchReportsIntegration(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = TemporaryWorkspace(self.root / "work", "reports-test")
        self.workspace.__enter__()
        self.addCleanup(self.workspace.__exit__, None, None, None)
        config = PipelineConfig.model_validate({
            "source": {"type": "local", "local_path": str(self.root / "input")},
            "destination": {"type": "local", "use_source_folder": True},
            "processing": {"engine": "openpyxl", "values_only": True,
                           "recalculate_formulas": False, "allow_cached_formula_values": True},
        })
        self.processor = WorkbookProcessor(config)
        self.reporter = BatchReportsProcessor()
        self.originals = []

    def prepare(self, *, all_derived=False):
        items = []
        for name, headers, rows in [
            ("a.xlsx", ["Participant", "Score A", "Score B"], [
                ("001", 10, None), ("002", 0, False),
            ]),
            ("b.xlsx", ["ID", "A", "B"], [
                ("001", 15, 20), (None, 2, 3),
            ]),
        ]:
            source = self.workspace.file_path("downloads", name)
            target = self.workspace.file_path("processed", name)
            book = Workbook()
            book.active.title = "Data"
            book.active.append(headers)
            for row in rows:
                book.active.append(row)
            if name == "a.xlsx":
                sheet = book.create_sheet("Additional Notes")
                sheet["B3"] = "Synthetic private note"
                sheet["C5"] = 0
                sheet["D5"] = False
                book.create_sheet("Case Study")  # deliberately empty
            else:
                book.create_sheet("Additional Notes")["A1"] = "Other private note"
            book.save(source)
            book.close()
            checksum = sha256_file(source)
            self.originals.append((source, checksum))
            outcome = self.processor.process(source, target, expected_source_checksum=checksum)
            self.assertTrue(outcome.can_publish, outcome.rejection_reasons)
            items.append(MergeInput(name, outcome))

        plan = HarmonisationPlan(
            canonical_columns=["ID", "score_a", "score_b", "optional"],
            required_columns=["ID", "score_a", "score_b"],
            source_mappings={
                "a.xlsx": {"Participant": "ID", "Score A": "score_a", "Score B": "score_b"},
                "b.xlsx": {"A": "score_a", "B": "score_b"},
            },
        )
        merged = BatchMergeProcessor().merge(self.workspace, items, sheet_name="Data",
                                            harmonisation=plan)
        derived = {}
        if all_derived:
            derived["duplicates"] = DuplicateReportProcessor().report(
                self.workspace, merged, key_columns=["ID"]
            )
            derived["long"] = LongFormatProcessor().reshape(
                self.workspace, merged, id_columns=["ID"], value_columns=["score_a", "score_b"]
            )
            derived["schema"] = SchemaReportProcessor().report(self.workspace, merged)
        return merged, items, derived

    def report(self, merged, items, **options):
        return self.reporter.report(self.workspace, merged, items, **options)

    def assert_no_reports(self):
        for name in REPORT_NAMES.values():
            self.assertFalse(self.workspace.file_path("staging", name).exists())
        self.assertFalse(list(self.workspace.directory("staging").glob(".batch_report_*")))

    @staticmethod
    def rows(path, sheet):
        book = load_workbook(path, read_only=True, data_only=False)
        try:
            return list(book[sheet].values)
        finally:
            book.close()

    def test_full_report_set_reconciles_artifacts_and_notes(self):
        merged, items, derived = self.prepare(all_derived=True)
        result = self.report(merged, items, **derived, notes_sheets=["Additional Notes", "Case Study"])
        self.assertEqual(result.summary["merged_rows"], 4)
        self.assertEqual(result.summary["input_rows"], 4)
        self.assertEqual(result.summary["rows_removed"], 0)
        self.assertEqual(result.summary["extracted_note_cells"], 4)
        self.assertEqual(result.summary["remote_publication"], "not_attempted")
        for artifact in (result.mapping, result.notes, result.processing):
            self.assertEqual(sha256_file(artifact.path), artifact.sha256)
            self.assertEqual(artifact.merged_sha256, merged.sha256)
        for source, checksum in self.originals:
            self.assertEqual(sha256_file(source), checksum)
        self.assertEqual(sha256_file(merged.path), merged.sha256)

        mapping = self.rows(result.mapping.path, "mappings")
        self.assertIn(("a.xlsx", "Data", "Participant", "ID", "mapped"), mapping)
        self.assertIn(("a.xlsx", "Data", None, "optional", "missing_added"), mapping)
        note_cells = self.rows(result.notes.path, "notes_cells")
        self.assertIn(("a.xlsx", "Additional Notes", 3, 2, "Synthetic private note"), note_cells)
        self.assertEqual(note_cells[2][-1], 0)
        self.assertIs(note_cells[3][-1], False)
        coverage = self.rows(result.notes.path, "notes_coverage")
        self.assertIn(("a.xlsx", "Case Study", "empty", 0), coverage)
        self.assertIn(("b.xlsx", "Case Study", "missing", 0), coverage)
        self.assertNotIn("Synthetic private note", str(self.rows(result.notes.path, "processing_notes")))
        artifacts = {row[0]: row for row in self.rows(result.processing.path, "artifacts")[1:]}
        self.assertEqual(artifacts["mapping"][3], result.mapping.sha256)
        self.assertEqual(artifacts["notes"][3], result.notes.sha256)
        self.assertEqual(artifacts["duplicates"][3], derived["duplicates"].sha256)
        self.assertEqual(artifacts["processing"][2], "self_digest_excluded")
        self.assertIsNone(artifacts["processing"][3])
        self.assertEqual(len(self.rows(result.processing.path, "input_files")), 3)

    def test_no_notes_extracted_by_default(self):
        merged, items, _ = self.prepare()
        result = self.report(merged, items)
        self.assertEqual(len(self.rows(result.notes.path, "notes_cells")), 1)
        self.assertEqual(result.summary["extracted_note_cells"], 0)
        artifacts = self.rows(result.processing.path, "artifacts")
        self.assertIn(("duplicates", None, "not_requested", None, None, merged.sha256), artifacts)

    def test_missing_required_notes_refused(self):
        merged, items, _ = self.prepare()
        with self.assertRaises(TransformationError):
            self.report(merged, items, notes_sheets=["Case Study"], require_notes=True)
        self.assert_no_reports()

    def test_invalid_notes_selection_refused(self):
        merged, items, _ = self.prepare()
        with self.assertRaises(TransformationError):
            self.report(merged, items, notes_sheets="Additional Notes")
        self.assert_no_reports()

    def test_missing_input_refused(self):
        merged, items, _ = self.prepare()
        with self.assertRaises(TransformationError):
            self.report(merged, items[:-1])
        self.assert_no_reports()

    def test_reordered_input_refused(self):
        merged, items, _ = self.prepare()
        with self.assertRaises(TransformationError):
            self.report(merged, list(reversed(items)))
        self.assert_no_reports()

    def test_modified_candidate_refused(self):
        merged, items, _ = self.prepare()
        with items[0].outcome.destination.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaises(TransformationError):
            self.report(merged, items)
        self.assert_no_reports()

    def test_mutable_merge_dataframe_ignored(self):
        merged, items, _ = self.prepare()
        merged.result.data = merged.result.data.iloc[0:0].copy()
        self.assertEqual(self.report(merged, items).summary["merged_rows"], 4)

    def test_tampered_mapping_swapping_targets_refused(self):
        merged, items, _ = self.prepare()
        mappings = list(merged.column_mappings)
        mappings[0] = replace(mappings[0], target_column="score_a")
        mappings[1] = replace(mappings[1], target_column="ID")
        with self.assertRaises(TransformationError):
            self.report(replace(merged, column_mappings=tuple(mappings)), items)
        self.assert_no_reports()

    def test_missing_mapping_evidence_refused(self):
        merged, items, _ = self.prepare()
        with self.assertRaises(TransformationError):
            self.report(replace(merged, column_mappings=()), items)
        self.assert_no_reports()

    def test_modified_upstream_report_refused(self):
        merged, items, derived = self.prepare(all_derived=True)
        with derived["schema"].path.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaises(TransformationError):
            self.report(merged, items, **derived)
        self.assert_no_reports()

    def test_mutable_upstream_summary_refused(self):
        merged, items, derived = self.prepare(all_derived=True)
        derived["duplicates"].summary["total_rows"] = 999
        with self.assertRaises(TransformationError):
            self.report(merged, items, **derived)
        self.assert_no_reports()

    def test_wrong_upstream_merge_binding_refused(self):
        merged, items, derived = self.prepare(all_derived=True)
        derived["schema"] = replace(derived["schema"], merged_sha256="0"*64)
        with self.assertRaises(TransformationError):
            self.report(merged, items, **derived)
        self.assert_no_reports()

    def test_existing_report_never_overwritten(self):
        merged, items, _ = self.prepare()
        target = self.workspace.file_path("staging", REPORT_NAMES["notes"])
        target.write_bytes(b"existing")
        with self.assertRaises(TransformationError):
            self.report(merged, items)
        self.assertEqual(target.read_bytes(), b"existing")
        self.assertFalse(self.workspace.file_path("staging", REPORT_NAMES["mapping"]).exists())

    def test_budget_early_refusal(self):
        merged, items, _ = self.prepare()
        self.reporter = BatchReportsProcessor(max_cells=50)
        with self.assertRaises(TransformationError):
            self.report(merged, items)
        self.assert_no_reports()

    def test_output_verification_failure_cleans_candidates(self):
        merged, items, _ = self.prepare()
        with patch.object(self.reporter, "_write_and_verify", side_effect=TransformationError("simulated")):
            with self.assertRaises(TransformationError):
                self.report(merged, items)
        self.assert_no_reports()

    def test_source_modified_after_candidate_report_generation(self):
        merged, items, _ = self.prepare()
        write = self.reporter._write_and_verify

        def modify(path, tables):
            write(path, tables)
            with items[0].outcome.destination.open("ab") as stream:
                stream.write(b"changed")

        with patch.object(self.reporter, "_write_and_verify", side_effect=modify):
            with self.assertRaises(TransformationError):
                self.report(merged, items)
        self.assert_no_reports()

    def test_second_publication_failure_rolls_back_first(self):
        merged, items, _ = self.prepare()
        publish = AtomicPublisher.publish

        def fail_second(instance, source, destination, expected_checksum):
            if destination.name == REPORT_NAMES["notes"]:
                raise PublicationError("simulated")
            return publish(instance, source, destination, expected_checksum)

        with patch.object(AtomicPublisher, "publish", fail_second):
            with self.assertRaises(PublicationError):
                self.report(merged, items)
        self.assert_no_reports()

    def test_symlink_report_input_refused(self):
        merged, items, _ = self.prepare()
        path = items[0].outcome.destination
        target = path.with_name("target.xlsx")
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaises(RetentionError):
            self.report(merged, items)
        self.assert_no_reports()


if __name__ == "__main__":
    main()
