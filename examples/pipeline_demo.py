"""Synthetic end-to-end ExcelTrust demonstration."""

from pathlib import Path
from uuid import uuid4

import yaml

from openpyxl import Workbook


def create_workbook(path, kind):

    workbook = Workbook()

    sheet = workbook.active
    sheet.title = "Participants"

    sheet.append(
        ["Participant ID", "Age", "Region"]
    )

    sheet.append(["001", 25, "North"])
    sheet.append(["002", 30, "South"])
    sheet.append(["003", 35, "East"])

    if kind == "excel_error":

        sheet["B2"] = "#DIV/0!"

    elif kind == "missing_formula_cache":

        sheet["B2"] = "=20+5"

    workbook.save(path)
    workbook.close()


def main():

    root = (
        Path("synthetic_data")
        / f"pipeline_demo_{uuid4().hex[:8]}"
    )

    root.mkdir(
        parents=True,
        exist_ok=False,
    )

    create_workbook(
        root / "valid_project_a.xlsx",
        "valid",
    )

    create_workbook(
        root / "valid_project_b.xlsx",
        "valid",
    )

    create_workbook(
        root / "invalid_excel_error.xlsx",
        "excel_error",
    )

    create_workbook(
        root / "invalid_formula_cache.xlsx",
        "missing_formula_cache",
    )

    config = {
        "project_name": "ExcelTrust Pipeline Demo",
        "source": {
            "type": "local",
            "local_path": str(root),
            "extensions": [".xlsx"],
            "recursive": False,
        },
        "destination": {
            "type": "local",
            "local_path": "outputs",
            "folder_prefix": "PIPELINE_DEMO",
            "filename_suffix": "_values_only",
            "timestamped_folder": True,
            "overwrite": False,
        },
        "processing": {
            "engine": "openpyxl",
            "values_only": True,
            "recalculate_formulas": False,
            "allow_cached_formula_values": True,
            "max_workers": 1,
        },
        "orchestration": {
            "failure_policy": "continue",
        },
    }

    config_path = root / "pipeline_config.yaml"

    with config_path.open(
        "x",
        encoding="utf-8",
    ) as file:

        yaml.safe_dump(
            config,
            file,
            sort_keys=False,
        )

    print("Synthetic workbooks created:", root)

    print("\nExecute the following command:\n")

    print(
        f"exceltrust run --config {config_path}"
    )


if __name__ == "__main__":

    main()
