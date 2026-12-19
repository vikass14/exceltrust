"""Read-only, checksum-pinned verification of a completed local multi-batch.

The operator must retain the trusted manifest digest from successful
publication. This is an integrity inspection, not a repeat of data
transformation, a signature, or a repair/retry mechanism.
"""
from __future__ import annotations

from collections import Counter
from fnmatch import fnmatchcase
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import stat

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import PipelineError
from exceltrust.governance.retention import (
    directory_identity, reject_symbolic_links, verify_private_directory,
)
from exceltrust.governance.security import validate_filename
from exceltrust.orchestration.cloud_journal import DERIVED_TARGETS
from exceltrust.orchestration.cloud_publisher import _check_file, _path_signature
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan

MAX_MANIFEST_BYTES = 32 * 1024**2
MANIFEST_FILENAME = "BatchManifest.json"


def _require(condition, message="Invalid batch manifest evidence."):
    if not condition:
        raise PipelineError(message)


def _hex(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{%d}" % length, value) is not None


def _keys(value, required, optional=()):
    _require(type(value) is dict)
    _require(set(required).issubset(value) and set(value).issubset(set(required) | set(optional)))


def _integer(value, minimum, maximum):
    return type(value) is int and minimum <= value <= maximum


def read_pinned_manifest(path: Path, expected_sha256: str, *, max_bytes=MAX_MANIFEST_BYTES):
    """Read a bounded, stable, nonlinked JSON manifest and match trusted bytes."""
    _require(_hex(expected_sha256), "A trusted lowercase SHA-256 digest is required.")
    _require(type(max_bytes) is int and 0 < max_bytes <= MAX_MANIFEST_BYTES)
    path = Path(path).absolute()
    _require(path.name == MANIFEST_FILENAME and ".." not in path.parts)
    reject_symbolic_links(path)
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
             and 0 < before.st_size <= max_bytes, "Manifest missing, linked or oversized.")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        _require(_path_signature(os.fstat(stream.fileno())) == _path_signature(before))
        raw = stream.read(max_bytes + 1)
        _require(_path_signature(os.fstat(stream.fileno())) == _path_signature(before))
    reject_symbolic_links(path)
    _require(_path_signature(path.lstat()) == _path_signature(before)
             and len(raw) == before.st_size and len(raw) <= max_bytes, "Manifest changed during inspection.")
    _require(hmac.compare_digest(sha256(raw).hexdigest(), expected_sha256), "Manifest digest mismatch.")

    def pairs(items):
        value = {}
        for key, item in items:
            _require(key not in value, "Duplicate manifest key.")
            value[key] = item
        return value

    def invalid_constant(_):
        raise PipelineError("Nonfinite manifest number.")

    try:
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                            parse_constant=invalid_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise PipelineError("Invalid manifest JSON.") from None
    _require(type(result) is dict)
    return result, _path_signature(before)


