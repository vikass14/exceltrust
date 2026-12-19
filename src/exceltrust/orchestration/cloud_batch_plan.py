"""Explicit, separately fingerprinted configuration for one cloud merge sheet."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from exceltrust.exceptions import PipelineError
from exceltrust.transformations.batch_harmonisation import HarmonisationPlan
from exceltrust.transformations.merging import DataMerger


def _names(values, *, required=False):
    if (
        (required and not values) or len(set(values)) != len(values)
        or any(not value.strip() for value in values)
        or DataMerger.RESERVED_COLUMNS.intersection(values)
    ):
        raise ValueError("Invalid or duplicate column selection.")


class BatchHarmonisationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    canonical_columns: tuple[StrictStr, ...]
    required_columns: tuple[StrictStr, ...] = ()
    source_mappings: dict[StrictStr, dict[StrictStr, StrictStr]] = Field(default_factory=dict)
    keep_unmapped: StrictBool = False

    @model_validator(mode="after")
    def check(self):
        _names(self.canonical_columns, required=True)
        _names(self.required_columns)
        if not set(self.required_columns).issubset(self.canonical_columns):
            raise ValueError("Required columns must be canonical.")
        for name, mapping in self.source_mappings.items():
            if not name.strip() or any(not column.strip() for column in mapping):
                raise ValueError("Invalid mapping.")
            if not set(mapping.values()).issubset(self.canonical_columns):
                raise ValueError("Mapping target must be canonical.")
        return self

    def to_plan(self):
        return HarmonisationPlan(
            self.canonical_columns, self.required_columns,
            {name: dict(mapping) for name, mapping in self.source_mappings.items()},
            self.keep_unmapped,
        )


class CloudBatchPlan(BaseModel):
    """No inferred keys, sheet or reshape selections; limits are explicit."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    sheet_name: StrictStr
    header_row: StrictInt = Field(default=1, ge=1, le=1_048_576)
    duplicate_key_columns: tuple[StrictStr, ...] = ()
    long_id_columns: tuple[StrictStr, ...]
    long_value_columns: tuple[StrictStr, ...]
    notes_sheets: tuple[StrictStr, ...] = ()
    require_notes: StrictBool = False
    harmonisation: BatchHarmonisationConfig | None = None
    max_sources: StrictInt = Field(default=100, ge=1, le=1000)
    max_total_source_bytes: StrictInt = Field(default=512 * 1024**2, gt=0)
    max_cells_per_stage: StrictInt = Field(default=1_000_000, ge=1, le=3_000_000)

    @model_validator(mode="after")
    def check(self):
        for name in (self.sheet_name, *self.notes_sheets):
            if not name.strip() or len(name) > 31 or any(c in name for c in "[]:*?/" + chr(92)):
                raise ValueError("Invalid worksheet selection.")
        if len(set(self.notes_sheets)) != len(self.notes_sheets):
            raise ValueError("Duplicate notes worksheet.")
        if self.require_notes and not self.notes_sheets:
            raise ValueError("Required notes need explicit sheet names.")
        _names(self.duplicate_key_columns)
        _names(self.long_id_columns, required=True)
        _names(self.long_value_columns, required=True)
        if set(self.long_id_columns).intersection(self.long_value_columns):
            raise ValueError("Long format roles overlap.")
        return self

    def fingerprint(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False)
        return sha256(payload.encode("utf-8")).hexdigest()


def load_batch_plan(path: str | Path) -> CloudBatchPlan:
    try:
        with Path(path).open("rb") as stream:
            payload = stream.read(1_048_577)
        if len(payload) > 1_048_576:
            raise ValueError("Plan exceeds size limit.")
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate configuration key.")
                result[key] = value
            return result
        return CloudBatchPlan.model_validate(json.loads(payload, object_pairs_hook=unique_pairs))
    except Exception:
        raise PipelineError("Invalid cloud batch plan.") from None
