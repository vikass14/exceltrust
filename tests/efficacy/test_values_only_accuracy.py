"""Does values-only conversion give the same answers Excel computed?

The reference answers are the cached results Excel stores beside each
formula. A correct conversion must reproduce every one of them, keep every
non-formula cell untouched, leave no formulas behind, and never modify the
source workbook.
"""

from __future__ import annotations

import datetime

import pandas as pd
import pytest
from openpyxl import Workbook, load_workbook
from workbook_factory import inject_formula_caches

from exceltrust.engines.openpyxl_engine import OpenPyXLEngine
from exceltrust.engines.selector import EngineSelector
from exceltrust.exceptions import EngineSelectionError, FormulaValidationError
from exceltrust.governance.checksum import sha256_file
from exceltrust.profiling.workbook_profiler import WorkbookProfiler

pytestmark = pytest.mark.efficacy


EXPECTED = {
    ("Data", "D2"): 1.5,
    ("Data", "D3"): 1.0,
    ("Data", "D4"): 1.0,
    ("Data", "D5"): 3.5,
    ("Data", "E1"): "over",
    ("Data", "E2"): True,
    ("Summary", "B1"): 3.5,
    ("Summary", "B2"): "Total: 3.50",
}


def all_cells(path, data_only):

    workbook = load_workbook(path, data_only=data_only)

    try:
        return {
            (sheet.title, cell.coordinate): cell.value
            for sheet in workbook.worksheets
            for row in sheet.iter_rows()
            for cell in row
            if cell.value is not None
        }
    finally:
        workbook.close()


@pytest.fixture
def converted(excel_saved_workbook, tmp_path):

    destination = tmp_path / "out" / "budget_values.xlsx"

    result = OpenPyXLEngine().convert_values_only(
        excel_saved_workbook,
        destination,
        allow_cached_values=True,
    )

    return result, destination


def test_selector_routes_excel_saved_workbook_to_openpyxl(
    excel_saved_workbook,
):

    profile = WorkbookProfiler().profile(excel_saved_workbook)

    assert profile.total_formulas == len(EXPECTED)
    assert profile.missing_formula_caches == 0

    decision = EngineSelector().select(
        profile,
        recalculate_formulas=False,
        allow_cached_values=True,
    )

    assert decision.engine == "openpyxl"


def test_every_formula_result_matches_excel(converted):

    result, destination = converted
    values = all_cells(destination, data_only=False)

    assert result.formulas_replaced == len(EXPECTED)

    for key, expected in EXPECTED.items():
        assert values[key] == expected, key
        assert type(values[key]) is type(expected) or (
            isinstance(expected, float)
            and isinstance(values[key], (int, float))
        ), key


def test_non_formula_cells_are_untouched(
    excel_saved_workbook,
    converted,
):

    _, destination = converted

    before = all_cells(excel_saved_workbook, data_only=False)
    after = all_cells(destination, data_only=False)

    assert before.keys() == after.keys()

    for key, value in before.items():
        if key not in EXPECTED:
            assert after[key] == value, key


def test_output_equals_excel_view_of_source(
    excel_saved_workbook,
    converted,
):
    """Opening the output must look exactly like opening the source in
    Excel: what a user saw before is what they get after."""

    _, destination = converted

    assert all_cells(destination, data_only=False) == all_cells(
        excel_saved_workbook,
        data_only=True,
    )


def test_output_matches_independent_pandas_reading(
    excel_saved_workbook,
    converted,
):

    _, destination = converted

    source = pd.read_excel(excel_saved_workbook, sheet_name=None, header=None)
    output = pd.read_excel(destination, sheet_name=None, header=None)

    assert source.keys() == output.keys()

    for name in source:
        pd.testing.assert_frame_equal(source[name], output[name])


def test_no_formulas_remain(converted):

    _, destination = converted

    profile = WorkbookProfiler().profile(destination)

    assert profile.total_formulas == 0
    assert profile.missing_formula_caches == 0


def test_source_is_byte_for_byte_unchanged(excel_saved_workbook, tmp_path):

    before = sha256_file(excel_saved_workbook)

    OpenPyXLEngine().convert_values_only(
        excel_saved_workbook,
        tmp_path / "out.xlsx",
        allow_cached_values=True,
    )

    assert sha256_file(excel_saved_workbook) == before


def test_formatting_and_structure_survive(excel_saved_workbook, converted):

    _, destination = converted

    source = load_workbook(excel_saved_workbook)
    output = load_workbook(destination)

    try:
        assert source.sheetnames == output.sheetnames
        assert (
            output["Data"]["B6"].number_format
            == source["Data"]["B6"].number_format
            == "#,##0.00"
        )
    finally:
        source.close()
        output.close()


def test_cached_text_that_looks_like_formula_stays_text(tmp_path):
    """A formula whose result is the text "=1+1" must not turn back into
    a live formula after conversion (a formula-injection risk)."""

    path = tmp_path / "injection.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = '=CONCAT("=","1+1")'
    workbook.save(path)

    inject_formula_caches(path, {"sheet1.xml": {"A1": "=1+1"}})

    destination = tmp_path / "out.xlsx"

    OpenPyXLEngine().convert_values_only(
        path,
        destination,
        allow_cached_values=True,
    )

    assert WorkbookProfiler().profile(destination).total_formulas == 0

    cell = load_workbook(destination).active["A1"]

    assert cell.value == "=1+1"
    assert cell.data_type == "s"