def _validate_manifest(manifest, config, plan, output_name):
    """Derive exact expected file paths and source digests from pinned evidence."""
    _keys(manifest, ("version", "status", "run_id", "configuration_hash", "plan_hash",
                     "workspace_cleanup_verified", "worksheets", "artifacts"), ("approval",))
    _require(manifest["version"] == "1.0" and manifest["status"] == "complete"
             and manifest["workspace_cleanup_verified"] is True and _hex(manifest["run_id"], 32),
             "No valid completion record.")
    _require(manifest["configuration_hash"] == config.configuration_hash()
             and manifest["plan_hash"] == plan.fingerprint(), "Configuration or plan differs.")
    prefix = re.escape(config.destination.folder_prefix)
    _require(re.fullmatch(prefix + r"_[0-9]{8}_[0-9]{6}_[0-9]{6}_" + manifest["run_id"][:8],
                          output_name), "Run folder name differs from manifest.")
    if "approval" in manifest:
        ref = manifest["approval"]
        _keys(ref, ("approval_id", "approval_sha256", "assessment_run_id", "assessment_sha256"))
        _require(_hex(ref["approval_id"], 32) and _hex(ref["assessment_run_id"], 32)
                 and _hex(ref["approval_sha256"]) and _hex(ref["assessment_sha256"]))

    records = manifest["artifacts"]
    maximum = plan.max_sources + len(plan.worksheets) * len(DERIVED_TARGETS)
    _require(type(records) is list and 0 < len(records) <= maximum)
    values = []
    files = {}
    expected_roles = {}
    sheet_plans = {sheet.worksheet_id: sheet for sheet in plan.worksheets}
    for entry in records:
        _require(type(entry) is dict)
        role = entry.get("role")
        _require(isinstance(role, str))
        if role == "values":
            _keys(entry, ("role", "path", "sha256", "size_bytes", "source_file"))
            name = entry["source_file"]
            _require(isinstance(name, str) and Path(name).suffix.lower() == ".xlsx")
            validate_filename(name)
            _require(len(name) <= 255 and not any(c in name for c in ("/", chr(92))))
            output_file = validate_filename(Path(name).stem + config.destination.filename_suffix + ".xlsx")
            relative = f"values/{output_file}"
            values.append(name)
        else:
            _keys(entry, ("role", "path", "sha256", "size_bytes", "worksheet_id"))
            wid = entry["worksheet_id"]
            _require(isinstance(wid, str) and wid in sheet_plans and role in DERIVED_TARGETS)
            relative = f"worksheets/{wid}/{wid}__{DERIVED_TARGETS[role][1]}"
            expected_roles.setdefault(wid, []).append(role)
        # Only constructed paths are ever used for filesystem access.
        _require(entry["path"] == relative and relative.casefold() not in files
                 and _hex(entry["sha256"])
                 and _integer(entry["size_bytes"], 1, plan.max_total_output_bytes))
        files[relative.casefold()] = (relative, entry)
    _require(values == sorted(values), "Source evidence order differs.")
    selected = plan.select(tuple(values))
    _require(len(files) == len(records))
    _require(sum(entry["size_bytes"] for entry in records) < plan.max_total_output_bytes)

    worksheets = manifest["worksheets"]
    _require(type(worksheets) is list and len(worksheets) == len(plan.worksheets))
    original_digests = {}
    merged_cells = 0
    counts = []
    for record, sheet in zip(worksheets, plan.worksheets, strict=True):
        _keys(record, ("worksheet_id", "rows", "columns", "sources", "rule_gate", "rule_checks"))
        _require(record["worksheet_id"] == sheet.worksheet_id)
        _require(_integer(record["rows"], 1, 1_048_575)
                 and _integer(record["columns"], 4, 16_384))
        merged_cells += (record["rows"] + 1) * record["columns"]
        _require((record["rows"] + 1) * record["columns"] <= plan.max_cells_per_stage
                 and merged_cells <= plan.max_total_merged_cells)
        expected = set(DERIVED_TARGETS)
        if not sheet.long_id_columns:
            expected.remove("long")
        roles = expected_roles.get(sheet.worksheet_id, [])
        _require(len(roles) == len(expected) and set(roles) == expected, "Report role set differs.")
        contributions = record["sources"]
        names = selected[sheet.worksheet_id]
        _require(type(contributions) is list and len(contributions) == len(names))
        total_rows = 0
        for contribution, name in zip(contributions, names, strict=True):
            layout = sheet.source_layouts.get(name, sheet)
            keys = ("source_file", "sheet", "header_row", "rows", "source_sha256")
            if layout.table_layout is not None:
                keys += ("table_layout",)
            _keys(contribution, keys)
            _require(contribution["source_file"] == name and contribution["sheet"] == layout.sheet_name
                     and type(contribution["header_row"]) is int
                     and contribution["header_row"] == layout.header_row
                     and _integer(contribution["rows"], 0, 1_048_575)
                     and _hex(contribution["source_sha256"]))
            if layout.table_layout is not None:
                _require(contribution["table_layout"] == layout.table_layout.model_dump(mode="json"))
                _, start = layout.table_layout.rows(layout.header_row)
                _require(start + contribution["rows"] - 1 <= 1_048_576)
                if layout.table_layout.data_end_row is not None:
                    _require(contribution["rows"] == layout.table_layout.data_end_row - start + 1)
            total_rows += contribution["rows"]
            previous = original_digests.setdefault(name, contribution["source_sha256"])
            _require(previous == contribution["source_sha256"], "Inconsistent original checksum.")
        _require(total_rows == record["rows"], "Source row totals do not match.")
        checks = record["rule_checks"]
        rules = sheet.validation_rules.rules if sheet.validation_rules else []
        _require(type(checks) is list and len(checks) == len(rules))
        for check, rule in zip(checks, rules, strict=True):
            _keys(check, ("name", "status", "severity"))
            _require(check["name"] == rule.name and check["severity"] == rule.severity
                     and check["status"] in ("passed", "warning"))
            if check["status"] == "warning":
                _require(rule.severity == "warning" and sheet.allow_rule_warnings)
        gate = "not_configured" if not rules else (
            "review_required" if any(check["status"] == "warning" for check in checks) else "accepted")
        _require(record["rule_gate"] == gate)
        counts.append({"worksheet_id": sheet.worksheet_id, "rows": record["rows"],
                       "columns": record["columns"], "source_count": len(names),
                       "rule_gate": gate, "report_count": len(expected)})
    _require(set(original_digests) == set(values))
    return {relative: entry for relative, entry in files.values()}, original_digests, counts


