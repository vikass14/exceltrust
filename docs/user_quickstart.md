# ExcelTrust: getting started

ExcelTrust is a configurable Python library and CLI for validation-gated,
auditable spreadsheet processing. It is not tied to a particular organisation,
project, participant identifier or workbook template. Define the worksheet
layout, column mappings, source roles, business rules and destinations for
each project.

## Install from the repository for development

Use Python 3.11 or 3.12 (the versions in the project test matrix).
The following commands assume a Linux/macOS shell and a repository checkout:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,benchmark]"
exceltrust info
exceltrust --help
```

If already using a configured Codespace virtual environment, do not recreate
it. Windows users can use `.venv\Scripts\Activate.ps1` in PowerShell.
Desktop Excel and other optional engines have separate dependencies and
environment requirements. Installing the base package does not install Excel.

## Try the end-to-end workflow locally

No cloud account, Microsoft tenant or actual project data is required:

```bash
python examples/workflow_acceptance_demo.py
```

This example generates fictional workbooks in a new synthetic directory,
compiles a reusable project profile, rehearses the batch, creates synthetic
approval evidence, publishes to a new local output directory and verifies
the manifest and all outputs. It checks two different input layouts and
two logical worksheet groups. The original workbooks are preserved.
The example is a repository script, not an installed CLI command.

Read [workflow acceptance](workflow_acceptance.md) for the complete CLI
walkthrough, including separate evidence and approval SHA-256 values and
the read-only completed-run verifier.

## Prepare a real project

1. Copy an appropriate public example configuration and adapt it privately.
   Start with `configs/project_profile.example.json` for worksheet profiles
   or `configs/multi_worksheet_advanced.example.json` for explicit plans.
2. Describe the profile using `exceltrust describe-project-profile --help`,
   initialize a binding draft with `init-project-bindings` and explicitly
   assign each eligible workbook to a source role.
3. Compile the profile with `compile-project-profile`. The compiler is
   offline and does not inspect workbook cells.
4. Use `validate-config`, then `assess-workbooks` with `--rehearse` and
   review all configuration, layout, source and business-rule findings.
5. If your policy requires operator approval, create it using
   `approve-assessment` and retain the printed evidence digests separately.
   The existing CLI permits publication without approval arguments; these
   records provide optional evidence, not a substitute for access control.
6. Only when you are satisfied, use `run-local-multi-batch` for a local
   destination, or `publish-cloud-multi-batch` for an authorised cloud
   destination, with the explicit publication confirmation flag.
7. Verify completed local outputs with `verify-local-multi-batch` and a
   separately retained manifest digest. For cloud runs inspect the durable,
   private publication journal with `recover-cloud`. Never assume an
   interrupted remote publication can safely be retried.

See [reusable profiles](reusable_project_profiles.md),
[advanced worksheet layouts](advanced_worksheet_layouts.md),
[workbook compatibility](workbook_compatibility.md) and
[assessment approval](assessment_approval.md).

## Understand the output structure

For multi-worksheet processing the run contains values-only workbooks and
per-worksheet derived artifacts. Each worksheet can have these seven reports
(the long-format report is conditional on its configured transformation):

| Artifact | Purpose |
| --- | --- |
| Merged | Harmonised records appended from the configured source subset |
| Duplicates | Exact and configured key duplicate evidence; not silent deletion |
| Long | Configured reshaping of repeated measures/fields |
| Schema | Column definitions and profiling evidence |
| MappingReport | Source-to-canonical layout and field reconciliation |
| NotesSummary | Configured notes aggregated with source provenance |
| ProcessingSummary | Processing and validation evidence |

A timestamped output is independent of original inputs. Local multi-batch
publication includes a completion manifest; cloud multi-batch publication
maintains a private durable journal containing manifest-bound evidence.
Neither a local manifest nor a journal alone is a digital signature.

## SharePoint and OneDrive

Remote workflows require the appropriate configuration, authorised
Microsoft Graph authentication, resolved source and destination folders,
and administrator-approved permissions. Start with read-only preflight
and preview/assessment. **Do not grant write access or confirm publication
against production data for initial testing.**

Cloud processing downloads selected workbook snapshots programmatically into
private temporary storage. It does not require manual downloads, and the
original remote files are not overwritten. The system stages values-only
workbooks and derived outputs locally, validates them, and publishes to a
new timestamped destination. Local transient storage and credential
handling still need approval under your organisation's data policy.

See [cloud multi-worksheet publication](cloud_multi_worksheet_publication.md)
and [cloud batch validation](cloud_batch_validation.md).

## Scope and limitations

- Use the workbook compatibility assessment before relying on a particular
  format, worksheet feature or engine. The hardened multi-worksheet paths
  are intended for supported XLSX inputs. Other formats and engines should
  be treated according to their own validated capabilities.
- Values-only conversion does not automatically recalculate all formulas.
  Cached formula values can be missing or stale. Use a supported
  recalculation engine or explicitly accept cached values only when that
  decision is justified and validated. Do not assume formulas, macros,
  links or all advanced formatting are preserved in values-only outputs.
- Duplicate reporting is distinct from deduplication; business rules and
  source selections must be reviewed for each project.
- A clean test suite and security scan do not prove that all vulnerabilities
  are absent or that an organisation's compliance requirements are met.
- Mocked cloud tests establish software behaviour for simulated responses,
  not Microsoft tenant permissions, service limits or live end-to-end
  interoperability. Complete a separate authorised test-tenant pilot
  before using actual organisational data.

Keep private configs, actual workbook names, secret values, working copies,
approval records and outputs outside the public Git history. Do not share
real credentials or participant-level data in bug reports.
