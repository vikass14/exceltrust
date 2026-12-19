"""Strict, generic multi-worksheet batch configuration."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from exceltrust.exceptions import PipelineError
from exceltrust.governance.security import validate_filename
from exceltrust.orchestration.cloud_batch_plan import BatchHarmonisationConfig, _names
from exceltrust.orchestration.worksheet_layout import TableLayout
from exceltrust.transformations.merging import DataMerger
from exceltrust.validation.rules import ValidationRuleSet


def _workbook_name(name: str) -> None:
    try:
        validate_filename(name)
    except Exception:
        raise ValueError("Invalid workbook label.") from None
    if len(name) > 255 or Path(name).suffix.lower() != ".xlsx":
        raise ValueError("Source labels must be XLSX filenames.")


def _sheet_name(name: str) -> None:
    if not name.strip() or len(name) > 31 or any(
        c in name for c in "[]:*?/" + chr(92)
    ) or any(ord(c) < 32 for c in name):
        raise ValueError("Invalid worksheet name.")


class WorksheetLayout(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sheet_name: StrictStr
    header_row: StrictInt = Field(default=1, ge=1, le=1_048_576)

    table_layout: TableLayout | None = None

    @model_validator(mode="after")
    def check_layout(self):
        _sheet_name(self.sheet_name)
        if self.table_layout is not None:
            self.table_layout.rows(self.header_row)
        return self


class WorksheetPlan(WorksheetLayout):
    worksheet_id: StrictStr = Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    include_sources: tuple[StrictStr, ...] = ()
    source_layouts: dict[StrictStr, WorksheetLayout] = Field(default_factory=dict)
    duplicate_key_columns: tuple[StrictStr, ...] = ()
    long_id_columns: tuple[StrictStr, ...] = ()
    long_value_columns: tuple[StrictStr, ...] = ()
    notes_sheets: tuple[StrictStr, ...] = ()
    require_notes: StrictBool = False
    harmonisation: BatchHarmonisationConfig | None = None
    validation_rules: ValidationRuleSet | None = None
    allow_rule_warnings: StrictBool = False

    @model_validator(mode="after")
    def check_selection(self):
        try:
            validate_filename(self.worksheet_id)
        except Exception:
            raise ValueError("Invalid worksheet ID.") from None
        for name in (*self.include_sources, *self.source_layouts):
            _workbook_name(name)
        if len(set(name.casefold() for name in self.include_sources)) != len(self.include_sources):
            raise ValueError("Duplicate selected source.")
        if self.include_sources and not set(self.source_layouts).issubset(self.include_sources):
            raise ValueError("Override outside the selected sources.")
        for names in (self.duplicate_key_columns, self.long_id_columns, self.long_value_columns):
            _names(names)
        if bool(self.long_id_columns) != bool(self.long_value_columns):
            raise ValueError("Long-format roles must both be supplied or both omitted.")
        if set(self.long_id_columns) & set(self.long_value_columns):
            raise ValueError("Long-format roles overlap.")
        for name in self.notes_sheets:
            _sheet_name(name)
        if len(set(self.notes_sheets)) != len(self.notes_sheets):
            raise ValueError("Duplicate notes sheet.")
        if self.require_notes and not self.notes_sheets:
            raise ValueError("Required notes need explicit names.")
        if self.validation_rules:
            for rule in self.validation_rules.rules:
                refs = [rule.column, rule.left, rule.right, *(rule.columns or [])]
                if any(ref in DataMerger.RESERVED_COLUMNS for ref in refs):
                    raise ValueError("Business rules cannot reference provenance columns.")
        if self.allow_rule_warnings and self.validation_rules is None:
            raise ValueError("Warning acceptance requires explicit rules.")
        return self


class MultiWorksheetPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: StrictStr = Field(default="1.0", pattern=r"^1\.0$")
    worksheets: tuple[WorksheetPlan, ...] = Field(min_length=1, max_length=32)
    max_sources: StrictInt = Field(default=100, ge=1, le=1000)
    max_total_source_bytes: StrictInt = Field(default=512 * 1024**2, gt=0)
    max_cells_per_stage: StrictInt = Field(default=1_000_000, ge=1, le=3_000_000)
    max_total_merged_cells: StrictInt = Field(default=3_000_000, gt=0, le=96_000_000)
    max_total_output_bytes: StrictInt = Field(default=512 * 1024**2, gt=0, le=10 * 1024**3)

    @model_validator(mode="after")
    def check_ids(self):
        ids = [sheet.worksheet_id for sheet in self.worksheets]
        if len(ids) != len(set(ids)):
            raise ValueError("Worksheet IDs must be unique.")
        return self

    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json")
        for sheet in payload["worksheets"]:
            for layout in (sheet, *sheet["source_layouts"].values()):
                if layout["table_layout"] is None:
                    del layout["table_layout"]
        return sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()).hexdigest()

    def select(self, names: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
        """Every accepted source must contribute; no implicit dropping."""
        if not names or len(names) > self.max_sources:
            raise PipelineError("Invalid source count.")
        for name in names:
            _workbook_name(name)
        if len(set(n.casefold() for n in names)) != len(names):
            raise PipelineError("Duplicate source labels.")
        selected = {}
        covered = set()
        available = set(names)
        for sheet in self.worksheets:
            wanted = set(sheet.include_sources) if sheet.include_sources else available
            if not wanted.issubset(available) or not set(sheet.source_layouts).issubset(wanted):
                raise PipelineError("Worksheet selection refers to an unknown source.")
            if sheet.harmonisation and not set(sheet.harmonisation.source_mappings).issubset(wanted):
                raise PipelineError("Column mapping refers to an unselected source.")
            selected[sheet.worksheet_id] = tuple(n for n in names if n in wanted)
            covered.update(wanted)
        if covered != available:
            raise PipelineError("A source is not selected by any worksheet.")
        return selected


def load_multi_worksheet_plan(path: str | Path) -> MultiWorksheetPlan:
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate configuration key.")
            result[key] = value
        return result
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("Plan too large.")
        return MultiWorksheetPlan.model_validate(json.loads(raw, object_pairs_hook=unique_pairs))
    except Exception:
        raise PipelineError("Invalid multi-worksheet plan.") from None