def test_date_results_keep_their_meaning(tmp_path):

    path = tmp_path / "dates.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = "=DATE(2025,12,9)"
    workbook.active["A1"].number_format = "yyyy-mm-dd"
    workbook.save(path)

    inject_formula_caches(path, {"sheet1.xml": {"A1": 46000}})

    destination = tmp_path / "out.xlsx"

    OpenPyXLEngine().convert_values_only(
        path,
        destination,
        allow_cached_values=True,
    )

    cell = load_workbook(destination).active["A1"]

    assert cell.value == datetime.datetime(2025, 12, 9)
    assert cell.number_format == "yyyy-mm-dd"


@pytest.mark.parametrize("cached", [0, 0.0, False, -1.25, 1e-12, 10**15])
def test_falsy_and_extreme_numbers_are_preserved(tmp_path, cached):

    path = tmp_path / "edge.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = "=X1"
    workbook.save(path)

    inject_formula_caches(path, {"sheet1.xml": {"A1": cached}})

    destination = tmp_path / "out.xlsx"

    OpenPyXLEngine().convert_values_only(
        path,
        destination,
        allow_cached_values=True,
    )

    value = load_workbook(destination).active["A1"].value

    assert value == cached
    assert isinstance(value, bool) == isinstance(cached, bool)


def test_error_results_are_refused_not_written(tmp_path):

    path = tmp_path / "errors.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = "=1/0"
    workbook.save(path)

    inject_formula_caches(path, {"sheet1.xml": {"A1": "#DIV/0!"}})

    destination = tmp_path / "out.xlsx"

    with pytest.raises(FormulaValidationError):
        OpenPyXLEngine().convert_values_only(
            path,
            destination,
            allow_cached_values=True,
        )

    assert not destination.exists()


def test_selector_and_engine_agree_on_error_caches(tmp_path):
    """An error result such as #DIV/0! is not a usable value, so the
    profiler must report it and the selector must refuse up front."""

    path = tmp_path / "errors.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = "=1/0"
    workbook.save(path)

    inject_formula_caches(path, {"sheet1.xml": {"A1": "#DIV/0!"}})

    profile = WorkbookProfiler().profile(path)

    assert profile.missing_formula_caches == 1

    with pytest.raises(EngineSelectionError):
        EngineSelector().select(
            profile,
            recalculate_formulas=False,
            allow_cached_values=True,
        )


def test_empty_string_results_are_converted(tmp_path):
    """IF(x,"",y) blanks are everywhere in real workbooks. Excel shows them
    as empty cells, so the values-only output leaves those cells empty."""

    path = tmp_path / "blank.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = '=IF(TRUE,"","x")'
    workbook.active["A2"] = '=IF(FALSE,"","x")'
    workbook.active["A3"] = 5
    workbook.save(path)

    inject_formula_caches(path, {"sheet1.xml": {"A1": "", "A2": "x"}})

    profile = WorkbookProfiler().profile(path)

    assert profile.missing_formula_caches == 0
    assert profile.blank_formula_results == 1

    destination = tmp_path / "out.xlsx"

    result = OpenPyXLEngine().convert_values_only(
        path,
        destination,
        allow_cached_values=True,
    )

    assert result.formulas_replaced == 2

    sheet = load_workbook(destination).active

    assert sheet["A1"].value is None
    assert sheet["A2"].value == "x"
    assert sheet["A3"].value == 5


def test_formula_without_any_cache_is_still_refused(tmp_path):
    """The blank-result fix must not let uncached formulas through."""

    path = tmp_path / "uncached.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = '=IF(TRUE,"","x")'
    workbook.save(path)

    assert WorkbookProfiler().profile(path).missing_formula_caches == 1

    with pytest.raises(FormulaValidationError):
        OpenPyXLEngine().convert_values_only(
            path,
            tmp_path / "out.xlsx",
            allow_cached_values=True,
        )


def test_larger_workbook_converts_exactly(tmp_path):
    """2,000 formulas over 10,000 cells: every result must match."""

    path = tmp_path / "large.xlsx"

    workbook = Workbook()
    sheet = workbook.active

    expected = {}

    for row in range(1, 2001):
        a, b = row, row * 0.5
        sheet.append([f"r{row}", a, b, row % 7, f"=B{row}+C{row}"])
        expected[f"E{row}"] = a + b

    workbook.save(path)
    inject_formula_caches(path, {"sheet1.xml": expected})

    destination = tmp_path / "out.xlsx"

    result = OpenPyXLEngine().convert_values_only(
        path,
        destination,
        allow_cached_values=True,
    )

    assert result.formulas_replaced == 2000

    output = load_workbook(destination, read_only=True)

    try:
        for (coordinate, value), cell in zip(
            expected.items(),
            (row[0] for row in output.active.iter_rows(min_col=5, max_col=5)),
        ):
            assert cell.value == value, coordinate
    finally:
        output.close()
