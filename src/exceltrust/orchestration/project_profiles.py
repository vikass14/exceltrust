"""Offline compilation of reusable project templates into exact batch plans.

Profiles contain worksheet rules, not storage destinations or credentials.
Bindings assign each eligible workbook label to exactly one explicit role.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError, model_validator

from exceltrust.exceptions import PipelineError
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import directory_identity, reject_symbolic_links
from exceltrust.governance.security import validate_filename
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan, WorksheetLayout, _workbook_name
from exceltrust.transformations.merging import DataMerger

MAX_JSON_BYTES = 1_048_576
ID_PATTERN = r"^[a-z][a-z0-9_-]{0,47}$"
HASH_PATTERN = r"^[0-9a-f]{64}$"


class ProjectProfileError(PipelineError):
    """A profile, binding, or compiled-plan configuration is invalid."""


def _identifier(value: str) -> None:
    try:
        validate_filename(value)
    except Exception:
        raise ValueError("Invalid profile or role identifier.") from None


def _json_bytes(payload: Any, *, pretty: bool = False) -> bytes:
    """Canonical deterministic JSON with a bounded expansion size."""
    encoded = bytearray()
    encoder = json.JSONEncoder(sort_keys=True, ensure_ascii=True, allow_nan=False,
                               indent=2 if pretty else None,
                               separators=(",", ": ") if pretty else (",", ":"))
    for chunk in encoder.iterencode(payload):
        data = chunk.encode("ascii")
        if len(encoded) + len(data) + 1 > MAX_JSON_BYTES:
            raise ProjectProfileError("Configuration exceeds the JSON size limit.")
        encoded.extend(data)
    encoded.extend(b"\n")
    return bytes(encoded)


def _fingerprint(payload: Any) -> str:
    return sha256(_json_bytes(payload)).hexdigest()


class SourceRole(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role_id: StrictStr = Field(pattern=ID_PATTERN)
    min_files: StrictInt = Field(default=1, ge=0, le=1000)
    max_files: StrictInt = Field(default=1000, ge=1, le=1000)

    @model_validator(mode="after")
    def check_role(self):
        _identifier(self.role_id)
        if self.min_files > self.max_files:
            raise ValueError("Minimum workbook count exceeds maximum.")
        return self


class WorksheetRoles(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_roles: tuple[StrictStr, ...] = Field(min_length=1, max_length=32)
    role_layouts: dict[StrictStr, WorksheetLayout] = Field(default_factory=dict)
    role_mappings: dict[StrictStr, dict[StrictStr, StrictStr]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_roles(self):
        selected = set(self.source_roles)
        if len(selected) != len(self.source_roles):
            raise ValueError("Worksheet source roles must be distinct.")
        if not (set(self.role_layouts) | set(self.role_mappings)).issubset(selected):
            raise ValueError("Role override refers to an unselected role.")
        return self


class ProjectProfile(BaseModel):
    """A filename-independent template plus explicit worksheet-role metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: StrictStr = Field(default="1.0", pattern=r"^1\.0$")
    profile_id: StrictStr = Field(pattern=ID_PATTERN)
    description: StrictStr = Field(default="", max_length=500)
    roles: tuple[SourceRole, ...] = Field(min_length=1, max_length=32)
    template: MultiWorksheetPlan
    worksheet_roles: dict[StrictStr, WorksheetRoles]

    @model_validator(mode="after")
    def check_profile(self):
        _identifier(self.profile_id)
        role_ids = {role.role_id for role in self.roles}
        if len(role_ids) != len(self.roles):
            raise ValueError("Role IDs must be unique.")
        if sum(role.min_files for role in self.roles) > self.template.max_sources:
            raise ValueError("Minimum role counts exceed the plan source budget.")
        sheet_ids = {sheet.worksheet_id for sheet in self.template.worksheets}
        if set(self.worksheet_roles) != sheet_ids:
            raise ValueError("Every template worksheet needs exactly one role specification.")
        covered = set()
        for sheet in self.template.worksheets:
            if sheet.include_sources or sheet.source_layouts:
                raise ValueError("Profile templates cannot contain workbook-specific selections.")
            roles = self.worksheet_roles[sheet.worksheet_id]
            selected = set(roles.source_roles)
            if not selected.issubset(role_ids):
                raise ValueError("Worksheet refers to an unknown role.")
            covered.update(selected)
            harmonisation = sheet.harmonisation
            if harmonisation is None:
                if roles.role_mappings:
                    raise ValueError("Role mappings require a canonical harmonisation schema.")
                continue
            if harmonisation.source_mappings:
                raise ValueError("Profile templates cannot contain workbook-specific mappings.")
            canonical = set(harmonisation.canonical_columns)
            for mapping in roles.role_mappings.values():
                if (
                    any(not key.strip() for key in mapping)
                    or DataMerger.RESERVED_COLUMNS.intersection(mapping)
                    or not set(mapping.values()).issubset(canonical)
                    or len(set(mapping.values())) != len(mapping)
                ):
                    raise ValueError("Role mappings must use distinct canonical targets.")
            refs = set((*sheet.duplicate_key_columns, *sheet.long_id_columns, *sheet.long_value_columns))
            if sheet.validation_rules:
                for rule in sheet.validation_rules.rules:
                    refs.update(value for value in
                                (rule.column, rule.left, rule.right, *(rule.columns or []))
                                if value is not None)
            if not refs.issubset(canonical):
                raise ValueError("Profile report and validation columns must be canonical.")
        if covered != role_ids:
            raise ValueError("Every declared source role must contribute to a worksheet.")
        return self

    def fingerprint(self) -> str:
        return _fingerprint(self.model_dump(mode="json"))


