"""Read-only, redacted compatibility assessment and optional staging rehearsal.

No destination publication, cloud mutation, or durable publication journal.
Workbook snapshots and any rehearsal artifacts live only in a private workspace.
"""
from __future__ import annotations

from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path
from uuid import uuid4

from openpyxl import load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.exceptions import PipelineError, TransformationError
from exceltrust.governance.publication import AtomicPublisher
from exceltrust.governance.retention import TemporaryWorkspace
from exceltrust.models import SourceType
from exceltrust.orchestration.assessment_evidence import (
    cloud_destination_fingerprint, cloud_source_fingerprint, local_destination_fingerprint,
    local_source_fingerprint, make_evidence,
)
from exceltrust.orchestration.batch_merge import (
    BatchMergeProcessor, MergeInput, EXCEL_MAX_COLUMNS, EXCEL_MAX_ROWS,
)
from exceltrust.orchestration.cloud_batch_execution import AcceptedSource
from exceltrust.orchestration.cloud_execution import CloudPreviewExecutor
from exceltrust.orchestration.cloud_publisher import _check_file
from exceltrust.orchestration.local_multi_batch import LocalMultiBatchExecutor, _directory, _source_evidence
from exceltrust.orchestration.multi_worksheet import MultiWorksheetStager, verify_inputs
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan
from exceltrust.orchestration.storage_capacity import StorageCapacityManager
from exceltrust.orchestration.workbook_processor import WorkbookProcessor


def _declared_names(plan):
    return {name for sheet in plan.worksheets
            for name in (*sheet.include_sources, *sheet.source_layouts,
                         *(sheet.harmonisation.source_mappings if sheet.harmonisation else ()))}


def _issue(code, *, level="error", count=None, labels=None):
    item = {"code": code, "severity": level}
    if count is not None:
        item["count"] = count
    if labels is not None:
        item["configured_labels"] = sorted(labels)
    return item


def _labelled_issue(code, labels, expose, *, level="error"):
    # Only pass names that originate from the supplied plan, never observed headers.
    return _issue(code, level=level, count=len(labels), labels=labels if expose else None)


def _source_set(plan, names, expose):
    declared = _declared_names(plan)
    missing = declared.difference(names)
    explicit = all(sheet.include_sources for sheet in plan.worksheets)
    unexpected = set(names).difference(declared) if explicit else set()
    duplicates = len(names) - len({name.casefold() for name in names})
    result = {"discovered": len(names), "explicit_sources": explicit,
              "missing_declared_count": len(missing),
              "unexpected_count": len(unexpected) if explicit else None,
              "duplicate_label_count": duplicates, "matched": False, "issues": []}
    if missing:
        result["issues"].append(_labelled_issue("missing_declared_workbooks", missing, expose))
    if unexpected:
        result["issues"].append(_issue("unexpected_workbooks", count=len(unexpected)))
    if duplicates:
        result["issues"].append(_issue("duplicate_workbook_labels", count=duplicates))
    try:
        selected = plan.select(names)
    except (PipelineError, ValueError):
        if not result["issues"]:
            result["issues"].append(_issue("source_selection_invalid"))
        return result, None
    result["matched"] = True
    return result, selected


# Fixed extraction errors from the shared reader. Unknown errors are deliberately
# not rendered: raw exception messages can contain workbook contents or paths.
_LAYOUT_ERRORS = {
    "Required worksheet is missing.": "worksheet_missing",
    "Selected sheet is not a data worksheet.": "worksheet_not_tabular",
    "Required header row is missing.": "header_missing",
    "Complete header block is missing.": "header_missing",
    "Worksheet headers must be unique, nonblank text.": "invalid_headers",
    "Flattened worksheet headers are ambiguous or reserved.": "invalid_headers",
    "Empty or oversized flattened header.": "invalid_headers",
    "Header components must be nonblank text.": "invalid_headers",
    "Data exists outside the declared header columns.": "data_outside_header",
    "Data exists outside inferred header columns.": "data_outside_header",
    "Merged cells intersect the selected non-header region.": "invalid_merged_layout",
    "Merged range crosses the selected header boundary.": "invalid_merged_layout",
    "Merged headers are disabled by the table layout.": "invalid_merged_layout",
    "Overlapping merged header ranges.": "invalid_merged_layout",
    "Merge cell budget exceeded.": "cell_budget_exceeded",
    "Header width or cell budget exceeded.": "cell_budget_exceeded",
    "Nonblank cells between header and data start.": "invalid_table_bounds",
    "Configured data end exceeds stored worksheet rows.": "invalid_table_bounds",
}


