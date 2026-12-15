"""Unit tests for the validation subsystem."""

import pandas as pd
import pytest

from openpyxl import Workbook

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
)

from exceltrust.validation.schema import SchemaValidator

from exceltrust.validation.formulas import FormulaValidator

from exceltrust.validation.consistency import (
    ConsistencyValidator,
)

from exceltrust.validation.data_loss import (
    DataLossValidator,
)

from exceltrust.validation.quality import (
    DataQualityAssessor,
)

from exceltrust.validation.rules import (
    ValidationRuleSet,
    RuleEngine,
    load_rules,
)

from exceltrust.validation.gate import (
    ValidationGate,
    GateStatus,
)


@pytest.fixture
def sample_data():

    return pd.DataFrame(
        {
            "id": ["001", "002", "003"],
            "age": [25, 30, 35],
            "region": ["North", "South", "East"],
        }
    )


def test_schema_pass(sample_data):

    results = SchemaValidator().validate(
        sample_data,
        required_columns=["id", "age"],
    )

    assert all(
        r.status == ValidationStatus.PASSED
        for r in results
    )


def test_schema_missing_column(sample_data):

    results = SchemaValidator().validate(
        sample_data,
        required_columns=["income"],
    )

    assert any(
        r.status == ValidationStatus.FAILED
        for r in results
    )


def test_schema_unexpected_column(sample_data):

    results = SchemaValidator().validate(
        sample_data,
        required_columns=["id"],
        allow_extra_columns=False,
    )

    assert results[-1].status == ValidationStatus.FAILED


def test_schema_type(sample_data):

    results = SchemaValidator().validate(
        sample_data,
        required_columns=["age"],
        expected_types={"age": "int64"},
    )

    assert results[-1].status == ValidationStatus.PASSED


def test_schema_duplicate_columns():

    data = pd.DataFrame(
        [[1, 2]],
        columns=["id", "id"],
    )

    results = SchemaValidator().validate(
        data, ["id"]
    )

    assert results[0].status == ValidationStatus.FAILED


def test_not_null(sample_data):

    result = ConsistencyValidator().validate_not_null(
        sample_data, "id"
    )

    assert result.status == ValidationStatus.PASSED


def test_blank_identifier():

    data = pd.DataFrame(
        {"id": ["001", " ", None]}
    )

    result = ConsistencyValidator().validate_not_null(
        data, "id"
    )

    assert result.observed == 2


def test_unique_key(sample_data):

    result = ConsistencyValidator().validate_unique(
        sample_data, ["id"]
    )

    assert result.status == ValidationStatus.PASSED


def test_duplicate_keys():

    data = pd.DataFrame(
        {"id": [1, 1, 2]}
    )

    result = ConsistencyValidator().validate_unique(
        data, ["id"]
    )

    assert result.observed == 2


def test_composite_key():

    data = pd.DataFrame(
        {
            "id": [1, 1],
            "visit": [1, 2],
        }
    )

    result = ConsistencyValidator().validate_unique(
        data, ["id", "visit"]
    )

    assert result.status == ValidationStatus.PASSED


def test_range(sample_data):

    result = ConsistencyValidator().validate_range(
        sample_data, "age", 0, 120
    )

    assert result.status == ValidationStatus.PASSED


def test_invalid_range_values():

    data = pd.DataFrame(
        {"age": [-1, 150, "unknown", 25]}
    )

    result = ConsistencyValidator().validate_range(
        data, "age", 0, 120
    )

    assert result.observed == 3


def test_allowed_values(sample_data):

    result = (
        ConsistencyValidator().validate_allowed_values(
            sample_data,
            "region",
            ["North", "South"],
        )
    )

    assert result.observed == 1


def test_relationship():

    data = pd.DataFrame(
        {
            "start": [1, 5],
            "end": [3, 2],
        }
    )

    result = ConsistencyValidator().validate_relationship(
        data, "start", "end", "le"
    )

    assert result.observed == 1


def test_dataset_preservation(sample_data):

    results = DataLossValidator().compare_datasets(
        sample_data,
        sample_data.copy(),
        keys=["id"],
    )

    assert all(
        r.status == ValidationStatus.PASSED
        for r in results
    )


def test_dataset_reordered(sample_data):

    results = DataLossValidator().compare_datasets(
        sample_data,
        sample_data.iloc[::-1],
        keys=["id"],
    )

    assert all(
        r.status == ValidationStatus.PASSED
        for r in results
    )


def test_record_removed(sample_data):

    results = DataLossValidator().compare_datasets(
        sample_data,
        sample_data.iloc[:2],
        keys=["id"],
    )

    assert results[0].observed == 1