class ProjectBindings(BaseModel):
    """Pin one set of actual workbook labels to one exact profile version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: StrictStr = Field(default="1.0", pattern=r"^1\.0$")
    profile_id: StrictStr = Field(pattern=ID_PATTERN)
    profile_sha256: StrictStr = Field(pattern=HASH_PATTERN)
    sources: dict[StrictStr, tuple[StrictStr, ...]]

    @model_validator(mode="after")
    def check_sources(self):
        _identifier(self.profile_id)
        if len(self.sources) > 32:
            raise ValueError("Binding role budget exceeded.")
        names = []
        for group in self.sources.values():
            if len(group) > 1000:
                raise ValueError("Binding workbook budget exceeded.")
            for name in group:
                _workbook_name(name)
                names.append(name)
        if len(names) > 1000:
            raise ValueError("Binding workbook budget exceeded.")
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError("A workbook can appear in only one binding position.")
        return self

    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json")
        payload["sources"] = {key: sorted(names) for key, names in payload["sources"].items()}
        return _fingerprint(payload)


def _read_json(path: str | Path) -> Any:
    """Read only a bounded regular JSON file, without duplicate keys."""
    path = Path(path).absolute()

    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key.")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("Non-finite JSON constant.")

    try:
        if path.suffix.lower() != ".json" or ".." in path.parts:
            raise ValueError("A JSON file is required.")
        reject_symbolic_links(path)
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_JSON_BYTES:
            raise ValueError("Invalid configuration file.")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or (
                opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns
            ) != (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
                raise ValueError("Configuration file changed before opening.")
            raw = stream.read(MAX_JSON_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(raw) != opened.st_size or len(raw) > MAX_JSON_BYTES or (
                opened.st_size, opened.st_mtime_ns
            ) != (after.st_size, after.st_mtime_ns):
                raise ValueError("Configuration file changed or exceeds the limit.")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs,
                          parse_constant=invalid_constant)
    except Exception:
        raise ProjectProfileError("Unable to read bounded JSON configuration.") from None


def load_project_profile(path: str | Path) -> ProjectProfile:
    try:
        return ProjectProfile.model_validate(_read_json(path))
    except ValidationError:
        raise ProjectProfileError("Invalid project profile schema or role configuration.") from None


def load_project_bindings(path: str | Path) -> ProjectBindings:
    try:
        return ProjectBindings.model_validate(_read_json(path))
    except ValidationError:
        raise ProjectProfileError("Invalid project bindings or duplicate/unsafe workbook labels.") from None


def _validated_profile(profile: ProjectProfile) -> ProjectProfile:
    # Frozen models contain nested dictionaries/lists; revalidate at the boundary.
    if not isinstance(profile, ProjectProfile):
        raise ProjectProfileError("A validated project profile is required.")
    try:
        return ProjectProfile.model_validate(profile.model_dump(mode="python"))
    except ValidationError:
        raise ProjectProfileError("Project profile no longer satisfies its schema.") from None


def describe_profile(profile: ProjectProfile) -> dict:
    """Return guidance without accessing workbooks or printing binding filenames."""
    profile = _validated_profile(profile)
    return {
        "profile_id": profile.profile_id,
        "profile_sha256": profile.fingerprint(),
        "roles": [
            {"role_id": role.role_id, "min_files": role.min_files, "max_files": role.max_files,
             "worksheet_ids": [sheet.worksheet_id for sheet in profile.template.worksheets
                               if role.role_id in profile.worksheet_roles[sheet.worksheet_id].source_roles]}
            for role in profile.roles
        ],
        "max_sources": profile.template.max_sources,
        "workbooks_inspected": False,
    }


def initialise_bindings(profile: ProjectProfile) -> ProjectBindings:
    profile = _validated_profile(profile)
    return ProjectBindings(profile_id=profile.profile_id, profile_sha256=profile.fingerprint(),
                           sources={role.role_id: () for role in profile.roles})


@dataclass(frozen=True)
class CompiledProject:
    plan: MultiWorksheetPlan
    profile_id: str
    profile_sha256: str
    bindings_sha256: str
    source_count: int
    batch_plan_hash: str

    def verified_plan(self) -> MultiWorksheetPlan:
        try:
            plan = MultiWorksheetPlan.model_validate(self.plan.model_dump(mode="python"))
            if not all(sheet.include_sources for sheet in plan.worksheets):
                raise ValueError("Every compiled worksheet must have sources.")
            names = tuple(sorted({name for sheet in plan.worksheets for name in sheet.include_sources}))
            if len(names) != self.source_count or plan.fingerprint() != self.batch_plan_hash:
                raise ValueError("Compiled plan changed.")
            plan.select(names)
            return plan
        except (ValidationError, ValueError, PipelineError):
            raise ProjectProfileError("Compiled plan no longer matches its fingerprint or source set.") from None

    def summary(self) -> dict:
        plan = self.verified_plan()
        return {
            "status": "configuration_validated",
            "profile_id": self.profile_id,
            "profile_sha256": self.profile_sha256,
            "bindings_sha256": self.bindings_sha256,
            "batch_plan_hash": self.batch_plan_hash,
            "source_count": self.source_count,
            "worksheets": [
                {"worksheet_id": sheet.worksheet_id, "source_count": len(sheet.include_sources)}
                for sheet in plan.worksheets
            ],
            "workbooks_inspected": False,
            "publication_attempted": False,
        }


def compile_project_profile(profile: ProjectProfile, bindings: ProjectBindings) -> CompiledProject:
    """Produce a normal multi-worksheet plan, making all source sets explicit."""
    profile = _validated_profile(profile)
    if not isinstance(bindings, ProjectBindings):
        raise ProjectProfileError("Validated project bindings are required.")
    try:
        bindings = ProjectBindings.model_validate(bindings.model_dump(mode="python"))
    except ValidationError:
        raise ProjectProfileError("Project bindings no longer satisfy their schema.") from None
    profile_hash = profile.fingerprint()
    if bindings.profile_id != profile.profile_id or bindings.profile_sha256 != profile_hash:
        raise ProjectProfileError("Bindings do not match the exact profile ID and fingerprint.")
    if set(bindings.sources) != {role.role_id for role in profile.roles}:
        raise ProjectProfileError("Bindings must provide every declared role and no unknown roles.")
    for role in profile.roles:
        size = len(bindings.sources[role.role_id])
        if not role.min_files <= size <= role.max_files:
            # Role IDs are validated ASCII labels, not workbook filenames.
            raise ProjectProfileError(f"Workbook count outside limits for role {role.role_id}.")
    all_names = tuple(sorted(name for group in bindings.sources.values() for name in group))
    if not 1 <= len(all_names) <= profile.template.max_sources:
        raise ProjectProfileError("Bound workbook count exceeds limits or is empty.")

    payload = profile.template.model_dump(mode="json")
    for sheet in payload["worksheets"]:
        settings = profile.worksheet_roles[sheet["worksheet_id"]]
        names = sorted(name for role in settings.source_roles for name in bindings.sources[role])
        if not names:
            # An empty include_sources has legacy semantics meaning ALL sources.
            # Never compile empty selection to that representation.
            raise ProjectProfileError(f"No bound sources for worksheet {sheet['worksheet_id']}.")
        sheet["include_sources"] = names
        layouts = {}
        mappings = {}
        for role in settings.source_roles:
            if role in settings.role_layouts:
                layout = settings.role_layouts[role].model_dump(mode="json")
                layouts.update({name: layout for name in bindings.sources[role]})
            if role in settings.role_mappings:
                mapping = settings.role_mappings[role]
                mappings.update({name: mapping for name in bindings.sources[role]})
        sheet["source_layouts"] = layouts
        if sheet["harmonisation"] is not None:
            sheet["harmonisation"]["source_mappings"] = mappings
    # Reject expansion before Pydantic copies a large repeated mapping.
    _json_bytes(payload)
    try:
        plan = MultiWorksheetPlan.model_validate(payload)
        plan.select(all_names)
    except (ValidationError, PipelineError, ValueError):
        raise ProjectProfileError("Compiled plan failed exact source or schema validation.") from None
    return CompiledProject(plan, profile.profile_id, profile_hash,
                           bindings.fingerprint(), len(all_names), plan.fingerprint())


def _write_new_json(path: str | Path, payload: Any, *, pretty: bool = False) -> Path:
    """Publish a private local JSON file atomically, without replacing any file."""
    destination = Path(path).absolute()
    data = _json_bytes(payload, pretty=pretty)
    try:
        if destination.suffix.lower() != ".json" or ".." in destination.parts:
            raise ValueError("A new JSON destination is required.")
        validate_filename(destination.name)
        reject_symbolic_links(destination)
        identity = directory_identity(destination.parent)
        if destination.exists() or destination.is_symlink():
            raise ProjectProfileError("Output JSON already exists; choose a new path.")
        with tempfile.TemporaryDirectory(prefix=".exceltrust-profile-", dir=destination.parent) as tmp:
            source = Path(tmp) / "payload.json"
            with source.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            reject_symbolic_links(destination)
            if directory_identity(destination.parent) != identity:
                raise ProjectProfileError("Output directory changed during compilation.")
            AtomicPublisher().publish(source, destination, sha256(data).hexdigest())
        return destination
    except ProjectProfileError:
        raise
    except Exception:
        raise ProjectProfileError("Unable to create a new output JSON file safely.") from None


def write_binding_template(profile: ProjectProfile, output: str | Path) -> Path:
    draft = initialise_bindings(profile)
    return _write_new_json(output, draft.model_dump(mode="json"), pretty=True)


def write_compiled_plan(compiled: CompiledProject, output: str | Path) -> Path:
    # Revalidate the plan on export; refuse mutations between compilation and writing.
    if not isinstance(compiled, CompiledProject):
        raise ProjectProfileError("A compiled project is required.")
    plan = compiled.verified_plan()
    return _write_new_json(output, plan.model_dump(mode="json"))