def _check_columns(sheet, name, headers, reference, expose):
    """Mirror the actual merge schema contracts without emitting observed names."""
    issues = []
    observed = set(headers)
    harmon = sheet.harmonisation
    if harmon is None:
        if reference is not None:
            missing = reference - observed
            extra = observed - reference
            if missing or extra:
                issues.append({"code": "strict_schema_mismatch", "severity": "error",
                               "missing_count": len(missing), "extra_count": len(extra)})
        return observed, issues

    mapping = harmon.source_mappings.get(name, {})
    absent_mappings = set(mapping) - observed
    if absent_mappings:
        issues.append(_labelled_issue("mapping_source_missing", absent_mappings, expose))
    renamed = tuple(mapping.get(header, header) for header in headers)
    actual = set(renamed)
    if len(actual) != len(renamed):
        issues.append(_issue("mapping_target_collision", count=len(renamed) - len(actual)))
    canonical = set(harmon.canonical_columns)
    required_missing = set(harmon.required_columns) - actual
    if required_missing:
        issues.append(_labelled_issue("required_columns_missing", required_missing, expose))
    optional_missing = canonical - actual - required_missing
    if optional_missing:
        issues.append(_labelled_issue("optional_columns_missing", optional_missing, expose, level="warning"))
    extras = actual - canonical
    if extras:
        issues.append(_issue("unmapped_columns_retained" if harmon.keep_unmapped else "unmapped_columns",
                             count=len(extras), level="warning" if harmon.keep_unmapped else "error"))
    return canonical | (extras if harmon.keep_unmapped else set()), issues


def _business_refs(sheet):
    refs = set((*sheet.duplicate_key_columns, *sheet.long_id_columns, *sheet.long_value_columns))
    if sheet.validation_rules:
        for rule in sheet.validation_rules.rules:
            refs.update(name for name in (rule.column, rule.left, rule.right, *(rule.columns or []))
                        if name is not None)
    return refs


