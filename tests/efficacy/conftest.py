"""Shared fixtures for efficacy tests.

Efficacy tests check that ExcelTrust achieves its purpose on realistic
workbooks: values survive conversion exactly, tampering is detected, and
unsafe inputs are refused. They complement the unit tests in tests/unit.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from openpyxl import Workbook
from workbook_factory import inject_formula_caches


@pytest.fixture
def excel_saved_workbook(tmp_path: Path) -> Path:
    """A two-sheet workbook with formulas and Excel-style cached results.

    Cached results are the values Excel itself would compute, so they act as
    the reference answers for the values-only conversion.
    """

    path = tmp_path / "budget.xlsx"

    workbook = Workbook()

    data = workbook.active
    data.title = "Data"
    data.append(["Item", "Qty", "Price", "Total"])
    data.append(["Apples", 3, 0.5, "=B2*C2"])
    data.append(["Pears", 4, 0.25, "=B3*C3"])
    data.append(["Plums", 10, 0.1, "=B4*C4"])
    data["D5"] = "=SUM(D2:D4)"
    data["E1"] = '=IF(D5>3,"over","under")'
    data["E2"] = "=D5>3"
    data["B6"] = 1234.5678
    data["B6"].number_format = "#,##0.00"

    summary = workbook.create_sheet("Summary")
    summary["A1"] = "Grand total"
    summary["B1"] = "=Data!D5"
    summary["A2"] = "Label"
    summary["B2"] = '="Total: "&TEXT(Data!D5,"0.00")'

    workbook.save(path)
    workbook.close()

    inject_formula_caches(
        path,
        {
            "sheet1.xml": {
                "D2": 1.5,
                "D3": 1.0,
                "D4": 1.0,
                "D5": 3.5,
                "E1": "over",
                "E2": True,
            },
            "sheet2.xml": {
                "B1": 3.5,
                "B2": "Total: 3.50",
            },
        },
    )

    return path
