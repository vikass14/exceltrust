"""Real values-only processor -> validated merge -> private staged workbook."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.orchestration.batch_merge import BatchMergeProcessor, MergeInput
from exceltrust.orchestration.workbook_processor import WorkbookProcessor


class TestBatchMergeIntegration(TestCase):
    def test_real_processor_merge_and_cleanup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = PipelineConfig.model_validate({
                "source": {"type": "local", "local_path": str(root / "input")},
                "destination": {"type": "local", "use_source_folder": True},
                "processing": {
                    "engine": "openpyxl", "values_only": True,
                    "recalculate_formulas": False,
                    "allow_cached_formula_values": True,
                },
            })
            processor = WorkbookProcessor(config)
            root.joinpath("input").mkdir()
            originals = []
            for index in (1, 2):
                original = root / "input" / f"source_{index}.xlsx"
                book = Workbook()
                book.active.title = "Data"
                book.active.append(["ID", "Score"])
                book.active.append([f"00{index}", index * 10])
                book.create_sheet("Other").append(["Not selected"])
                book.save(original)
                book.close()
                originals.append((original, sha256_file(original)))

            with TemporaryWorkspace(root / "workspace", "integration") as workspace:
                items = []
                for original, checksum in originals:
                    snapshot = workspace.file_path("downloads", original.name)
                    snapshot.write_bytes(original.read_bytes())
                    candidate = workspace.file_path("processed", original.name)
                    outcome = processor.process(
                        source=snapshot, destination=candidate,
                        expected_source_checksum=checksum,
                    )
                    self.assertTrue(outcome.can_publish, outcome.rejection_reasons)
                    processor.verify_candidate(outcome)
                    items.append(MergeInput(original.name, outcome))

                artifact = BatchMergeProcessor().merge(
                    workspace, items, sheet_name="Data"
                )
                self.assertEqual(artifact.rows, 2)
                self.assertEqual(artifact.sha256, sha256_file(artifact.path))
                book = load_workbook(artifact.path, read_only=True, data_only=True)
                try:
                    self.assertEqual(list(book["merged"].values), [
                        ("ID", "Score", "_source_file", "_source_sheet", "_source_row"),
                        ("001", 10, "source_1.xlsx", "Data", 1),
                        ("002", 20, "source_2.xlsx", "Data", 1),
                    ])
                finally:
                    book.close()
                workspace_path = workspace.path

            self.assertFalse(workspace_path.exists())
            for original, checksum in originals:
                self.assertEqual(sha256_file(original), checksum)


if __name__ == "__main__":
    main()
