"""Comprehensive synthetic ExcelTrust demonstration."""

import sys

from pathlib import Path
from uuid import uuid4

import yaml

# Allow execution directly from the examples directory.

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1]),
)

from synthetic_data.generator import (
    SyntheticWorkbookGenerator,
)


def main():

    root = (
        Path("synthetic_data")
        / f"comprehensive_demo_{uuid4().hex[:8]}"
    )

    generator = SyntheticWorkbookGenerator(
        seed=42
    )

    generated = generator.generate_suite(
        output_directory=root,
        n_rows=100,
    )

    config = {

        "project_name": "ExcelTrust Comprehensive Demo",

        "source": {
            "type": "local",
            "local_path": str(root),
            "extensions": [".xlsx"],
            "recursive": False,
        },

        "destination": {
            "type": "local",
            "local_path": "outputs",
            "folder_prefix": "COMPREHENSIVE_DEMO",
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

        "reporting": {
            "formats": [
                "excel",
                "csv",
                "json",
                "html",
            ],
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

    print("\nEXCELTRUST COMPREHENSIVE DEMO")
    print("=" * 60)

    print(
        "Synthetic workbooks:",
        len(generated),
    )

    for name, path in generated.items():

        print(
            f"{name:<35}"
            f"{path.stat().st_size:>10} bytes"
        )

    print("\nConfiguration:")
    print(config_path)

    print("\nRun the pipeline using:")

    print(
        f'exceltrust run --config "{config_path}"'
    )


if __name__ == "__main__":

    main()
