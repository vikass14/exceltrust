"""Tests for ExcelTrust data transformations."""

import pandas as pd
import pytest

from openpyxl import Workbook

from exceltrust.exceptions import TransformationError

from exceltrust.transformations.values_only import (
    ValuesOnlyTransformer,
)

from exceltrust.transformations.cleaning import DataCleaner

from exceltrust.transformations.standardisation import (
    DataStandardiser,
)

from exceltrust.transformations.harmonisation import (
    DataHarmoniser,
)

from exceltrust.transformations.merging import DataMerger

from exceltrust.transformations.reshaping import (
    DataReshaper,
)

from exceltrust.transformations.schema import (
    SchemaGenerator,
)

from exceltrust.transformations.notes import NotesTracker


@pytest.fixture
def sample_data():

    return pd.DataFrame(
        {
            "Participant ID": ["001", "002", "002"],
            "Name": [" John ", " Mary", " Mary"],
            "Age": ["25", "30", "30"],
        }
    )


def test_values_only(tmp_path):

    source = tmp_path / "source.xlsx"
    destination = tmp_path / "output.xlsx"

    workbook = Workbook()
    workbook.active.append(["ID", "Age"])
    workbook.active.append(["001", 25])
    workbook.save(source)
    workbook.close()

    result = ValuesOnlyTransformer().transform(
        source,
        destination,
    )

    assert destination.exists()
    assert result.engine == "openpyxl"


def test_clean_whitespace(sample_data):

    result = DataCleaner().clean(sample_data)

    assert result.data["Name"].iloc[0] == "John"


def test_clean_preserves_original(sample_data):

    original = sample_data.copy(deep=True)

    DataCleaner().clean(sample_data)

    pd.testing.assert_frame_equal(
        sample_data,
        original,
    )


def test_duplicate_identification(sample_data):

    result = DataCleaner().clean(sample_data)

    assert len(result.duplicates) == 2
    assert len(result.data) == 3


def test_explicit_duplicate_removal(sample_data):

    result = DataCleaner().clean(
        sample_data,
        remove_duplicates=True,
    )

    assert len(result.data) == 2


def test_key_based_removal_rejected(sample_data):

    with pytest.raises(TransformationError):

        DataCleaner().clean(
            sample_data,
            duplicate_keys=["Participant ID"],
            remove_duplicates=True,
        )


def test_missing_normalisation():

    data = pd.DataFrame(
        {"value": ["", " ", "NA", "valid"]}
    )

    result = DataCleaner().clean(
        data,
        normalise_missing=True,
    )

    assert result.data["value"].isna().sum() == 2
    assert result.data["value"].iloc[2] == "NA"


def test_standardise_columns(sample_data):

    result, mapping = (
        DataStandardiser().standardise_columns(
            sample_data
        )
    )

    assert "participant_id" in result.columns
    assert len(mapping) == 3


def test_column_collision():

    data = pd.DataFrame(
        [[1, 2]],
        columns=["Participant ID", "participant_id"],
    )

    with pytest.raises(TransformationError):

        DataStandardiser().standardise_columns(data)


def test_type_conversion(sample_data):

    result, report = DataStandardiser().convert_types(
        sample_data,
        {"Age": "integer"},
    )

    assert str(result["Age"].dtype) == "Int64"
    assert result["Age"].iloc[0] == 25


def test_invalid_type_rejected():

    data = pd.DataFrame(
        {"age": ["25", "unknown"]}
    )

    with pytest.raises(TransformationError):

        DataStandardiser().convert_types(
            data,
            {"age": "integer"},
        )


def test_identifier_preservation(sample_data):

    result, _ = DataStandardiser().convert_types(
        sample_data,
        {"Participant ID": "string"},
    )

    assert result["Participant ID"].iloc[0] == "001"


def test_unit_conversion():

    data = pd.DataFrame(
        {"height": [175, 180]}
    )

    result, report = DataStandardiser().convert_units(
        data,
        "height",
        "cm",
        "m",
    )

    assert result["height"].iloc[0] == pytest.approx(1.75)
    assert report["conversion_factor"] == 0.01


def test_harmonisation():

    data = pd.DataFrame(
        {"client_id": ["001"], "age": [25]}
    )

    result = DataHarmoniser().harmonise(
        data,
        mapping={"client_id": "participant_id"},
        canonical_columns=[
            "participant_id",
            "age",
            "region",
        ],
    )

    assert "participant_id" in result.data.columns
    assert result.missing_columns == ["region"]


def test_required_column_rejected():

    data = pd.DataFrame({"age": [25]})

    with pytest.raises(TransformationError):

        DataHarmoniser().harmonise(
            data,
            mapping={},
            canonical_columns=["id", "age"],
            required_columns=["id"],
        )


