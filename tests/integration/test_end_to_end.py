"""End-to-end integration tests."""

import json

from pathlib import Path

import pytest

from openpyxl import load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.pipeline import ExcelTrustPipeline

from exceltrust.governance.checksum import (
    sha256_file,
)

from synthetic_data.generator import (
    SyntheticWorkbookGenerator,
)


@pytest.fixture(scope="module")
def completed_run(tmp_path_factory):

    root = tmp_path_factory.mktemp(
        "exceltrust_end_to_end"
    )

    generator = SyntheticWorkbookGenerator(
        seed=42
    )

    files = generator.generate_suite(
        root / "source",
        n_rows=20,
    )

    original_hashes = {
        name: sha256_file(path)
        for name, path in files.items()
    }

    config = PipelineConfig.model_validate({

        "source": {
            "type": "local",
            "local_path": root / "source",
            "extensions": [".xlsx"],
        },

        "destination": {
            "type": "local",
            "local_path": root / "outputs",
        },

        "processing": {
            "engine": "openpyxl",
            "values_only": True,
            "recalculate_formulas": False,
            "allow_cached_formula_values": True,
        },

        "orchestration": {
            "failure_policy": "continue",
        },

        "reporting": {
            "formats": [
                "excel",
                "csv",
                "json",
                "html",
            ],
        },
    })

    summary = ExcelTrustPipeline(
        config
    ).run()

    results = {
        Path(result["source_file"]).name: result
        for result in summary["results"]
    }

    return {
        "summary": summary,
        "results": results,
        "sources": files,
        "original_hashes": original_hashes,
        "output": Path(
            summary["output_directory"]
        ),
    }


def test_all_workbooks_discovered(completed_run):

    assert (
        completed_run["summary"]["discovered_files"]
        == 12
    )


def test_all_workbooks_processed(completed_run):

    assert (
        completed_run["summary"]["processed_files"]
        == 12
    )


def test_no_unprocessed_workbooks(completed_run):

    assert (
        completed_run["summary"]["unprocessed_files"]
        == 0
    )


@pytest.mark.parametrize(
    "filename",
    [
        "01_valid.xlsx",
        "02_multiple_sheets.xlsx",
        "03_missing_values.xlsx",
        "04_duplicates.xlsx",
        "05_invalid_ranges.xlsx",
        "10_text_identifiers.xlsx",
        "11_unicode.xlsx",
    ],
)
def test_valid_conversion_published(
    completed_run,
    filename,
):

    result = completed_run["results"][filename]

    assert result["status"] == "published"


@pytest.mark.parametrize(
    "filename",
    [
        "06_formula.xlsx",
        "07_excel_error.xlsx",
        "08_protected.xlsx",
        "09_corrupted.xlsx",
    ],
)
def test_invalid_workbooks_blocked(
    completed_run,
    filename,
):

    result = completed_run["results"][filename]

    assert result["status"] in {
        "failed",
        "rejected",
    }

    assert result.get(
        "destination_file"
    ) is None


def test_source_files_unchanged(completed_run):

    for name, path in completed_run[
        "sources"
    ].items():

        assert sha256_file(path) == (
            completed_run["original_hashes"][name]
        )


def test_published_count_consistency(completed_run):

    summary = completed_run["summary"]

    assert (
        summary["published_files"]
        + summary["failed_files"]
        + summary["rejected_files"]
        == summary["processed_files"]
    )


def test_published_files_exist(completed_run):

    output = completed_run["output"]

    for result in completed_run[
        "results"
    ].values():

        if result["status"] == "published":

            path = (
                output
                / "values_only"
                / result["destination_file"]
            )

            assert path.is_file()

            assert sha256_file(path) == (
                result["destination_checksum"]
            )


def test_no_unreported_published_files(completed_run):

    output = completed_run["output"]

    expected = {
        result["destination_file"]
        for result in completed_run[
            "results"
        ].values()
        if result["status"] == "published"
    }

    actual = {
        path.name
        for path in (
            output / "values_only"
        ).glob("*.xlsx")
    }

    assert actual == expected


def test_no_formulas_in_published_files(completed_run):

    directory = (
        completed_run["output"]
        / "values_only"
    )

    for path in directory.glob("*.xlsx"):

        workbook = load_workbook(
            path,
            data_only=False,
        )

        try:

            for sheet in workbook.worksheets:

                for row in sheet.iter_rows():

                    for cell in row:

                        assert cell.data_type != "f"

        finally:

            workbook.close()


def test_audit_exists(completed_run):

    assert (
        completed_run["output"]
        / "governance"
        / "audit.jsonl"
    ).is_file()


def test_checkpoint_exists(completed_run):

    assert (
        completed_run["output"]
        / "governance"
        / "checkpoint.json"
    ).is_file()


def test_reporting_success(completed_run):

    assert completed_run["summary"][
        "reporting"
    ]["status"] == "success"


def test_report_files_exist(completed_run):

    root = (
        completed_run["output"]
        / "reports"
    )

    for filename in [
        "exceltrust_report.xlsx",
        "exceltrust_report.json",
        "dashboard.html",
        "report_manifest.json",
    ]:

        assert (root / filename).is_file()


def test_report_manifest_integrity(completed_run):

    root = (
        completed_run["output"]
        / "reports"
    )

    manifest = json.loads(
        (
            root / "report_manifest.json"
        ).read_text(encoding="utf-8")
    )

    assert manifest["total_reports"] == 9

    assert len(manifest["files"]) == 9

    for item in manifest["files"]:

        path = root / item["path"]

        assert path.is_file()

        assert path.stat().st_size == (
            item["size_bytes"]
        )

        assert sha256_file(path) == (
            item["sha256"]
        )


def test_summary_persisted(completed_run):

    path = (
        completed_run["output"]
        / "run_summary.json"
    )

    persisted = json.loads(
        path.read_text(encoding="utf-8")
    )

    assert persisted["run_id"] == (
        completed_run["summary"]["run_id"]
    )

    assert persisted["reporting"]["status"] == (
        "success"
    )
