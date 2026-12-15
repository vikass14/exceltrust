"""Synthetic ExcelTrust transformation demonstration."""

from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone

import pandas as pd

from exceltrust.transformations.cleaning import DataCleaner
from exceltrust.transformations.standardisation import (
    DataStandardiser,
)
from exceltrust.transformations.harmonisation import (
    DataHarmoniser,
)
from exceltrust.transformations.merging import DataMerger
from exceltrust.transformations.reshaping import DataReshaper
from exceltrust.transformations.schema import SchemaGenerator
from exceltrust.transformations.notes import NotesTracker


def main():

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%d_%H%M%S"
    )

    root = Path("outputs") / (
        f"transformation_demo_{timestamp}_{uuid4().hex[:8]}"
    )

    root.mkdir(parents=True, exist_ok=False)

    first = pd.DataFrame(
        {
            "Participant ID": ["001", "002", "003"],
            "Region": [" North ", "South", "North"],
            "Age 2024": [15, 16, 17],
            "Age 2025": [16, 17, 18],
        }
    )

    second = pd.DataFrame(
        {
            "Client Number": ["003", "004", "005"],
            "Area": ["North", "East", "West"],
            "Age 2024": [17, 14, 15],
            "Age 2025": [18, 15, 16],
        }
    )

    inputs = {
        ("project_a.xlsx", "Participants"): first,
        ("project_b.xlsx", "Participants"): second,
    }

    canonical = [
        "participant_id",
        "region",
        "age_2024",
        "age_2025",
    ]

    cleaner = DataCleaner()
    standardiser = DataStandardiser()
    harmoniser = DataHarmoniser()
    notes = NotesTracker()

    prepared = {}
    mapping_reports = []

    for (filename, sheetname), data in inputs.items():

        cleaned = cleaner.clean(data)

        standardised, column_mapping = (
            standardiser.standardise_columns(
                cleaned.data
            )
        )

        mapping = {}

        if filename == "project_b.xlsx":

            mapping = {
                "client_number": "participant_id",
                "area": "region",
            }

        harmonised = harmoniser.harmonise(
            standardised,
            mapping=mapping,
            canonical_columns=canonical,
            required_columns=canonical,
        )

        prepared[(filename, sheetname)] = harmonised.data

        standardisation_report = column_mapping.rename(
            columns={
                "original_column": "source_column",
                "standardised_column": "target_column",
            }
        ).assign(
            stage="standardisation",
            mapping_status="normalised",
        )

        harmonisation_report = (
            harmonised.mapping_report.assign(
                stage="harmonisation"
            )
        )

        for report in (
            standardisation_report,
            harmonisation_report,
        ):

            mapping_reports.append(
                report.assign(
                    source_file=filename,
                    source_sheet=sheetname,
                )
            )

        notes.add(
            source_file=filename,
            source_sheet=sheetname,
            category="harmonisation",
            message="Source mapped to canonical schema.",
            action_taken="Explicit variable mapping applied.",
            affected_rows=len(data),
        )

    merged = DataMerger().append(
        prepared,
        duplicate_keys=["participant_id"],
    )

    if not merged.duplicates.empty:

        notes.add(
            source_file="combined_dataset",
            category="duplicates",
            message="Repeated identifiers detected.",
            action_taken="All records retained for review.",
            severity="warning",
            affected_rows=len(merged.duplicates),
        )

    # Use provenance identifiers to distinguish records
    # that share the same participant identifier.

    long_data = DataReshaper().wide_to_long(
        merged.data,
        id_columns=[
            "participant_id",
            "region",
            "_source_file",
            "_source_sheet",
            "_source_row",
        ],
        value_columns=[
            "age_2024",
            "age_2025",
        ],
        variable_name="measurement",
        value_name="age",
    )

    long_data["year"] = (
        long_data["measurement"]
        .str.extract(r"(\d{4})", expand=False)
        .astype("Int64")
    )

    schema = SchemaGenerator().generate(
        merged.data
    )

    mapping_report = pd.concat(
        mapping_reports,
        ignore_index=True,
    )

    summary = merged.report.copy()

    outputs = {
        "merged_output": merged.data,
        "duplicates_output": merged.duplicates,
        "long_output": long_data,
        "schema_output": schema,
        "mapping_report": mapping_report,
        "notes_summary": notes.to_dataframe(),
        "processing_summary": summary,
    }

    for name, data in outputs.items():

        data.to_excel(
            root / f"{name}.xlsx",
            index=False,
        )

    print("\nEXCELTRUST TRANSFORMATION DEMONSTRATION")
    print("=" * 55)

    print("Input datasets:", len(inputs))
    print("Input records:", sum(map(len, inputs.values())))
    print("Merged records:", len(merged.data))
    print("Duplicate records:", len(merged.duplicates))
    print("Long-format records:", len(long_data))
    print("Schema variables:", len(schema))
    print("Output files:", len(outputs))
    print("Output directory:", root)

    print("\nProcessing notes:", notes.summary())


if __name__ == "__main__":

    main()