def test_value_changed(sample_data):

    changed = sample_data.copy()
    changed.loc[0, "age"] = 26

    results = DataLossValidator().compare_datasets(
        sample_data,
        changed,
        keys=["id"],
    )

    assert any(
        r.check_name == "protected_values_changed"
        and r.observed == 1
        for r in results
    )


def test_completeness():

    data = pd.DataFrame(
        {"age": [25, None, 30, 35]}
    )

    report = DataQualityAssessor().assess_dataset(
        data
    )

    assert report["completeness_pct"] == 75.0


def test_empty_quality():

    data = pd.DataFrame(columns=["id"])

    report = DataQualityAssessor().assess_dataset(
        data
    )

    assert report["completeness_pct"] is None


def test_column_quality(sample_data):

    report = DataQualityAssessor().assess_columns(
        sample_data
    )

    assert len(report) == 3
    assert report["completeness_pct"].eq(100).all()


def test_formula_detection(tmp_path):

    path = tmp_path / "formula.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = "=1+1"
    workbook.save(path)
    workbook.close()

    results = FormulaValidator().validate(path)

    assert results[0].status == ValidationStatus.FAILED


def test_excel_error_detection(tmp_path):

    path = tmp_path / "errors.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = "#DIV/0!"
    workbook.save(path)
    workbook.close()

    results = FormulaValidator().validate(path)

    assert any(
        r.check_name == "excel_cell_errors"
        and r.status == ValidationStatus.FAILED
        for r in results
    )


def test_workbook_value_preservation(tmp_path):

    before = tmp_path / "before.xlsx"
    after = tmp_path / "after.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = 25

    workbook.save(before)
    workbook.save(after)
    workbook.close()

    results = DataLossValidator().compare_workbooks(
        before, after
    )

    assert all(
        r.status == ValidationStatus.PASSED
        for r in results
    )


def test_workbook_changed_value(tmp_path):

    before = tmp_path / "before.xlsx"
    after = tmp_path / "after.xlsx"

    workbook = Workbook()
    workbook.active["A1"] = 25
    workbook.save(before)

    workbook.active["A1"] = 30
    workbook.save(after)
    workbook.close()

    results = DataLossValidator().compare_workbooks(
        before, after
    )

    assert any(
        r.check_name == "cell_values_changed"
        and r.observed == 1
        for r in results
    )


def test_yaml_rules():

    rules = load_rules(
        "configs/validation_rules.yaml"
    )

    assert len(rules.rules) == 6


def test_rule_engine(sample_data):

    rules = ValidationRuleSet.model_validate(
        {
            "rules": [
                {
                    "name": "valid_age",
                    "type": "range",
                    "column": "age",
                    "minimum": 0,
                    "maximum": 120,
                }
            ]
        }
    )

    results = RuleEngine().evaluate(
        sample_data, rules
    )

    assert results[0].status == ValidationStatus.PASSED


def test_gate_accept():

    results = [
        ValidationResult(
            check_name="schema",
            status=ValidationStatus.PASSED,
        )
    ]

    decision = ValidationGate().evaluate(
        results,
        required_checks=["schema"],
    )

    assert decision.status == GateStatus.ACCEPTED
    assert decision.can_publish


def test_gate_reject():

    results = [
        ValidationResult(
            check_name="schema",
            status=ValidationStatus.FAILED,
        )
    ]

    decision = ValidationGate().evaluate(
        results,
        required_checks=["schema"],
    )

    assert decision.status == GateStatus.REJECTED
    assert not decision.can_publish


def test_gate_missing_check():

    results = [
        ValidationResult(
            check_name="schema",
            status=ValidationStatus.PASSED,
        )
    ]

    decision = ValidationGate().evaluate(
        results,
        required_checks=["schema", "data_loss"],
    )

    assert not decision.can_publish


def test_gate_empty_evidence():

    decision = ValidationGate().evaluate(
        [],
        required_checks=["schema"],
    )

    assert not decision.can_publish


def test_gate_warning():

    results = [
        ValidationResult(
            check_name="range",
            status=ValidationStatus.WARNING,
        )
    ]

    decision = ValidationGate().evaluate(
        results,
        required_checks=["range"],
    )

    assert decision.status == GateStatus.REVIEW_REQUIRED
    assert not decision.can_publish


def test_gate_skipped():

    results = [
        ValidationResult(
            check_name="schema",
            status=ValidationStatus.SKIPPED,
        )
    ]

    decision = ValidationGate().evaluate(
        results,
        required_checks=["schema"],
    )

    assert decision.status == GateStatus.REJECTED
    assert not decision.can_publish
