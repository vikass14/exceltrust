"""End-to-end local pipeline integration tests."""

from pathlib import Path

import pytest

from openpyxl import Workbook

from exceltrust.config import PipelineConfig

from exceltrust.pipeline import ExcelTrustPipeline

from exceltrust.governance.checksum import sha256_file

from exceltrust.exceptions import PipelineError


@pytest.fixture
def pipeline_config(tmp_path):

    source = tmp_path / "source"
    destination = tmp_path / "destination"

    source.mkdir()
    destination.mkdir()

    return PipelineConfig.model_validate(
        {
            "source": {
                "type": "local",
                "local_path": str(source),
                "extensions": [".xlsx"],
            },
            "destination": {
                "type": "local",
                "local_path": str(destination),
            },
            "processing": {
                "engine": "openpyxl",
                "recalculate_formulas": False,
                "allow_cached_formula_values": True,
            },
        }
    )


def create_workbook(path, error=False, formula=False):

    workbook = Workbook()

    sheet = workbook.active

    sheet.title = "Data"

    sheet.append(["ID", "Age"])
    sheet.append(["001", 25])
    sheet.append(["002", 30])

    if error:
        sheet["B2"] = "#DIV/0!"

    if formula:
        sheet["B2"] = "=20+5"

    workbook.save(path)
    workbook.close()


def test_pipeline_valid_workbook(pipeline_config):

    source = (
        pipeline_config.source.local_path
        / "valid.xlsx"
    )

    create_workbook(source)

    summary = ExcelTrustPipeline(
        pipeline_config
    ).run()

    assert summary["published_files"] == 1
    assert summary["failed_files"] == 0
    assert summary["rejected_files"] == 0


def test_pipeline_preserves_source(pipeline_config):

    source = (
        pipeline_config.source.local_path
        / "valid.xlsx"
    )

    create_workbook(source)

    original_checksum = sha256_file(source)

    ExcelTrustPipeline(pipeline_config).run()

    assert sha256_file(source) == original_checksum


def test_pipeline_blocks_excel_errors(pipeline_config):

    source = (
        pipeline_config.source.local_path
        / "invalid.xlsx"
    )

    create_workbook(source, error=True)

    summary = ExcelTrustPipeline(
        pipeline_config
    ).run()

    assert summary["published_files"] == 0

    assert (
        summary["rejected_files"]
        + summary["failed_files"]
    ) == 1


def test_pipeline_blocks_missing_formula_cache(
    pipeline_config,
):

    source = (
        pipeline_config.source.local_path
        / "formula.xlsx"
    )

    create_workbook(source, formula=True)

    summary = ExcelTrustPipeline(
        pipeline_config
    ).run()

    assert summary["published_files"] == 0


def test_pipeline_creates_governance_outputs(
    pipeline_config,
):

    source = (
        pipeline_config.source.local_path
        / "valid.xlsx"
    )

    create_workbook(source)

    summary = ExcelTrustPipeline(
        pipeline_config
    ).run()

    root = Path(summary["output_directory"])

    assert (root / "run_summary.json").exists()

    assert (
        root / "performance_metrics.csv"
    ).exists()

    assert (
        root / "governance" / "audit.jsonl"
    ).exists()

    assert (
        root / "governance" / "checkpoint.json"
    ).exists()


def test_pipeline_empty_source(pipeline_config):

    with pytest.raises(PipelineError):

        ExcelTrustPipeline(
            pipeline_config
        ).run()
