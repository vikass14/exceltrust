"""Private, immutable-by-digest expectations for a multi-worksheet cloud run.

The manifest is validated before allocating the journal. It describes every
planned folder and file, not just the operations attempted before a crash.
There is no remote action in this module.
"""
from __future__ import annotations

import re

from exceltrust.connectors.remote_folders import validate_folder_name
from exceltrust.exceptions import CheckpointError
from exceltrust.orchestration.worksheet_layout import TableLayout


def _require(condition):
    if not condition:
        raise CheckpointError("Invalid multi-worksheet publication manifest or evidence.")


def _keys(value, keys):
    _require(type(value) is dict and set(value) == set(keys.split()))


def _sequence(value, maximum):
    _require(type(value) is list and 0 < len(value) <= maximum)


def _sheet_id(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", value) is not None)
    validate_folder_name(value)


def expected_targets(manifest: dict) -> dict:
    """Validate the full manifest and return exact planned relative targets.

    Import the journal types lazily to keep the journal/manifest dependency
    acyclic during module initialization.
    """
    from exceltrust.orchestration.cloud_journal import (
        DERIVED_TARGETS, JournalSource, CloudMutationIntent,
        _checksum, _size, _valid_id, _text, _validate_intent,
    )

    keys = "version batch_plan_hash drive_id anchor_id root_name values worksheets"
    _require(type(manifest) is dict)
    _keys(manifest, keys + " approval" if "approval" in manifest else keys)
    if "approval" in manifest:
        approval = manifest["approval"]
        _keys(approval, "approval_id approval_sha256 assessment_run_id assessment_sha256")
        _require(all(isinstance(approval[key], str) and re.fullmatch(r"[0-9a-f]{32}", approval[key])
                     for key in ("approval_id", "assessment_run_id")))
        _require(all(_checksum(approval[key]) for key in ("approval_sha256", "assessment_sha256")))
    _require(type(manifest["version"]) is int and manifest["version"] == 1)
    _require(_checksum(manifest["batch_plan_hash"]))
    drive, anchor, root = manifest["drive_id"], manifest["anchor_id"], manifest["root_name"]
    _require(_valid_id(drive) and _valid_id(anchor))
    validate_folder_name(root)
    targets = {
        (): {"kind": "folder", "name": root, "folder_role": "root"},
        ("values",): {"kind": "folder", "name": "values", "folder_role": "child"},
        ("worksheets",): {"kind": "folder", "name": "worksheets", "folder_role": "child"},
    }
    values = manifest["values"]
    _sequence(values, 1000)
    by_name = {}
    identities = set()
    output_names = set()
    providers = set()
    for value in values:
        _keys(value, "source filename sha256 size_bytes")
        source = JournalSource(**value["source"])
        filename = value["filename"]
        # Reuse the normal journal's exact source and destination validation.
        example = CloudMutationIntent(
            "manifest-validation", "file", drive, "manifest-values-folder", filename,
            source=source, expected_checksum=value["sha256"], expected_size=value["size_bytes"],
            folder_parent_id="manifest-root", folder_name="values",
        )
        _validate_intent(example)
        identity = (source.drive_id, source.item_id)
        _require(identity not in identities and source.name.casefold() not in by_name
                 and filename.casefold() not in output_names)
        identities.add(identity)
        providers.add(source.provider)
        output_names.add(filename.casefold())
        by_name[source.name.casefold()] = source
        targets[("values", filename)] = {
            "kind": "file", "name": filename, "source": source,
            "expected_checksum": value["sha256"], "expected_size": value["size_bytes"],
        }
    _require(len(providers) == 1)

    worksheets = manifest["worksheets"]
    _sequence(worksheets, 32)
    ids = set()
    covered = set()
    ordered_names = tuple(value["source"]["name"] for value in values)
    required = set(DERIVED_TARGETS) - {"long"}
    for worksheet in worksheets:
        _keys(worksheet, "worksheet_id sources rows columns rule_gate rule_checks artifacts")
        wid = worksheet["worksheet_id"]
        _sheet_id(wid)
        _require(wid not in ids)
        ids.add(wid)
        _require(type(worksheet["rows"]) is int and worksheet["rows"] >= 0
                 and type(worksheet["columns"]) is int and worksheet["columns"] > 0)
        _sequence(worksheet["sources"], len(values))
        selected = []
        for layout in worksheet["sources"]:
            _require(type(layout) is dict)
            keys = "source_file source_sheet header_row rows"
            _keys(layout, keys + " table_layout" if "table_layout" in layout else keys)
            name = layout["source_file"]
            _require(isinstance(name, str) and name.casefold() in by_name)
            source = by_name[name.casefold()]
            _require(source.name == name and name not in selected)
            _require(isinstance(layout["source_sheet"], str) and bool(layout["source_sheet"].strip())
                     and len(layout["source_sheet"]) <= 31 and layout["source_sheet"].isprintable()
                     and not any(c in layout["source_sheet"] for c in "[]:*?/" + chr(92)))
            _require(type(layout["header_row"]) is int and 1 <= layout["header_row"] <= 1_048_576
                     and type(layout["rows"]) is int and layout["rows"] >= 0)
            if "table_layout" in layout:
                try:
                    table = TableLayout.model_validate(layout["table_layout"])
                    _, first = table.rows(layout["header_row"])
                    _require(table.model_dump(mode="json") == layout["table_layout"])
                    _require(first + layout["rows"] - 1 <= 1_048_576)
                    if table.data_end_row is not None:
                        _require(layout["rows"] == table.data_end_row - first + 1)
                except (TypeError, ValueError):
                    _require(False)
            selected.append(name)
        _require(tuple(selected) == tuple(n for n in ordered_names if n in selected))
        _require(sum(item["rows"] for item in worksheet["sources"]) == worksheet["rows"])
        covered.update(selected)
        checks = worksheet["rule_checks"]
        _require(type(checks) is list)
        gate = worksheet["rule_gate"]
        _require(gate in {"not_configured", "accepted", "review_required"})
        _require((gate == "not_configured") == (not checks))
        names = set()
        warning = False
        for check in checks:
            _require(type(check) is list and len(check) == 3)
            name, status, severity = check
            _require(_text(name) and name not in names and status in {"passed", "warning"}
                     and severity in {"debug", "info", "warning", "error", "critical"})
            names.add(name)
            warning = warning or status == "warning"
        _require(warning == (gate == "review_required"))
        targets[("worksheets", wid)] = {"kind": "folder", "name": wid, "folder_role": "child"}
        _sequence(worksheet["artifacts"], len(DERIVED_TARGETS))
        roles = set()
        contributors = tuple(by_name[name.casefold()] for name in selected)
        for artifact in worksheet["artifacts"]:
            _keys(artifact, "role sha256 size_bytes")
            role = artifact["role"]
            _require(role in DERIVED_TARGETS and role not in roles
                     and _checksum(artifact["sha256"]) and _size(artifact["size_bytes"]))
            roles.add(role)
            filename = f"{wid}__{DERIVED_TARGETS[role][1]}"
            targets[("worksheets", wid, filename)] = {
                "kind": "derived_file", "name": filename,
                "expected_checksum": artifact["sha256"], "expected_size": artifact["size_bytes"],
                "sources": contributors, "batch_plan_hash": manifest["batch_plan_hash"],
                "artifact_role": role, "worksheet_id": wid,
            }
        _require(required.issubset(roles))
    _require(covered == set(ordered_names))
    return targets


def validate_records(manifest: dict, records, *, complete=False) -> dict:
    """Match actual journal intents to the predeclared tree and output bytes."""
    from exceltrust.orchestration.cloud_journal import CloudMutationIntent

    targets = expected_targets(manifest)
    receipts = {(record.receipt.drive_id, record.receipt.item_id): record
                for record in records if record.receipt is not None}
    observed = {}
    original_identities = {(v["source"]["drive_id"], v["source"]["item_id"])
                           for v in manifest["values"]}

    def path_for(record, depth=0):
        _require(depth <= 4)
        intent = record.intent
        _require(intent.drive_id == manifest["drive_id"])
        if intent.folder_role == "root":
            _require(intent.parent_id == manifest["anchor_id"])
            return ()
        parent = receipts.get((intent.drive_id, intent.parent_id))
        _require(parent is not None and parent.intent.kind == "folder")
        _require(parent.receipt.parent_id == intent.folder_parent_id
                 and parent.receipt.name == intent.folder_name)
        return (*path_for(parent, depth + 1), intent.name)

    for record in records:
        intent = record.intent
        if record.receipt is not None:
            _require((record.receipt.drive_id, record.receipt.item_id) not in original_identities)
        path = path_for(record)
        _require(path in targets and path not in observed)
        expectation = targets[path]
        planned = CloudMutationIntent(
            operation_id=intent.operation_id, drive_id=manifest["drive_id"],
            parent_id=intent.parent_id, folder_parent_id=intent.folder_parent_id,
            folder_name=intent.folder_name, **expectation,
        )
        _require(intent == planned)
        observed[path] = record
    if any(record.intent.kind == "derived_file" for record in records):
        _require(all(path in observed and observed[path].status == "verified"
                     for path, target in targets.items() if target["kind"] == "file"))
    if complete:
        _require(set(observed) == set(targets)
                 and all(record.status == "verified" for record in observed.values()))
    return observed


def summary(manifest: dict, records) -> dict:
    targets = expected_targets(manifest)
    observed = validate_records(manifest, records)
    return {
        "batch_plan_hash": manifest["batch_plan_hash"],
        **({"approval": dict(manifest["approval"])} if "approval" in manifest else {}),
        "expected_operations": len(targets),
        "missing_operations": len(targets) - len(observed),
        "worksheets": [
            {
                "worksheet_id": sheet["worksheet_id"],
                "source_count": len(sheet["sources"]),
                "rows": sheet["rows"],
                "columns": sheet["columns"],
                "rule_gate": sheet["rule_gate"],
                "expected_artifact_roles": [a["role"] for a in sheet["artifacts"]],
                "verified_artifact_roles": [record.intent.artifact_role
                                            for record in records
                                            if record.intent.worksheet_id == sheet["worksheet_id"]
                                            and record.status == "verified"],
            }
            for sheet in manifest["worksheets"]
        ],
    }
