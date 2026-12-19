# ExcelTrust end-to-end workflow and acceptance (14.8.7)

## Purpose

Release acceptance is about verifying a complete, real workflow, not just
isolated individual modules. The example uses entirely fictional input
workbooks with two different layouts, merged multi-row headers, a reusable
project profile, an explicit worksheet source subset and harmonised columns.
One worksheet requests all seven derived reports; another intentionally
omits optional long-format output.

### Workflow

1. Describe a reusable project profile and bind its source roles.
2. Compile the explicit multi-worksheet batch plan.
3. Assess the source workbooks and run the complete read-only rehearsal.
4. Create private evidence and explicitly approve that evidence.
5. Confirm publication using the pinned approval digest and fresh validation.
6. Verify the completed publication using separately trusted manifest evidence.
   For cloud runs, inspect the durable local journal instead.

The existing approval-free publication commands are unchanged. Approval
records are optional operator evidence, not mandatory access control.

## A. Run the complete offline demo

```bash
python examples/workflow_acceptance_demo.py
```

The demonstration creates a new fictional local project, compiles the
profile, rehearses the batch and simulates explicit approval for the
synthetic data only. It publishes two values-only workbooks and thirteen
derived workbooks across two worksheet groups, then verifies the finished
directory and current originals. It also checks that the wrong manifest
digest is refused. It never contacts Microsoft or GitHub.

The terminal prints the synthetic configuration path, compiled plan path,
output directory and publication manifest SHA-256. Retain that digest
separately. The demo's intended output tree is:

```text
<timestamped run>/
  BatchManifest.json
  values/
    <original A>_values_only.xlsx
    <original B>_values_only.xlsx
  worksheets/
    orders/
      orders__merged.xlsx
      orders__duplicates.xlsx
      orders__long.xlsx
      orders__schema.xlsx
      orders__MappingReport.xlsx
      orders__NotesSummary.xlsx
      orders__ProcessingSummary.xlsx
    returns/
      returns__merged.xlsx
      returns__duplicates.xlsx
      returns__schema.xlsx
      returns__MappingReport.xlsx
      returns__NotesSummary.xlsx
      returns__ProcessingSummary.xlsx
```

The values-only suffix is controlled by the destination configuration.
The returns worksheet has no long-format specification, so six reports
are expected there, not seven.

## B. Execute the same workflow through the CLI

Use the fictional demo directory for practice. The example profile and
the demo's generated bindings are available for inspection.

```bash
DEMO=$(ls -td synthetic_data/workflow_acceptance_demo_*/ | head -n 1)
exceltrust describe-project-profile \
    --profile configs/project_profile.example.json

exceltrust compile-project-profile \
    --profile configs/project_profile.example.json \
    --bindings "${DEMO}bindings.json"
```

For a real project, create a different, private binding draft with
`init-project-bindings --profile PROFILE_PATH --output NEW_BINDING_PATH`,
edit the source role assignments, and compile to a new plan path
with `--output-plan NEW_PLAN_PATH`. Never commit real workbook names,
private configuration, credentials, or governance records. Ensure the
working directory is private and outside source and destination roots.
The provided synthetic profile is an example, not the schema of every
project.

For practice below, reuse the demo plan. Use new evidence filenames so
previous records cannot be overwritten.

```bash
exceltrust assess-workbooks \
    --config "${DEMO}pipeline_config.yaml" \
    --batch-plan "${DEMO}compiled_plan.json" \
    --rehearse \
    --evidence-out "${DEMO}evidence/cli-assessment.json"

read -r -p "Assessment SHA-256 from the completed rehearsal: " EVIDENCE_SHA

exceltrust approve-assessment \
    --evidence "${DEMO}evidence/cli-assessment.json" \
    --evidence-sha256 "$EVIDENCE_SHA" \
    --approval-out "${DEMO}evidence/cli-approval.json" \
    --confirm-approval

read -r -p "Approval SHA-256 from the approval command: " APPROVAL_SHA

exceltrust run-local-multi-batch \
    --config "${DEMO}pipeline_config.yaml" \
    --batch-plan "${DEMO}compiled_plan.json" \
    --approval "${DEMO}evidence/cli-approval.json" \
    --approval-sha256 "$APPROVAL_SHA" \
    --confirm-publication
```

The last command deliberately publishes a **second synthetic run**.
For actual projects confirm approval only after reviewing a successful
rehearsal. Publication prints the successful run's output directory and
manifest SHA-256; use those exact independently retained values:

