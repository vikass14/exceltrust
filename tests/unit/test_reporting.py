"""Tests for ExcelTrust report generation."""

import json

import pandas as pd
import pytest

from openpyxl import load_workbook

from exceltrust.exceptions import ReportingError
from exceltrust.governance.checksum import sha256_file

from exceltrust.reporting.common import (
    spreadsheet_safe_value,
    normalise_value,
)

from exceltrust.reporting.excel_report import (
    ExcelReportGenerator,
)

from exceltrust.reporting.csv_report import (
    CSVReportGenerator,
)

from exceltrust.reporting.json_report import (
    JSONReportGenerator,
)

from exceltrust.reporting.html_report import (
    HTMLReportGenerator,
)

from exceltrust.reporting.manager import (
    ReportingManager,
)


@pytest.fixture
def data():

    return pd.DataFrame({
        "ID": ["001", "002"],
        "Age": [25, 30],
    })


@pytest.fixture
def summary():

    return {
        "run_id": "synthetic-run",
        "discovered_files": 2,
        "processed_files": 2,
        "unprocessed_files": 0,
        "published_files": 1,
        "failed_files": 0,
        "rejected_files": 1,

        "results": [
            {
                "file_id": "file-1",
                "source_file": "valid.xlsx",
                "status": "published",
                "validation_results": [
                    {
                        "check_name": "formula_removal",
                        "status": "passed",
                        "severity": "info",
                    }
                ],
            },
            {
                "file_id": "file-2",
                "source_file": "invalid.xlsx",
                "status": "rejected",
                "validation_results": [
                    {
                        "check_name": "excel_cell_errors",
                        "status": "failed",
                        "severity": "error",
                    }
                ],
            },
        ],

        "audit": {
            "total_events": 6,
            "hash_chain_valid": True,
        },
    }


def test_formula_injection_protection():

    assert spreadsheet_safe_value(
        "=SUM(A1:A2)"
    ) == "'=SUM(A1:A2)"


def test_negative_numeric_preserved():

    assert spreadsheet_safe_value(-25) == -25


def test_missing_value_normalisation():

    assert normalise_value(float("nan")) is None


def test_infinite_value_rejected():

    with pytest.raises(ReportingError):

        normalise_value(float("inf"))


def test_excel_generation(tmp_path, data):

    path = ExcelReportGenerator().generate(
        {"Data": data},
        tmp_path / "report.xlsx",
    )

    assert path.exists()


def test_excel_sheet_names(tmp_path, data):

    path = ExcelReportGenerator().generate(
        {"Data": data, "Summary": data},
        tmp_path / "report.xlsx",
    )

    workbook = load_workbook(path)

    try:

        assert workbook.sheetnames == [
            "Data", "Summary"
        ]

    finally:

        workbook.close()


def test_excel_freeze_panes(tmp_path, data):

    path = ExcelReportGenerator().generate(
        {"Data": data},
        tmp_path / "report.xlsx",
    )

    workbook = load_workbook(path)

    try:

        assert workbook["Data"].freeze_panes == "A2"

    finally:

        workbook.close()


def test_excel_no_overwrite(tmp_path, data):

    path = tmp_path / "report.xlsx"

    generator = ExcelReportGenerator()

    generator.generate({"Data": data}, path)

    checksum = sha256_file(path)

    with pytest.raises(ReportingError):

        generator.generate({"Data": data}, path)

    assert sha256_file(path) == checksum


def test_excel_formula_string(tmp_path):

    data = pd.DataFrame({
        "value": ["=1+1"]
    })

    path = ExcelReportGenerator().generate(
        {"Data": data},
        tmp_path / "report.xlsx",
    )

    workbook = load_workbook(path)

    try:

        assert workbook["Data"]["A2"].data_type != "f"

    finally:

        workbook.close()


def test_invalid_sheet_name(tmp_path, data):

    with pytest.raises(ReportingError):

        ExcelReportGenerator().generate(
            {"Invalid/Name": data},
            tmp_path / "report.xlsx",
        )


def test_invalid_backslash_sheet_name(
    tmp_path, data
):

    with pytest.raises(ReportingError):

        ExcelReportGenerator().generate(
            {"Invalid\\Name": data},
            tmp_path / "report.xlsx",
        )