def test_harmonisation_collision():

    data = pd.DataFrame(
        {"id_a": [1], "id_b": [2]}
    )

    with pytest.raises(TransformationError):

        DataHarmoniser().harmonise(
            data,
            mapping={
                "id_a": "id",
                "id_b": "id",
            },
            canonical_columns=["id"],
        )


def test_vertical_merge():

    first = pd.DataFrame({"id": [1, 2]})
    second = pd.DataFrame({"id": [3, 4]})

    result = DataMerger().append(
        {
            ("first.xlsx", "Data"): first,
            ("second.xlsx", "Data"): second,
        }
    )

    assert len(result.data) == 4
    assert "_source_file" in result.data.columns


def test_cross_file_duplicates():

    first = pd.DataFrame({"id": [1, 2]})
    second = pd.DataFrame({"id": [2, 3]})

    result = DataMerger().append(
        {
            ("first.xlsx", "Data"): first,
            ("second.xlsx", "Data"): second,
        },
        duplicate_keys=["id"],
    )

    assert len(result.duplicates) == 2
    assert len(result.data) == 4


def test_inconsistent_schema_rejected():

    with pytest.raises(TransformationError):

        DataMerger().append(
            {
                ("first.xlsx", "Data"):
                    pd.DataFrame({"id": [1]}),
                ("second.xlsx", "Data"):
                    pd.DataFrame({"age": [25]}),
            }
        )


def test_relational_join():

    visits = pd.DataFrame(
        {"id": [1, 1, 2], "visit": [1, 2, 1]}
    )

    participants = pd.DataFrame(
        {"id": [1, 2], "age": [25, 30]}
    )

    result, report = DataMerger().join(
        visits,
        participants,
        keys=["id"],
        cardinality="many_to_one",
    )

    assert len(result) == 3
    assert report["matched_output_rows"] == 3


def test_invalid_cardinality():

    left = pd.DataFrame({"id": [1, 1]})
    right = pd.DataFrame({"id": [1, 1]})

    with pytest.raises(TransformationError):

        DataMerger().join(
            left,
            right,
            keys=["id"],
            cardinality="many_to_one",
        )


def test_missing_join_key_rejected():

    left = pd.DataFrame({"id": [None]})
    right = pd.DataFrame({"id": [None]})

    with pytest.raises(TransformationError):

        DataMerger().join(
            left,
            right,
            keys=["id"],
        )


def test_wide_to_long():

    data = pd.DataFrame(
        {
            "id": [1, 2],
            "year_2024": [10, 20],
            "year_2025": [11, 21],
        }
    )

    result = DataReshaper().wide_to_long(
        data,
        id_columns=["id"],
        value_columns=[
            "year_2024",
            "year_2025",
        ],
    )

    assert len(result) == 4


def test_long_to_wide():

    data = pd.DataFrame(
        {
            "id": [1, 1],
            "year": ["2024", "2025"],
            "value": [10, 11],
        }
    )

    result = DataReshaper().long_to_wide(
        data,
        id_columns=["id"],
        variable_column="year",
        value_column="value",
    )

    assert len(result) == 1
    assert result["2025"].iloc[0] == 11


def test_duplicate_reshape_rejected():

    data = pd.DataFrame(
        {
            "id": [1, 1],
            "year": ["2024", "2024"],
            "value": [10, 11],
        }
    )

    with pytest.raises(TransformationError):

        DataReshaper().long_to_wide(
            data,
            id_columns=["id"],
            variable_column="year",
            value_column="value",
        )


def test_schema_generation():

    data = pd.DataFrame(
        {
            "id": [1, 2],
            "age": [25, None],
        }
    )

    schema = SchemaGenerator().generate(data)

    age = schema.loc[
        schema["column_name"] == "age"
    ].iloc[0]

    assert age["missing"] == 1
    assert age["missing_percentage"] == 50


def test_schema_range_privacy():

    data = pd.DataFrame({"income": [100, 200]})

    schema = SchemaGenerator().generate(data)

    assert schema["minimum"].isna().all()


def test_processing_notes():

    tracker = NotesTracker()

    tracker.add(
        source_file="sample.xlsx",
        category="duplicates",
        message="Duplicate records identified",
        action_taken="Records retained",
        severity="warning",
        affected_rows=2,
    )

    assert tracker.summary()["warnings"] == 1
    assert len(tracker.to_dataframe()) == 1


def test_notes_redaction():

    tracker = NotesTracker()

    note = tracker.add(
        source_file="sample.xlsx",
        category="security",
        message="Bearer synthetic-token",
        action_taken="Redacted",
    )

    assert "synthetic-token" not in note.message