```bash
read -r -p "Output directory printed by publication: " RUN_DIR
read -r -p "Manifest SHA-256 printed by publication: " MANIFEST_SHA

exceltrust verify-local-multi-batch \
    --config "${DEMO}pipeline_config.yaml" \
    --batch-plan "${DEMO}compiled_plan.json" \
    --output-directory "$RUN_DIR" \
    --manifest-sha256 "$MANIFEST_SHA" \
    --verify-current-sources
```

Add `--json` for redacted structured verification results. Expected
successful values: `manifest_verified=true`, `published_artifacts_verified=true`,
`current_sources_verified=true`, 2 verified values files, 13 verified
derived files. The verifier exits with code 2 if a run requires review,
or code 1 if configuration/argument loading fails before a structured
verification result.

## C. Verify a completed local publication independently

The producer now returns `manifest_sha256` only on a successful completed
run after reading back the pinned completion record. No additional
manifest object or output workbook is created by verification.

The verifier requires the original configuration and compiled plan,
the original timestamped run directory as an immediate child of the
configured destination, and a separately trusted SHA-256 of the exact
completion manifest bytes. It refuses missing or unpinned evidence,
inconsistent schema/roles/lineage, wrong configuration or plan, unexpected
files and folders, missing files, linked entries, budget violations and
checksum mismatches. Only paths derived from the validated configuration,
plan and expected manifest records are read; the verifier does not follow
arbitrary manifest path strings. The run directory must retain its private
permissions on supported POSIX systems.

The optional `--verify-current-sources` check compares eligible file names
and present-day byte digests against the original hashes recorded at
publication, not against an original inode recorded in the manifest.
An original can legitimately be updated later. In that case historical
publication artifacts may still verify, while current-source verification
fails. Without the flag the source status remains unknown (JSON null).

The trusted digest must be kept separately. Do **not** recalculate a digest
from a suspicious manifest to make a check pass. Earlier versions do not
print a manifest hash in the processing result; use only a previously
trusted independently retained digest for verifying earlier runs.
A checksum-pinned record is not a digital signature and cannot protect
against a party who controls both the data and the trusted digest. This
is point-in-time inspection of a quiescent local run: not concurrent-reader
locking, a recalculation of the transformation, or independent proof of
semantic data quality. An approval reference is recorded lineage, not a
fresh approval-validation decision. A failure after the completion marker
is created is uncertain: preserve it and investigate rather than relying
on marker presence alone. No automatic repair, deletion, retry or adoption.

## D. Using OneDrive or SharePoint

For a real cloud project use the equivalent legitimate cloud configuration
throughout assessment, approval and publication. The publication command is:

```bash
exceltrust publish-cloud-multi-batch \
    --config CLOUD_CONFIG_PATH \
    --batch-plan COMPILED_PLAN_PATH \
    --approval APPROVAL_PATH \
    --approval-sha256 "$APPROVAL_SHA" \
    --confirm-publication
```

Replace the uppercase example paths with existing private files. No remote
write occurs during the separate rehearsal. The cloud run must use the
same source version, approved destination and exact plan. After successful
publication inspect its recorded local journal:

```bash
exceltrust recover-cloud --config CLOUD_CONFIG_PATH --run-id RUN_ID --json
```

Here RUN_ID is the identifier printed by the cloud publication command.
This is a **local evidence inspection**: sealed journals describe remote
verification at publication, not current remote content. Do not delete
journals or retry uncertain mutations automatically. Live end-user
acceptance needs valid credentials, permission to use the test tenant,
and a nonproduction source/destination. Offline tests do not establish
those capabilities.

## E. Acceptance checks

| Scenario | Required outcome |
|---|---|
| Profile compilation, different worksheet layouts and selected sources | Complete explicit plan; validated rehearsal |
| Successful pinned approved local publication | 2 values files / 13 derived files; verified completion |
| Changed manifest digest or missing completion | Refuse verification |
| Missing, extra, replaced, linked or modified published file | Refuse verification; no writes |
| Inconsistent manifest paths, rule statuses, dimensions or report roles | Refuse before reading arbitrary artifact paths |
| Current original changed or newly discovered | Current-source check fails; historical output status separate |
| Wrong configuration or plan | Refuse |
| Allowed business-rule warning with explicit approval | Warning status preserved |
| Mocked successful cloud publication | Sealed journal with approval reference; inspection does not mutate remote state |
| Mocked uncertain cloud upload | Unsealed journal; manual review and blocked retry |

Complete the local demo, focused tests, full pytest suite and security checks
before release. Retain the terminal results as verification evidence.
A local run is not cloud live acceptance.
