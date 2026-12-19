"""Generate synthetic workbooks and run a new, isolated local multi-sheet batch."""
from pathlib import Path
from uuid import uuid4
import json

from openpyxl import Workbook
import yaml

from exceltrust.config import PipelineConfig
from exceltrust.orchestration.local_multi_batch import LocalMultiBatchExecutor
from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan


def main() -> int:
    root = Path("synthetic_data") / f"multi_worksheet_demo_{uuid4().hex[:8]}"
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    source = root / "inputs"
    destination = root / "outputs"
    source.mkdir(mode=0o700)
    destination.mkdir(mode=0o700)
    for index, filename in enumerate(("store_a.xlsx", "store_b.xlsx")):
        book = Workbook()
        sheet = book.active
        sheet.title = "Orders" if index == 0 else "Sales"
        if index:
            sheet.append(["Monthly sales report"])
        sheet.append(["OrderID" if index == 0 else "Order Number", "January", "February"])
        sheet.append(["001", 10, 12])
        sheet.append([f"00{index + 2}", 25 + index, 30])
        returns = book.create_sheet("Returns")
        returns.append(["ReturnID", "Amount"])
        returns.append([f"R{index + 1:03}", 5 + index])
        notes = book.create_sheet("Notes")
        notes.append(["Synthetic example; no confidential data."])
        book.save(source / filename)
        book.close()

    settings = {
        "project_name": "MULTI_WORKSHEET_DEMO",
        "source": {"type": "local", "local_path": str(source.absolute()), "extensions": [".xlsx"]},
        "destination": {"type": "local", "local_path": str(destination.absolute()),
                        "folder_prefix": "MULTI_WORKSHEET_DEMO"},
        "processing": {"engine": "openpyxl", "values_only": True,
                       "recalculate_formulas": False, "allow_cached_formula_values": True},
        "orchestration": {"working_directory": str((root / "work").absolute())},
    }
    config_path = root / "pipeline_config.yaml"
    config_path.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    plan_path = Path(__file__).resolve().parents[1] / "configs" / "multi_worksheet.example.json"
    result = LocalMultiBatchExecutor(PipelineConfig.model_validate(settings)).run(
        load_multi_worksheet_plan(plan_path), confirm_publication=True
    )
    print("Configuration file:", config_path)
    print(json.dumps(result, indent=2))
    if result["passed"]:
        print("Completion manifest:", Path(result["output_directory"]) / "BatchManifest.json")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
