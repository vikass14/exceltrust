"""Integration tests for participant-level business rules."""

import pandas as pd
import pytest

from exceltrust.validation.consistency import (
    ConsistencyValidator,
)

from exceltrust.models import ValidationStatus

from synthetic_data.generator import (
    SyntheticWorkbookGenerator,
)


@pytest.fixture
def datasets(tmp_path):

    return SyntheticWorkbookGenerator(
        seed=42
    ).generate_suite(
        tmp_path / "workbooks",
        n_rows=20,
    )


def read_data(path):

    return pd.read_excel(
        path,
        sheet_name="Participants",
        dtype={"Participant_ID": str},
    )


def test_valid_age_range(datasets):

    data = read_data(
        datasets["01_valid.xlsx"]
    )

    result = ConsistencyValidator().validate_range(
        data,
        "Age",
        minimum=0,
        maximum=120,
    )

    assert result.status == ValidationStatus.PASSED


def test_invalid_age_detected(datasets):

    data = read_data(
        datasets["05_invalid_ranges.xlsx"]
    )

    result = ConsistencyValidator().validate_range(
        data,
        "Age",
        minimum=0,
        maximum=120,
    )

    assert result.status == ValidationStatus.FAILED


def test_invalid_height_detected(datasets):

    data = read_data(
        datasets["05_invalid_ranges.xlsx"]
    )

    result = ConsistencyValidator().validate_range(
        data,
        "Height_cm",
        minimum=30,
        maximum=250,
    )

    assert result.status == ValidationStatus.FAILED


def test_missing_age_detected(datasets):

    data = read_data(
        datasets["03_missing_values.xlsx"]
    )

    result = ConsistencyValidator().validate_not_null(
        data,
        "Age",
    )

    assert result.status == ValidationStatus.FAILED


def test_duplicate_participant_detected(datasets):

    data = read_data(
        datasets["04_duplicates.xlsx"]
    )

    result = ConsistencyValidator().validate_unique(
        data,
        ["Participant_ID", "Visit"],
    )

    assert result.status == ValidationStatus.FAILED


def test_valid_participant_keys(datasets):

    data = read_data(
        datasets["01_valid.xlsx"]
    )

    result = ConsistencyValidator().validate_unique(
        data,
        ["Participant_ID", "Visit"],
    )

    assert result.status == ValidationStatus.PASSED