def _snapshot_tree(root, files):
    """Inspect known directories only; reject unexpected members without following them."""
    expected = {root: {MANIFEST_FILENAME, "values", "worksheets"},
                root / "values": set(), root / "worksheets": set()}
    for relative in files:
        path = root / relative
        expected.setdefault(path.parent, set()).add(path.name)
        if path.parent.parent == root / "worksheets":
            expected[root / "worksheets"].add(path.parent.name)
    directories = {}
    for folder, children in expected.items():
        reject_symbolic_links(folder)
        verify_private_directory(folder)
        before = _path_signature(folder.lstat())
        directory_identity(folder)
        seen = set()
        with os.scandir(folder) as iterator:
            for member in iterator:
                _require(member.name in children and member.name not in seen,
                         "Unexpected run directory member.")
                seen.add(member.name)
                member_path = folder / member.name
                if member_path in expected:
                    _require(member.is_dir(follow_symlinks=False), "Expected real run directory.")
                else:
                    _require(member.is_file(follow_symlinks=False), "Expected regular run file.")
        _require(seen == children and before == _path_signature(folder.lstat()),
                 "Run directory members changed or are missing.")
        directories[folder] = before
    return directories


class LocalBatchVerifier:
    """Verify exact published artifact set without modifying the run or sources."""

    def __init__(self, config: PipelineConfig):
        self.config = PipelineConfig.model_validate(config.model_dump(mode="python"))

    def run(self, plan: MultiWorksheetPlan, output_directory, *, manifest_sha256,
            verify_current_sources: bool = False):
        from exceltrust.orchestration.local_multi_batch import LocalMultiBatchExecutor, _source_evidence

        report = {
            "execution_mode": "local_multi_batch_verification", "passed": False,
            "verification_status": "failed", "run_id": None, "manifest_verified": False,
            "manifest_sha256": None, "configuration_hash": None, "plan_hash": None,
            "published_artifacts_verified": False, "current_sources_verified": None,
            "verified_values_files": 0, "verified_derived_files": 0, "verified_artifact_bytes": 0,
            "worksheet_count": 0, "worksheets": [], "approval_reference": None,
            "failure_stage": "configuration", "error_type": None,
        }
        try:
            _require(type(verify_current_sources) is bool)
            _require(isinstance(plan, MultiWorksheetPlan))
            plan = MultiWorksheetPlan.model_validate(plan.model_dump(mode="python"))
            config_hash, plan_hash = self.config.configuration_hash(), plan.fingerprint()
            executor = LocalMultiBatchExecutor(self.config)
            source, target, _ = executor._roots()
            root = Path(output_directory).absolute()
            report["failure_stage"] = "run_directory"
            _require(".." not in root.parts and root.parent == target and root != source,
                     "Run directory is not an immediate child of configured destination.")
            reject_symbolic_links(root)
            verify_private_directory(root)
            parent_id, root_id = directory_identity(target), directory_identity(root)
            report["failure_stage"] = "manifest"
            limit = min(plan.max_total_output_bytes, MAX_MANIFEST_BYTES)
            manifest_path = root / MANIFEST_FILENAME
            manifest, manifest_signature = read_pinned_manifest(manifest_path, manifest_sha256, max_bytes=limit)
            files, originals, counts = _validate_manifest(manifest, self.config, plan, root.name)
            _require(sum(entry["size_bytes"] for entry in files.values()) + manifest_signature[4]
                     <= plan.max_total_output_bytes, "Published byte budget exceeded.")
            report.update(run_id=manifest["run_id"], manifest_verified=True,
                          manifest_sha256=manifest_sha256, configuration_hash=config_hash, plan_hash=plan_hash,
                          worksheet_count=len(counts), worksheets=counts,
                          approval_reference=manifest.get("approval"))
            report["failure_stage"] = "artifact_tree"
            directory_signatures = _snapshot_tree(root, files)
            report["failure_stage"] = "artifact_integrity"
            verified_signatures = {}
            role_counts = Counter()
            for relative, entry in files.items():
                path = root / relative
                before = _path_signature(path.lstat())
                _check_file(path, entry["sha256"], entry["size_bytes"])
                _require(before == _path_signature(path.lstat()), "Artifact changed.")
                verified_signatures[path] = before
                role_counts[entry["role"]] += 1

            def recheck_outputs():
                _require(directory_identity(target) == parent_id and directory_identity(root) == root_id)
                _require(_snapshot_tree(root, files) == directory_signatures)
                for path, signature in verified_signatures.items():
                    _require(_path_signature(path.lstat()) == signature)
                _, current_manifest = read_pinned_manifest(manifest_path, manifest_sha256, max_bytes=limit)
                _require(current_manifest == manifest_signature)
                _require(config_hash == self.config.configuration_hash() and plan_hash == plan.fingerprint())

            recheck_outputs()
            report.update(published_artifacts_verified=True, verified_values_files=role_counts["values"],
                          verified_derived_files=sum(role_counts.values()) - role_counts["values"],
                          verified_artifact_bytes=sum(entry["size_bytes"] for entry in files.values()))

            if verify_current_sources:
                report["failure_stage"] = "current_sources"
                report["current_sources_verified"] = False
                reject_symbolic_links(source)
                source_id = directory_identity(source)

                def eligible():
                    _require(directory_identity(source) == source_id)
                    names = []
                    with os.scandir(source) as iterator:
                        for member in iterator:
                            if (Path(member.name).suffix.lower() == ".xlsx"
                                    and not any(fnmatchcase(member.name.casefold(), pattern.casefold())
                                                for pattern in self.config.source.exclude_patterns)):
                                _require(member.name in originals, "Unexpected current source.")
                                names.append(member.name)
                    _require(set(names) == set(originals))
                    return tuple(sorted(names))

                names = eligible()
                signatures = {}
                for name in names:
                    path = source / name
                    before = _path_signature(path.lstat())
                    digest, _, _ = _source_evidence(path, executor.capacity)
                    _require(digest == originals[name] and before == _path_signature(path.lstat()),
                             "Current original differs from publication evidence.")
                    signatures[path] = before
                _require(eligible() == names)
                for path, signature in signatures.items():
                    _require(_path_signature(path.lstat()) == signature)
                report["current_sources_verified"] = True
                report["failure_stage"] = "final_integrity"
                recheck_outputs()
            report.update(passed=True, verification_status="verified", failure_stage=None)
        except Exception as exc:
            report["error_type"] = type(exc).__name__
            if report["failure_stage"] == "final_integrity":
                report["published_artifacts_verified"] = False
            report["verification_status"] = "review_required"
        return report
