"""ExcelTrust integrated validation demonstration."""

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import json
import pandas as pd

from exceltrust.validation.schema import SchemaValidator

from exceltrust.validation.rules import (
    RuleEngine,
    load_rules,
)

from exceltrust.validation.quality import (
    DataQualityAssessor,
)

from exceltrust.validation.gate import (
    ValidationGate,
)


def main():

    timestamp = datetime.now(
        timezone.utc
    ).strftime("%Y%m%d_%H%M%S")

    root = Path("outputs") / (
        f"validation_demo_{timestamp}_{uuid4().hex[:8]}"
    )

    root.mkdir(
        parents=True,
        exist_ok=False,
    )

    data = pd.DataFrame(
        {
            "participant_id": [
                "001", "002", "002",
                "004", None, "006",
            ],
            "visit": [1, 1, 1, 1, 1, 1],
            "age": [25, 30, 30, 150, 35, 40],
            "height_cm": [175, 180, 180, 500, 165, None],
            "region": [
                "North", "South", "South",
                "Unknown", "East", "West",
            ],
            "programme_start": pd.to_datetime(
                [
                    "2026-01-01",
                    "2026-02-01",
                    "2026-02-01",
                    "2026-05-01",
                    "2026-03-01",
                    "2026-04-01",
                ]
            ),
            "programme_end": pd.to_datetime(
                [
                    "2026-03-01",
                    "2026-04-01",
                    "2026-04-01",
                    "2026-01-01",
                    "2026-06-01",
                    "2026-07-01",
                ]
            ),
        }
    )

    schema_results = SchemaValidator().validate(
        data,
        required_columns=[
            "participant_id",
            "visit",
            "age",
            "height_cm",
            "region",
            "programme_start",
            "programme_end",
        ],
    )

    rule_set = load_rules(
        "configs/validation_rules.yaml"
    )

    rule_results = RuleEngine().evaluate(
        data,
        rule_set,
    )

    results = schema_results + rule_results

    assessor = DataQualityAssessor()

    column_quality = assessor.assess_columns(data)

    dataset_quality = assessor.assess_dataset(
        data,
        keys=["participant_id", "visit"],
    )

    validation_quality = (
        assessor.assess_validation_results(results)
    )

    required_checks = [
        "unique_column_names",
        "required_columns",
    ] + [
        rule.name
        for rule in rule_set.rules
    ]

    decision = ValidationGate().evaluate(
        results,
        required_checks=required_checks,
    )

    validation_report = pd.DataFrame(
        [
            result.model_dump(mode="json")
            for result in results
        ]
    )

    validation_report.to_excel(
        root / "validation_report.xlsx",
        index=False,
    )

    column_quality.to_excel(
        root / "column_quality_report.xlsx",
        index=False,
    )

    pd.DataFrame(
        [dataset_quality]
    ).to_excel(
        root / "dataset_quality_report.xlsx",
        index=False,
    )

    summary = {
        "dataset_quality": dataset_quality,
        "validation_quality": validation_quality,
        "publication_status": decision.status.value,
        "can_publish": decision.can_publish,
        "reasons": list(decision.reasons),
    }

    with (root / "validation_summary.json").open(
        "x",
        encoding="utf-8",
    ) as file:

        json.dump(
            summary,
            file,
            indent=2,
            allow_nan=False,
        )

    print("\nEXCELTRUST VALIDATION DEMONSTRATION")
    print("=" * 55)

    for result in results:

        print(
            f"{result.check_name:30}"
            f"{result.status.value:12}"
            f"Observed: {result.observed}"
        )

    print("\nDATA QUALITY")
    print(json.dumps(dataset_quality, indent=2))

    print("\nVALIDATION SUMMARY")
    print(json.dumps(validation_quality, indent=2))

    print("\nPUBLICATION DECISION")
    print(decision.status.value)
    print("Can publish:", decision.can_publish)

    print("\nReports saved in:", root)


if __name__ == "__main__":

    main()
