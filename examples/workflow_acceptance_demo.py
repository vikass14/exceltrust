"""Full synthetic local workflow: bind, assess, approve, publish and verify."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from openpyxl import Workbook
import yaml

from exceltrust.config import PipelineConfig
from exceltrust.governance.checksum import sha256_file
from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
from exceltrust.orchestration.assessment_evidence import (
    AssessmentEvidence, approve_evidence, load_approval, load_evidence, write_record,
)
from exceltrust.orchestration.local_multi_batch import LocalMultiBatchExecutor
from exceltrust.orchestration.local_batch_verification import LocalBatchVerifier
from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan
from exceltrust.orchestration.project_profiles import (
    compile_project_profile, load_project_bindings, load_project_profile, write_binding_template,
    write_compiled_plan,
)


def main() -> int:
    root = Path("synthetic_data") / f"workflow_acceptance_demo_{uuid4().hex[:12]}"
    root.mkdir(parents=True, mode=0o700, exist_ok=False)
    source = root / "inputs"
    output = root / "outputs"
    source.mkdir(mode=0o700)
    output.mkdir(mode=0o700)
    for index, name in enumerate(("store_a.xlsx", "store_b.xlsx")):
        book = Workbook()
        try:
            sheet = book.active
            sheet.title = "Orders" if index == 0 else "Sales"
            sheet.append(["Synthetic monthly report"])
            if index == 0:
                sheet.append(["ID", "Spend", None])
                sheet.append([None, "January", "February"])
                sheet.merge_cells("A2:A3")
                sheet.merge_cells("B2:C2")
            else:
                sheet.append(["Order Number", "January", "February"])
            sheet.append(["001", 10, 12])
            sheet.append([f"00{index+2}", 25 + index, 30])
            returns = book.create_sheet("Returns")
            returns.append(["ReturnID", "Amount"])
            returns.append([f"R{index+1:03}", 5 + index])
            book.save(source / name)
        finally:
            book.close()
    originals = {path: sha256_file(path) for path in source.iterdir()}
    profile_path = Path(__file__).resolve().parents[1] / "configs" / "project_profile.example.json"
    profile = load_project_profile(profile_path)
    bindings_path = root / "bindings.json"
    write_binding_template(profile, bindings_path)
    # Simulate the user's intentional edit of this newly created draft.
    draft = json.loads(bindings_path.read_text(encoding="utf-8"))
    draft["sources"] = {"standard": ["store_a.xlsx"], "legacy": ["store_b.xlsx"]}
    bindings_path.write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8")
    compiled = compile_project_profile(profile, load_project_bindings(bindings_path))
    plan_path = root / "compiled_plan.json"
    write_compiled_plan(compiled, plan_path)
    print("PROJECT PROFILE COMPILATION")
    print(json.dumps(compiled.summary(), indent=2))
    config = {
        "project_name": "PROJECT_PROFILE_DEMO",
        "source": {"type": "local", "local_path": str(source.absolute()), "extensions": [".xlsx"]},
        "destination": {"type": "local", "local_path": str(output.absolute()),
                        "folder_prefix": "PROJECT_PROFILE_DEMO"},
        "processing": {"engine": "openpyxl", "values_only": True, "recalculate_formulas": False,
                       "allow_cached_formula_values": True},
        "orchestration": {"working_directory": str((root / "work").absolute())},
    }
    (root / "pipeline_config.yaml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    configuration = PipelineConfig.model_validate(config)
    plan = load_multi_worksheet_plan(plan_path)
    records = root / "evidence"
    records.mkdir(mode=0o700)
    report = WorkbookCompatibilityAssessor(configuration).run(
        plan, rehearse=True, capture_approval_evidence=True
    )
    if not report["passed"] or list(output.iterdir()):
        raise RuntimeError("Read-only rehearsal failed or modified destination.")
    evidence = AssessmentEvidence.model_validate(report["approval_evidence"])
    evidence_path = records / "assessment.json"
    evidence_hash = write_record(evidence, evidence_path)
    print("ASSESSMENT EVIDENCE SHA-256:", evidence_hash)
    # For this offline fictional demonstration only, simulate an operator
    # reviewing and explicitly approving the successful staging assessment.
    approved = approve_evidence(load_evidence(evidence_path, evidence_hash),
                                expected_sha256=evidence_hash, confirm=True)
    approval_path = records / "approval.json"
    approval_hash = write_record(approved, approval_path)
    print("APPROVAL SHA-256:", approval_hash)
    verified = load_approval(approval_path, approval_hash)
    result = LocalMultiBatchExecutor(configuration).run(plan, confirm_publication=True, approval=verified)
    if any(sha256_file(path) != digest for path, digest in originals.items()):
        raise RuntimeError("Synthetic original changed.")
    print("APPROVAL-GATED SYNTHETIC PUBLICATION")
    print(json.dumps(result, indent=2))
    print("Config:", root / "pipeline_config.yaml")
    print("Plan:", plan_path)
    print("Evidence:", evidence_path)
    print("Approval:", approval_path)
    if not result["passed"] or not result["approval_verified"]:
        return 1
    print("MANIFEST SHA-256:", result["manifest_sha256"])
    inspection = LocalBatchVerifier(configuration).run(
        plan, result["output_directory"], manifest_sha256=result["manifest_sha256"],
        verify_current_sources=True,
    )
    print("FINAL READ-ONLY ACCEPTANCE VERIFICATION")
    print(json.dumps(inspection, indent=2))
    if not inspection["passed"]:
        return 1
    refused = LocalBatchVerifier(configuration).run(
        plan, result["output_directory"], manifest_sha256="0" * 64,
    )
    if refused["passed"]:
        raise RuntimeError("Incorrect manifest digest was accepted.")
    print("Incorrect manifest digest refused. No files modified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
