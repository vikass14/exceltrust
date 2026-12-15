"""Does the profiler see what is really in a workbook?

Workbooks are built with known features, so every count has a ground truth.
Risky features must also stop the conservative openpyxl engine.
"""

from __future__ import annotations

import zipfile

import pytest
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.worksheet.table import Table

from exceltrust.engines.openpyxl_engine import OpenPyXLEngine
from exceltrust.engines.selector import EngineSelector
from exceltrust.exceptions import (
    EngineError,
    EngineSelectionError,
    ProtectedWorkbookError,
)
from exceltrust.profiling.complexity import assess_complexity
from exceltrust.profiling.workbook_profiler import WorkbookProfiler

pytestmark = pytest.mark.efficacy


@pytest.fixture
def featured(tmp_path):

    path = tmp_path / "featured.xlsx"

    book = Workbook()

    sheet = book.active
    sheet.title = "Main"
    sheet.append(["Region", "Sales"])
    for index in range(1, 11):
        sheet.append([f"R{index}", index * 100])
    sheet.merge_cells("D1:E1")
    sheet.merge_cells("D2:D4")
    sheet.row_dimensions[5].hidden = True
    sheet.row_dimensions[6].hidden = True
    sheet.column_dimensions["F"].hidden = True
    sheet.add_table(Table(displayName="SalesTable", ref="A1:B11"))
    sheet["C1"] = "=SUM(B2:B11)"

    hidden = book.create_sheet("Hidden")
    hidden["A1"] = 1
    hidden.sheet_state = "hidden"

    locked = book.create_sheet("Locked")
    locked["A1"] = "x"
    locked.protection.sheet = True

    book.save(path)

    return path


def test_counts_match_ground_truth(featured):

    profile = WorkbookProfiler().profile(featured)
    sheets = {sheet.name: sheet for sheet in profile.sheets}

    main = sheets["Main"]

    assert profile.sheet_count == 3
    assert main.populated_cells == 2 + 20 + 1
    assert main.formula_cells == 1
    assert main.missing_formula_caches == 1
    assert main.merged_ranges == 2
    assert main.hidden_rows == 2
    assert main.hidden_columns == 1
    assert main.tables == 1
    assert sheets["Hidden"].state == "hidden"
    assert sheets["Locked"].protected
    assert profile.protected_sheets == 1


def test_protected_workbook_is_refused(featured, tmp_path):

    with pytest.raises(ProtectedWorkbookError):
        OpenPyXLEngine().convert_values_only(
            featured,
            tmp_path / "out.xlsx",
            allow_cached_values=True,
        )


def add_parts(path, parts):

    temporary = path.with_name("tmp.zip")

    with zipfile.ZipFile(path) as source, zipfile.ZipFile(
        temporary, "w", zipfile.ZIP_DEFLATED
    ) as target:
        for item in source.infolist():
            target.writestr(item, source.read(item.filename))
        for name, data in parts.items():
            target.writestr(name, data)

    temporary.replace(path)


@pytest.fixture
def plain(tmp_path):

    path = tmp_path / "plain.xlsx"

    book = Workbook()
    book.active.append(["a", 1])
    book.save(path)

    return path


@pytest.mark.parametrize(
    "part,flag",
    [
        ("xl/vbaProject.bin", "has_macros"),
        ("xl/externalLinks/externalLink1.xml", "has_external_links"),
        ("xl/pivotTables/pivotTable1.xml", "has_pivot_tables"),
        ("xl/slicers/slicer1.xml", "has_advanced_objects"),
        ("xl/model/item.data", "has_advanced_objects"),
        ("xl/connections.xml", "has_advanced_objects"),
    ],
)
def test_risky_parts_are_flagged_and_block_openpyxl(plain, tmp_path, part, flag):

    add_parts(plain, {part: b"x"})

    profile = WorkbookProfiler().profile(plain)

    assert getattr(profile, flag)
    assert assess_complexity(profile).score > 0

    with pytest.raises(EngineSelectionError):
        EngineSelector().select(profile, preferred_engine="openpyxl")

    with pytest.raises(EngineError):
        OpenPyXLEngine().convert_values_only(plain, tmp_path / "out.xlsx")


def test_charts_are_counted(plain):

    from openpyxl import load_workbook

    book = load_workbook(plain)
    chart = BarChart()
    chart.add_data(Reference(book.active, min_col=2, min_row=1, max_row=1))
    book.active.add_chart(chart, "D2")
    book.save(plain)

    profile = WorkbookProfiler().profile(plain)

    assert profile.sheets[0].charts == 1
    assert profile.has_advanced_objects


def test_cell_comments_block_conversion(plain, tmp_path):
    """Comments live under xl/drawings/, so the profiler treats them as
    advanced objects. That is safe but strict: a workbook whose only
    feature is a cell comment cannot use the openpyxl engine."""

    from openpyxl import load_workbook

    book = load_workbook(plain)
    book.active["A1"].comment = Comment("check this", "reviewer")
    book.save(plain)

    assert WorkbookProfiler().profile(plain).has_advanced_objects

    with pytest.raises(EngineError):
        OpenPyXLEngine().convert_values_only(plain, tmp_path / "out.xlsx")


def test_complexity_rises_with_risk(plain, featured):

    profiler = WorkbookProfiler()

    simple = assess_complexity(profiler.profile(plain))
    richer = assess_complexity(profiler.profile(featured))

    assert simple.level == "low"
    assert richer.score > simple.score
    assert "Workbook or worksheets are protected." in richer.warnings