def test_duplicate_sheet_names(tmp_path, data):

    with pytest.raises(ReportingError):

        ExcelReportGenerator().generate(
            {
                "Data": data,
                "data": data,
            },
            tmp_path / "report.xlsx",
        )


def test_excel_preserves_text_identifier(
    tmp_path, data
):

    path = ExcelReportGenerator().generate(
        {"Data": data},
        tmp_path / "report.xlsx",
    )

    workbook = load_workbook(path)

    try:

        assert workbook["Data"]["A2"].value == "001"

    finally:

        workbook.close()


def test_csv_generation(tmp_path, data):

    path = CSVReportGenerator().generate(
        data,
        tmp_path / "report.csv",
    )

    result = pd.read_csv(
        path,
        dtype={"ID": str},
    )

    assert result["ID"].tolist() == [
        "001", "002"
    ]


def test_csv_no_overwrite(tmp_path, data):

    path = tmp_path / "report.csv"

    generator = CSVReportGenerator()

    generator.generate(data, path)

    with pytest.raises(ReportingError):

        generator.generate(data, path)


def test_json_generation(tmp_path):

    path = JSONReportGenerator().generate(
        {"records": 10},
        tmp_path / "report.json",
    )

    assert json.loads(
        path.read_text()
    )["records"] == 10


def test_json_missing_values(tmp_path):

    path = JSONReportGenerator().generate(
        {"value": float("nan")},
        tmp_path / "report.json",
    )

    assert json.loads(
        path.read_text()
    )["value"] is None


def test_html_generation(
    tmp_path, data, summary
):

    path = HTMLReportGenerator().generate(
        summary,
        {"Data": data},
        tmp_path / "dashboard.html",
    )

    assert "ExcelTrust" in path.read_text()


def test_html_escaping(tmp_path, summary):

    data = pd.DataFrame({
        "value": ["<script>alert(1)</script>"]
    })

    path = HTMLReportGenerator().generate(
        summary,
        {"Data": data},
        tmp_path / "dashboard.html",
    )

    content = path.read_text()

    assert "<script>" not in content
    assert "&lt;script&gt;" in content


def test_manager_build_tables(summary):

    tables = ReportingManager().build_tables(
        summary
    )

    assert len(tables["file_results"]) == 2

    assert len(
        tables["validation_report"]
    ) == 2

    assert len(
        tables["error_report"]
    ) == 1


def test_manager_generates_reports(
    tmp_path, summary
):

    directory = tmp_path / "reports"

    manifest = ReportingManager().generate(
        summary,
        directory,
    )

    assert manifest["total_reports"] == 8

    assert (
        directory / "report_manifest.json"
    ).exists()


def test_manager_with_performance(
    tmp_path, summary
):

    performance = pd.DataFrame({
        "stage": ["validation"],
        "duration_seconds": [0.5],
    })

    manifest = ReportingManager().generate(
        summary,
        tmp_path / "reports",
        performance=performance,
    )

    assert manifest["total_reports"] == 9


def test_manifest_checksums(
    tmp_path, summary
):

    directory = tmp_path / "reports"

    manifest = ReportingManager().generate(
        summary,
        directory,
    )

    for item in manifest["files"]:

        assert sha256_file(
            directory / item["path"]
        ) == item["sha256"]


def test_manager_selected_formats(
    tmp_path, summary
):

    manifest = ReportingManager().generate(
        summary,
        tmp_path / "reports",
        formats=("json",),
    )

    assert manifest["total_reports"] == 1


def test_manager_invalid_format(
    tmp_path, summary
):

    with pytest.raises(ReportingError):

        ReportingManager().generate(
            summary,
            tmp_path / "reports",
            formats=("invalid",),
        )


def test_manager_additional_tables(
    tmp_path, summary, data
):

    directory = tmp_path / "reports"

    ReportingManager().generate(
        summary,
        directory,
        formats=("excel",),
        additional_tables={
            "merged_output": data
        },
    )

    workbook = load_workbook(
        directory / "exceltrust_report.xlsx"
    )

    try:

        assert (
            "merged_output"
            in workbook.sheetnames
        )

    finally:

        workbook.close()


def test_manager_existing_directory(
    tmp_path, summary
):

    directory = tmp_path / "reports"
    directory.mkdir()

    with pytest.raises(FileExistsError):

        ReportingManager().generate(
            summary,
            directory,
        )