def assess_layouts(workspace, inputs, selected, plan, refs, *, expose=False):
    """Assess each selected layout with the exact merge reader and bounded data."""
    by_name = {item.source_file: item for item in inputs}
    declared = _declared_names(plan)
    results = []
    used_cells = 0
    for sheet in plan.worksheets:
        names = selected[sheet.worksheet_id]
        result = {"worksheet_id": sheet.worksheet_id, "expected_sources": len(names),
                  "status": "not_assessed", "sources": [], "issues": [],
                  "estimated_merged_rows": None, "estimated_merged_columns": None}
        results.append(result)
        budget = min(plan.max_cells_per_stage, plan.max_total_merged_cells - used_cells)
        if budget <= 0:
            result["issues"].append(_issue("combined_merged_cell_budget_exceeded"))
            result["status"] = "incompatible"
            continue
        remaining = budget
        reader = BatchMergeProcessor(max_cells=budget)
        reference = None
        union = set()
        total_rows = 0
        readable = 0
        for name in names:
            entry = {"source_ref": refs[name], "status": "not_assessed",
                     "rows": None, "columns": None, "issues": []}
            if expose and name in declared:
                entry["configured_workbook"] = name
            result["sources"].append(entry)
            item = by_name.get(name)
            if item is None:
                entry["issues"].append(_issue("workbook_not_validated"))
                entry["status"] = "incompatible"
                continue
            layout = sheet.source_layouts.get(name, sheet)
            if expose:
                entry["configured_worksheet"] = layout.sheet_name
            try:
                path = reader._verify_input(workspace, item)
                book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
                try:
                    absent_notes = set(sheet.notes_sheets).difference(book.sheetnames)
                    if absent_notes:
                        entry["issues"].append(_labelled_issue(
                            "required_notes_missing" if sheet.require_notes else "optional_notes_missing",
                            absent_notes, expose, level="error" if sheet.require_notes else "warning"))
                    if layout.sheet_name not in book.sheetnames:
                        entry["issues"].append(_issue("worksheet_missing"))
                        entry["status"] = "incompatible"
                        continue
                finally:
                    book.close()
                frame = reader._read(path, layout.sheet_name, layout.header_row, remaining,
                                     layout.table_layout)
                rows, width = frame.shape
                schema, issues = _check_columns(sheet, name, tuple(frame.columns), reference, expose)
                del frame
                reader._verify_input(workspace, item)
                if reference is None:
                    reference = schema
                union.update(schema)
                entry["issues"].extend(issues)
                entry["rows"], entry["columns"] = rows, width
                total_rows += rows
                remaining -= rows * (width + 3)
                readable += 1
            except TransformationError as exc:
                entry["issues"].append(_issue(_LAYOUT_ERRORS.get(str(exc), "worksheet_extraction_failed")))
            except Exception:
                entry["issues"].append(_issue("worksheet_inspection_failed"))
            entry["status"] = ("incompatible" if any(i["severity"] == "error" for i in entry["issues"])
                               else "compatible")
        if readable == len(names) and names:
            width = len(union) + 3
            cells = (total_rows + 1) * width
            result["estimated_merged_rows"], result["estimated_merged_columns"] = total_rows, width
            for condition, code in (
                (not total_rows, "no_records"),
                (total_rows + 1 > EXCEL_MAX_ROWS or width > EXCEL_MAX_COLUMNS, "excel_output_limit_exceeded"),
                (cells > budget, "merged_cell_budget_exceeded"),
            ):
                if condition:
                    result["issues"].append(_issue(code))
            # Union is the final schema only if the per-source contracts hold.
            missing_refs = _business_refs(sheet) - union
            if missing_refs:
                result["issues"].append(_labelled_issue("report_or_rule_columns_missing", missing_refs, expose))
            used_cells += cells
        else:
            result["issues"].append(_issue("incomplete_worksheet_assessment"))
        failed = any(i["severity"] == "error" for i in result["issues"]) or any(
            entry["status"] != "compatible" for entry in result["sources"]
        )
        result["status"] = "incompatible" if failed else "compatible"
    return results


