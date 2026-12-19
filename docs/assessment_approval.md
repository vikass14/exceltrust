# Pre-publication assessment and approval (phase 14.8.6)

This optional workflow adds review evidence to the established **multi-worksheet**
local and OneDrive/SharePoint publication commands. It does not change older
run commands or globally require approvals. Explicit publication confirmation
and all existing validation, safety, integrity and recovery rules remain in
force whether an approval is supplied or not.

## Workflow

Use a private existing directory outside the configured source, destination
and temporary workspace roots. For example, on POSIX:

```bash
mkdir -m 700 private_approvals
```

Use new JSON filenames for each run. Substitute your real configuration
and compiled plan paths for the illustrative names below.

### 1. Run a read-only staging rehearsal

```bash
exceltrust assess-workbooks \
    --config configs/local.yaml \
    --batch-plan compiled_plan.json \
    --rehearse \
    --evidence-out private_approvals/assessment.json
```

Only a successful full rehearsal with source and staging verification,
destination identity checks, workspace cleanup, and connector closure
creates approval evidence. Ordinary structural assessment cannot create it.
No output artifact is published by the assessment. Evidence is saved only in
the explicitly requested private local file.

Retain the printed assessment SHA-256 in a separate trusted location.
Review the assessment table and the structured evidence file. The evidence
contains timestamps, configuration/plan hashes, aggregate source and
destination bindings, staging fingerprint, worksheet IDs, counts,
dimensions and rule-gate statuses. It contains no original workbook names,
observed headers, cell values, file paths, raw source checksums or credentials.
Treat the evidence as private: counts and hashes may still be sensitive.

### 2. Approve the reviewed assessment

```bash
read -r -p "Assessment SHA-256 from the completed rehearsal: " EVIDENCE_SHA
exceltrust approve-assessment \
    --evidence private_approvals/assessment.json \
    --evidence-sha256 "$EVIDENCE_SHA" \
    --approval-out private_approvals/approval.json \
    --confirm-approval
```

If the supplied plan explicitly permits business-rule warnings and the
rehearsal's gate is `review_required`, independently inspect those warnings.
Only then add `--accept-rule-warnings`. A blocked rule cannot be overridden
by approval. The default approval lifetime is two hours, adjustable using
`--validity-hours` (1–24); approval never extends beyond 24 hours since
assessment. An expired or future-dated record is refused. The clock must
be correct. Retain the printed approval SHA-256 independently.

### 3. Publish only with a verified approval

```bash
read -r -p "Approval SHA-256 from the approval command: " APPROVAL_SHA
exceltrust run-local-multi-batch \
    --config configs/local.yaml \
    --batch-plan compiled_plan.json \
    --approval private_approvals/approval.json \
    --approval-sha256 "$APPROVAL_SHA" \
    --confirm-publication
```

For OneDrive or SharePoint, use the same workflow with the cloud config
for both steps, and replace the last command name with
`publish-cloud-multi-batch`. This requires genuine authorised Microsoft
authentication and an already resolved destination binding.

Both approval arguments must be present, or neither. With approval,
ExcelTrust reruns discovery, workbook validation and complete staging,
and checks the approval again before new destination folders/files or
cloud mutation intents are created. The approval binds:

- the exact configuration hash and batch plan fingerprint;
- local source names, file identity and content checksum/size, or cloud
  drive/item identity, name, eTag, content checksum and size;
- the local destination path and directory identity, or resolved cloud
  drive and parent item identity;
- the rehearsal's selected input layouts, schemas, record dimensions,
  verified input checks, rule checks/gates and artifact roles.

Only aggregate source/destination/staging hashes are exported. XLSX
archive bytes generated in two runs may differ (ZIP metadata, etc.).
The staging fingerprint binds verified structural/validation facts, not
a byte-for-byte commitment to future derived files. Normal staging and
publication still verify the actual generated artifacts. Changing any
binding, failing validation or expiry before publication blocks an
approval-gated run. A completed local manifest and the private durable
cloud multi-batch journal record approval and assessment IDs/digests.
A summary's `approval_verified=true` means the pre-publication gate
passed; only the actual completed run status demonstrates publication success.

## Trust boundary and limitations

This is an operator-controlled workflow, not a digitally signed approval,
authentication, separation-of-duties, mandatory organisational access
control, or single-use token. The trusted digest is supplied independently
by the operator. An attacker who can change both the private record and
the trusted digest can forge a record. An approval may be reused for the
same unchanged bindings within its lifetime; every run still has its
own folder and journal protection. Expiry is checked before publication
begins; an in-progress run continues normal verification and recovery
rather than aborting halfway solely due to expiry. An approval is not
proof of future destination availability or permissions.

Evidence files are bounded, canonical JSON with strict schemas. They are
written without overwriting existing files, with restrictive POSIX file
and directory permissions; unsafe links, invalid records and wrong
digests are refused. Keep approval directories under the operator's
control, never edit/recompute a digest to bypass a mismatch, and do not
commit private evidence/approval files, configuration or credentials.
Existing direct publication commands without approval remain supported
for backwards compatibility. Organisations requiring enforced independent
review should restrict how users invoke publication at a higher layer.

## Offline demonstration

```bash
python examples/assessment_approval_demo.py
```

The synthetic example simulates explicit review of fictional source data,
writes the evidence and approval under a private evidence folder, then
runs the approved local publication. Expect 2 validated source workbooks,
2 published values-only workbooks, 13 derived reports, a complete local
manifest, source integrity and cleanup. No actual Microsoft or GitHub
access occurs. The demo itself generates and approves only synthetic data;
real approvals must be explicitly reviewed.
