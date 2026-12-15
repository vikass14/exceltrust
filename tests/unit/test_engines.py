"""Workbook profiling and engine selection tests."""

import pytest

from openpyxl import Workbook, load_workbook

from exceltrust.profiling.workbook_profiler import (
    WorkbookProfiler,
)

from exceltrust.profiling.complexity import (
    assess_complexity,
)

from exceltrust.engines.openpyxl_engine import (
    OpenPyXLEngine,
)

from exceltrust.engines.pandas_engine import (
    PandasEngine,
)

from exceltrust.engines.selector import (
    EngineSelector,
)

from exceltrust.governance.checksum import sha256_file

from exceltrust.exceptions import (
    EngineError,
    EngineSelectionError,
    FormulaValidationError,
    ProtectedWorkbookError,
    WorkbookProfilingError,
)


@pytest.fixture
def basic_workbook(tmp_path):

    path = tmp_path / "basic.xlsx"

    workbook = Workbook()

    sheet = workbook.active
    sheet.title = "Data"

    sheet.append(["ID", "Income"])
    sheet.append([1, 50000])
    sheet.append([2, 60000])

    workbook.save(path)
    workbook.close()

    return path


@pytest.fixture
def formula_workbook(tmp_path):

    path = tmp_path / "formulas.xlsx"

    workbook = Workbook()

    sheet = workbook.active

    sheet["A1"] = 10
    sheet["A2"] = 20
    sheet["A3"] = "=SUM(A1:A2)"

    workbook.save(path)
    workbook.close()

    return path


def test_profile_basic_workbook(basic_workbook):

    profile = WorkbookProfiler().profile(
        basic_workbook
    )

    assert profile.sheet_count == 1
    assert profile.total_populated_cells == 6
    assert profile.total_formulas == 0


def test_profile_formula_workbook(formula_workbook):

    profile = WorkbookProfiler().profile(
        formula_workbook
    )

    assert profile.total_formulas == 1
    assert profile.missing_formula_caches == 1


def test_profile_missing_file(tmp_path):

    with pytest.raises(WorkbookProfilingError):

        WorkbookProfiler().profile(
            tmp_path / "missing.xlsx"
        )


def test_profile_preserves_source(basic_workbook):

    before = sha256_file(basic_workbook)

    WorkbookProfiler().profile(basic_workbook)

    assert sha256_file(basic_workbook) == before


def test_profile_scan_limit(basic_workbook):

    with pytest.raises(WorkbookProfilingError):

        WorkbookProfiler(
            max_scan_cells=1
        ).profile(basic_workbook)


def test_complexity_score(basic_workbook):

    profile = WorkbookProfiler().profile(
        basic_workbook
    )

    result = assess_complexity(profile)

    assert 0 <= result.score <= 100
    assert result.level == "low"


def test_formula_complexity(
    basic_workbook,
    formula_workbook,
):

    profiler = WorkbookProfiler()

    basic = assess_complexity(
        profiler.profile(basic_workbook)
    )

    formula = assess_complexity(
        profiler.profile(formula_workbook)
    )

    assert formula.score > basic.score


def test_select_openpyxl(basic_workbook):

    profile = WorkbookProfiler().profile(
        basic_workbook
    )

    decision = EngineSelector().select(profile)

    assert decision.engine == "openpyxl"


def test_select_pandas(basic_workbook):

    profile = WorkbookProfiler().profile(
        basic_workbook
    )

    decision = EngineSelector().select(
        profile,
        operation="tabular",
    )

    assert decision.engine == "pandas"


def test_recalculation_unavailable(formula_workbook):

    profile = WorkbookProfiler().profile(
        formula_workbook
    )

    with pytest.raises(EngineSelectionError):

        EngineSelector().select(
            profile,
            recalculate_formulas=True,
        )


def test_missing_cache_rejected(formula_workbook):

    profile = WorkbookProfiler().profile(
        formula_workbook
    )

    with pytest.raises(EngineSelectionError):

        EngineSelector().select(
            profile,
            recalculate_formulas=False,
            allow_cached_values=True,
        )


def test_unknown_engine(basic_workbook):

    profile = WorkbookProfiler().profile(
        basic_workbook
    )

    with pytest.raises(EngineSelectionError):

        EngineSelector().select(
            profile,
            preferred_engine="unknown",
        )


def test_values_only_conversion(
    basic_workbook,
    tmp_path,
):

    destination = tmp_path / "output.xlsx"

    result = OpenPyXLEngine().convert_values_only(
        basic_workbook,
        destination,
    )

    assert destination.exists()
    assert result.formulas_replaced == 0

    workbook = load_workbook(destination)

    try:

        assert workbook["Data"]["B2"].value == 50000

    finally:

        workbook.close()


def test_conversion_preserves_source(
    basic_workbook,
    tmp_path,
):

    before = sha256_file(basic_workbook)

    OpenPyXLEngine().convert_values_only(
        basic_workbook,
        tmp_path / "output.xlsx",
    )

    assert sha256_file(basic_workbook) == before


def test_formula_cache_required(
    formula_workbook,
    tmp_path,
):

    destination = tmp_path / "output.xlsx"

    with pytest.raises(FormulaValidationError):

        OpenPyXLEngine().convert_values_only(
            formula_workbook,
            destination,
            allow_cached_values=True,
        )

    assert not destination.exists()


def test_existing_output_preserved(
    basic_workbook,
    tmp_path,
):

    destination = tmp_path / "output.xlsx"

    destination.write_bytes(b"keep original")

    with pytest.raises(EngineError):

        OpenPyXLEngine().convert_values_only(
            basic_workbook,
            destination,
        )

    assert destination.read_bytes() == b"keep original"


def test_source_overwrite_rejected(basic_workbook):

    with pytest.raises(EngineError):

        OpenPyXLEngine().convert_values_only(
            basic_workbook,
            basic_workbook,
        )


def test_protected_workbook_rejected(
    basic_workbook,
    tmp_path,
):

    workbook = load_workbook(basic_workbook)

    workbook.active.protection.sheet = True

    workbook.save(basic_workbook)
    workbook.close()

    with pytest.raises(ProtectedWorkbookError):

        OpenPyXLEngine().convert_values_only(
            basic_workbook,
            tmp_path / "output.xlsx",
        )


def test_pandas_extraction(basic_workbook):

    tables = PandasEngine().read_tables(
        basic_workbook
    )

    assert "Data" in tables
    assert len(tables["Data"]) == 2

    assert list(tables["Data"].columns) == [
        "ID", "Income"
    ]


def test_pandas_conversion_rejected(
    basic_workbook,
    tmp_path,
):

    with pytest.raises(EngineError):

        PandasEngine().convert_values_only(
            basic_workbook,
            tmp_path / "output.xlsx",
        )


def test_engine_registry():

    engines = EngineSelector().available_engines()

    assert engines["openpyxl"].available
    assert engines["pandas"].available
    assert not engines["xlwings"].available
    assert not engines["spire"].available
