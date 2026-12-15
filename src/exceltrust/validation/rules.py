"""Declarative YAML validation rules."""

from pathlib import Path
from typing import Literal

import pandas as pd
import yaml

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from exceltrust.exceptions import ConfigurationError

from exceltrust.models import (
    ValidationResult,
    ValidationStatus,
    Severity,
)

from exceltrust.validation.consistency import (
    ConsistencyValidator,
)


class ValidationRule(BaseModel):

    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
    )

    name: str = Field(min_length=1)

    type: Literal[
        "not_null",
        "unique",
        "range",
        "allowed_values",
        "relationship",
    ]

    column: str | None = None
    columns: list[str] | None = None

    minimum: float | None = None
    maximum: float | None = None

    values: list[str | int | float | bool] | None = None

    left: str | None = None
    right: str | None = None

    comparison: Literal[
        "lt", "le", "gt", "ge", "eq", "ne"
    ] | None = None

    allow_missing: bool = False

    severity: Literal[
        "warning", "error", "critical"
    ] = "error"

    @model_validator(mode="after")
    def validate_parameters(self):

        if self.type in {
            "not_null", "range", "allowed_values"
        }:

            if not self.column:
                raise ValueError("Column required.")

        if self.type == "unique":

            if not self.columns:

                raise ValueError(
                    "Identifier columns required."
                )

            if len(self.columns) != len(set(self.columns)):

                raise ValueError(
                    "Identifier columns must be distinct."
                )

        if self.type == "range":

            if self.minimum is None or self.maximum is None:

                raise ValueError(
                    "Minimum and maximum required."
                )

            if self.minimum > self.maximum:

                raise ValueError(
                    "Minimum exceeds maximum."
                )

        if self.type == "allowed_values":

            if not self.values:

                raise ValueError(
                    "Permitted values required."
                )

        if self.type == "relationship":

            if not self.left or not self.right or not self.comparison:

                raise ValueError(
                    "Relationship parameters required."
                )

        return self


class ValidationRuleSet(BaseModel):

    model_config = ConfigDict(extra="forbid")

    version: Literal["1.0"] = "1.0"

    rules: list[ValidationRule] = Field(
        min_length=1
    )

    @model_validator(mode="after")
    def unique_names(self):

        names = [
            rule.name
            for rule in self.rules
        ]

        if len(names) != len(set(names)):

            raise ValueError(
                "Validation rule names must be unique."
            )

        return self


def load_rules(
    path: str | Path,
) -> ValidationRuleSet:

    try:

        path = Path(path)

        if path.stat().st_size > 1024 * 1024:

            raise ValueError(
                "Validation configuration exceeds limit."
            )

        with path.open(
            "r",
            encoding="utf-8",
        ) as file:

            content = yaml.safe_load(file)

        return ValidationRuleSet.model_validate(
            content
        )

    except Exception:

        raise ConfigurationError(
            "Unable to load validation rules."
        ) from None


class RuleEngine:

    def __init__(self):

        self.validator = ConsistencyValidator()

    def evaluate(
        self,
        data: pd.DataFrame,
        rule_set: ValidationRuleSet,
    ) -> list[ValidationResult]:

        results = []

        for rule in rule_set.rules:

            try:

                result = self._evaluate_rule(
                    data, rule
                )

                status = result.status

                if (
                    status == ValidationStatus.FAILED
                    and rule.severity == "warning"
                    and result.check_name
                    != "validation_input_columns"
                ):

                    status = ValidationStatus.WARNING

                severity = Severity(rule.severity)

                if result.check_name == "validation_input_columns":

                    severity = Severity.ERROR

                result = result.model_copy(
                    update={
                        "check_name": rule.name,
                        "status": status,
                        "severity": severity,
                    }
                )

            except Exception:

                result = ValidationResult(
                    check_name=rule.name,
                    status=ValidationStatus.FAILED,
                    severity=Severity.ERROR,
                    message="Validation rule execution failed.",
                )

            results.append(result)

        return results

    def _evaluate_rule(self, data, rule):

        validator = self.validator

        if rule.type == "not_null":

            return validator.validate_not_null(
                data, rule.column
            )

        if rule.type == "unique":

            return validator.validate_unique(
                data, rule.columns
            )

        if rule.type == "range":

            return validator.validate_range(
                data,
                rule.column,
                rule.minimum,
                rule.maximum,
                rule.allow_missing,
            )

        if rule.type == "allowed_values":

            return validator.validate_allowed_values(
                data,
                rule.column,
                rule.values,
                rule.allow_missing,
            )

        if rule.type == "relationship":

            return validator.validate_relationship(
                data,
                rule.left,
                rule.right,
                rule.comparison,
                rule.allow_missing,
            )

        raise ConfigurationError(
            "Unsupported validation rule."
        )
