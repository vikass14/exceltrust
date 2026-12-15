"""Regression tests for spreadsheet data preservation."""

import pytest

from openpyxl import Workbook, load_workbook

from exceltrust.engines.openpyxl_engine import (
    OpenPyXLEngine,
)

from exceltrust.governance.checksum import (
    sha256_file,
)


@pytest.fixture
def converted_workbook(tmp_path):

    source = tmp_path / "source.xlsx"
    destination = tmp_path / "converted.xlsx"

    workbook = Workbook()

    sheet = workbook.active
    sheet.title = "Participants"

    sheet.append([
        "Participant_ID",
        "Age",
        "Region",
        "Score",
    ])

    sheet.append([
        "000001",
        25,
        "North",
        12.75,
    ])

    sheet.append([
        "000002",
        None,
        "भारत",
        15.5,
    ])

    sheet.append([
        "000001",
        25,
        "North",
        12.75,
    ])

    sheet.append([
        "000003",
        -10,
        "South",
        0,
    ])

    sheet["A2"].number_format = "@"

    sheet["D2"].number_format = "0.00"

    metadata = workbook.create_sheet("Metadata")

    metadata.append([
        "Variable",
        "Description",
    ])

    metadata.append([
        "Age",
        "Age in years",
    ])

    workbook.save(source)
    workbook.close()

    original_checksum = sha256_file(source)

    OpenPyXLEngine().convert_values_only(
        source,
        destination,
        allow_cached_values=True,
    )

    result = load_workbook(
        destination,
        data_only=False,
    )

    try:

        yield {
            "source": source,
            "destination": destination,
            "original_checksum": original_checksum,
            "workbook": result,
        }

    finally:

        result.close()


def test_original_checksum(converted_workbook):

    assert sha256_file(
        converted_workbook["source"]
    ) == converted_workbook[
        "original_checksum"
    ]


def test_leading_zero_identifier(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["A2"].value == "000001"

    assert sheet["A2"].data_type == "s"


def test_missing_values_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["B3"].value is None


def test_unicode_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["C3"].value == "भारत"


def test_duplicate_rows_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    first = [
        cell.value for cell in sheet[2]
    ]

    duplicate = [
        cell.value for cell in sheet[4]
    ]

    assert first == duplicate


def test_decimal_values_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["D2"].value == pytest.approx(
        12.75
    )


def test_zero_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["D5"].value == 0


def test_negative_values_not_silently_corrected(
    converted_workbook,
):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["B5"].value == -10


def test_number_format_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet["D2"].number_format == "0.00"


def test_all_worksheets_preserved(converted_workbook):

    assert converted_workbook[
        "workbook"
    ].sheetnames == [
        "Participants",
        "Metadata",
    ]


def test_row_count_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet.max_row == 5


def test_column_count_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Participants"]

    assert sheet.max_column == 4


def test_metadata_preserved(converted_workbook):

    sheet = converted_workbook[
        "workbook"
    ]["Metadata"]

    assert sheet["B2"].value == "Age in years"