class WorkbookCompatibilityAssessor:
    """Inspect all selected sources, optionally rehearse the exact batch stager."""

    def __init__(self, config: PipelineConfig, connector_factory=None):
        self.config = PipelineConfig.model_validate(config.model_dump(mode="python"))
        self.capacity = StorageCapacityManager(security=self.config.security)
        self.processor = WorkbookProcessor(self.config)
        self.connector_factory = connector_factory

    def _check(self):
        c = self.config
        if (c.source.type != c.destination.type or c.source.recursive
                or set(c.source.extensions) != {".xlsx"} or c.processing.max_workers != 1
                or c.orchestration.skip_duplicate_content
                or not c.security.cleanup_temporary_files or c.security.retain_failed_files
                or not c.security.redact_sensitive_logs or c.governance.include_cell_values_in_logs
                or not c.security.disable_macros or not c.security.disable_external_links
                or not all(getattr(c.validation, name) for name in (
                    "checksum", "verify_source_unchanged", "verify_sheet_count", "verify_sheet_names",
                    "verify_cell_values", "verify_formula_removal", "detect_data_loss",
                    "fail_on_excel_errors", "fail_on_validation_error",
                ))):
            raise PipelineError("Unsupported or unsafe workbook assessment configuration.")
        self.processor._check_configuration()
        if c.source.type not in {SourceType.LOCAL, SourceType.SHAREPOINT, SourceType.ONEDRIVE}:
            raise PipelineError("Unsupported assessment source.")

    @contextmanager
    def _source_session(self):
        """Yield discovery, snapshot processing, verification and workspace root."""
        c = self.config
        if c.source.type == SourceType.LOCAL:
            source, target, work = LocalMultiBatchExecutor(c)._roots()
            identity = _directory(source)
            originals = {}

            def discover():
                if _directory(source) != identity:
                    raise PipelineError("Source directory identity changed.")
                return tuple(sorted((p for p in source.iterdir()
                                     if p.suffix.lower() == ".xlsx" and not any(
                                         fnmatchcase(p.name.casefold(), pattern.casefold())
                                         for pattern in c.source.exclude_patterns)), key=lambda p: p.name))

            def prepare(items, plan):
                size = 0
                for path in items:
                    evidence = _source_evidence(path, self.capacity)
                    size += evidence[1]
                    if size > plan.max_total_source_bytes:
                        raise PipelineError("Combined source budget exceeded.")
                    originals[path] = evidence

            def process(path, workspace, index):
                digest, size, identity = originals[path]
                stage = "source_verification"
                try:
                    if _check_file(path, digest, size) != identity:
                        raise PipelineError("Original source changed.")
                    stage = "snapshot"
                    self.capacity.assess_before_download(workspace.path, size).require()
                    snapshot = workspace.file_path("downloads", f"source_{index:04d}.xlsx")
                    candidate = workspace.file_path("processed", snapshot.name)
                    AtomicPublisher().publish(path, snapshot, digest)
                    _check_file(snapshot, digest, size)
                    stage = "processing"
                    self.capacity.assess_before_processing(workspace.path, snapshot).require()
                    outcome = self.processor.process(snapshot, candidate, expected_source_checksum=digest)
                    details = {"status": "validated" if outcome.can_publish else "rejected",
                               "validation_checks": [
                                   {"check_name": check.check_name, "status": check.status.value,
                                    "severity": check.severity.value}
                                   for check in outcome.validation_results
                               ]}
                    if not outcome.can_publish:
                        return None, details
                    self.processor.verify_candidate(outcome)
                    if _check_file(path, digest, size) != identity:
                        raise PipelineError("Original source changed.")
                    return MergeInput(path.name, outcome), details
                except Exception as exc:
                    return None, {"status": "failed", "failure_stage": stage,
                                  "error_type": type(exc).__name__, "validation_checks": []}

            def verify(items, workspace):
                if tuple(originals) != discover():
                    raise PipelineError("Eligible source set changed.")
                for path, (digest, size, ident) in originals.items():
                    if _check_file(path, digest, size) != ident:
                        raise PipelineError("Original source identity changed.")

            def destination_hash():
                return local_destination_fingerprint(target, _directory(target))

            yield (work, discover, prepare, process, verify,
                   lambda: local_source_fingerprint(originals), destination_hash)
            return

        kwargs = {} if self.connector_factory is None else {"connector_factory": self.connector_factory}
        preview = CloudPreviewExecutor(c, processor=self.processor, **kwargs)
        preview._check_configuration()
        work = preview._workspace_root()
        accepted = {}
        initial = {}

        def version(source):
            return (*preview.runtime.source_identity(source), source.name, source.etag, source.size_bytes)

        with preview.runtime.session():
            def discover():
                return tuple(preview.runtime.discover())

            def prepare(items, plan):
                if sum(source.size_bytes for source in items) > plan.max_total_source_bytes:
                    raise PipelineError("Combined source budget exceeded.")
                initial.update({preview.runtime.source_identity(source): version(source) for source in items})

            def process(source, workspace, index):
                ident = preview.runtime.source_identity(source)
                if version(source) != initial[ident]:
                    raise PipelineError("Remote source metadata changed before download.")

                def retain_candidate(metadata, outcome, result):
                    if version(metadata) != initial[ident]:
                        raise PipelineError("Remote source metadata changed during download.")
                    accepted[ident] = AcceptedSource.capture(metadata, outcome)

                # Callback retains proof only; no publisher, upload or folder operation.
                result = preview._process_source(source, workspace, publish_validated=retain_candidate)
                details = {key: result[key] for key in
                           ("status", "failure_stage", "error_type", "validation_checks")}
                item = accepted.get(ident)
                if result["status"] != "validated" or item is None:
                    accepted.pop(ident, None)
                    if details["status"] == "validated":
                        details["status"] = "failed"
                    return None, details
                return MergeInput(item.evidence.name, item.outcome), details

            def verify(items, workspace):
                for source in items:
                    ident = preview.runtime.source_identity(source)
                    if version(source) != initial[ident]:
                        raise PipelineError("Remote source metadata changed.")
                    preview.runtime.verify_source(source)
                    if ident in accepted:
                        accepted[ident].verify(preview.runtime.connector, workspace)
                    if version(source) != initial[ident]:
                        raise PipelineError("Remote source metadata changed during verification.")
                current = {preview.runtime.source_identity(source): version(source) for source in discover()}
                if current != initial:
                    raise PipelineError("Eligible remote source set or version changed.")

            def destination_hash():
                return cloud_destination_fingerprint(preview.runtime.connector)

            yield (work, discover, prepare, process, verify,
                   lambda: cloud_source_fingerprint(accepted.values()), destination_hash)

    def run(self, plan: MultiWorksheetPlan, *, rehearse: bool = False,
            include_plan_labels: bool = False, capture_approval_evidence: bool = False) -> dict:
        if (type(rehearse) is not bool or type(include_plan_labels) is not bool
                or type(capture_approval_evidence) is not bool):
            raise PipelineError("Assessment flags must be explicit booleans.")
        if capture_approval_evidence and not rehearse:
            raise PipelineError("Approval evidence requires a full staging rehearsal.")
        if not isinstance(plan, MultiWorksheetPlan):
            raise PipelineError("A multi-worksheet plan is required.")
        plan = MultiWorksheetPlan.model_validate(plan.model_dump(mode="python"))
        self._check()
        run_id = uuid4().hex
        config_hash, plan_hash = self.config.configuration_hash(), plan.fingerprint()
        report = {
            "execution_mode": "workbook_compatibility_assessment", "run_id": run_id,
            "source_type": self.config.source.type.value, "configuration_hash": config_hash,
            "batch_plan_hash": plan_hash, "passed": False, "assessment_status": "failed",
            "mode": "staging_rehearsal" if rehearse else "structural",
            "source_selection": None, "workbooks": [], "worksheets": [],
            "validated_files": 0, "workspace_created": False, "workspace_cleanup_verified": False,
            "original_sources_verified": False, "staging_verified": False,
            "publication_attempted": False, "published_files": 0, "journal_created": False,
            "failure_stage": "discovery", "error_type": None,
        }
        compatible = False
        evidence = None
        try:
            with self._source_session() as (root, discover, prepare, process, verify, source_hash, destination_hash):
                discovered = discover()
                names = tuple(source.name for source in discovered)
                selection, selected = _source_set(plan, names, include_plan_labels)
                report["source_selection"] = selection
                if selected is None:
                    report["assessment_status"] = "incompatible"
                else:
                    report["failure_stage"] = "source_budget"
                    prepare(discovered, plan)
                    if capture_approval_evidence:
                        report["failure_stage"] = "destination_binding"
                        initial_destination_hash = destination_hash()
                    report["failure_stage"] = "workspace_initialisation"
                    main_failure = None
                    with TemporaryWorkspace(root, run_id, cleanup=True, retain_on_failure=False) as workspace:
                        report["workspace_created"] = True
                        try:
                            inputs = []
                            refs = {name: f"source_{index:04d}" for index, name in enumerate(names, 1)}
                            declared = _declared_names(plan)
                            report["failure_stage"] = "workbook_validation"
                            for index, source in enumerate(discovered, 1):
                                item, details = process(source, workspace, index)
                                entry = {"source_ref": refs[source.name], **details}
                                if include_plan_labels and source.name in declared:
                                    entry["configured_workbook"] = source.name
                                report["workbooks"].append(entry)
                                if item is not None:
                                    inputs.append(item)
                                    report["validated_files"] += 1
                                # Include any failed candidate remaining in private staging, not
                                # only successfully accepted outputs.
                                candidate_bytes = sum(
                                    workspace.file_path("processed", path.name).stat().st_size
                                    for path in workspace.directory("processed").iterdir()
                                )
                                if candidate_bytes >= plan.max_total_output_bytes:
                                    raise PipelineError("Combined values-only output budget exceeded.")
                            report["failure_stage"] = "worksheet_compatibility"
                            report["worksheets"] = assess_layouts(
                                workspace, inputs, selected, plan, refs, expose=include_plan_labels,
                            )
                            compatible = len(inputs) == len(discovered) and all(
                                sheet["status"] == "compatible" for sheet in report["worksheets"])
                            if compatible and rehearse:
                                report["failure_stage"] = "worksheet_staging"
                                staged = MultiWorksheetStager(self.capacity).stage(workspace, inputs, plan)
                                if staged.plan_hash != plan_hash:
                                    raise PipelineError("Staged plan hash changed.")
                                for result, sheet in zip(report["worksheets"], staged.worksheets, strict=True):
                                    if result["worksheet_id"] != sheet.worksheet_id:
                                        raise PipelineError("Staged worksheet identity differs.")
                                    result["rehearsal"] = {
                                        "rows": sheet.rows, "columns": sheet.columns,
                                        "rule_gate": sheet.rule_gate, "artifact_count": len(sheet.artifacts),
                                        "rule_check_count": len(sheet.rule_checks),
                                    }
                                    for artifact in sheet.artifacts:
                                        if self.config.source.type != SourceType.LOCAL and not (
                                            0 < artifact.size_bytes <= self.config.security.max_file_size_mb * 1024**2
                                        ):
                                            raise PipelineError("Derived workbook exceeds cloud output size limit.")
                                        artifact.verify(workspace)
                                report["staging_verified"] = True
                            report["failure_stage"] = "final_source_verification"
                            verify_inputs(workspace, inputs)
                            verify(discovered, workspace)
                            if self.config.configuration_hash() != config_hash or plan.fingerprint() != plan_hash:
                                raise PipelineError("Assessment configuration changed.")
                            report["original_sources_verified"] = True
                            if compatible and capture_approval_evidence:
                                report["failure_stage"] = "approval_evidence"
                                if destination_hash() != initial_destination_hash:
                                    raise PipelineError("Destination binding changed during rehearsal.")
                                evidence = make_evidence(run_id=run_id, config=self.config, plan=plan,
                                                         source_hash=source_hash(),
                                                         destination_hash=initial_destination_hash,
                                                         staged=staged, source_count=len(inputs))
                        except Exception as exc:
                            main_failure = (report["failure_stage"], exc)
                        report["failure_stage"] = "workspace_cleanup"
                    report["workspace_cleanup_verified"] = True
                    if main_failure is not None:
                        report["failure_stage"], exc = main_failure
                        raise exc
                report["failure_stage"] = "connector_close"
            if compatible:
                report["passed"] = True
                report["assessment_status"] = "compatible"
                report["failure_stage"] = None
                if capture_approval_evidence:
                    if evidence is None:
                        raise PipelineError("Approval evidence is incomplete.")
                    report["approval_evidence"] = evidence.model_dump(mode="json")
            else:
                report["assessment_status"] = "incompatible"
                report["failure_stage"] = ("worksheet_compatibility"
                                            if report["source_selection"]["matched"] else "discovery")
        except Exception as exc:
            report["error_type"] = type(exc).__name__
            report["passed"] = False
            report["assessment_status"] = "failed"
        return report
