# Workbook compatibility assessment (14.8.5)

Use the normal multi-worksheet JSON plan, either authored directly or
compiled from a reusable project profile and its source bindings.

```bash
exceltrust assess-workbooks --config configs/local.yaml --batch-plan compiled_plan.json
exceltrust assess-workbooks --config configs/local.yaml --batch-plan compiled_plan.json --rehearse --json
```

Paths are examples: substitute your existing valid configuration and
compiled JSON plan.

## Two assessment modes

| Check | Structural (default) | Full rehearsal |
|---|---|---|
| Exact source selection, source size/identity, values-only validation | Yes | Yes |
| Per-worksheet source layouts, advanced headers, notes presence | Yes | Yes |
| Strict schema and explicit mappings, required/optional columns | Yes | Yes |
| Estimated merged dimensions and merge cell budgets | Yes | Yes |
| References to duplicate, long-format and business-rule columns | Yes | Yes |
| Execute merge, duplicate, long, schema, mapping, notes and processing reports | No | Yes |
| Apply actual worksheet business rules and warning gates | No | Yes |
| Verify staged artifact contents and storage budgets | No | Yes |
| Publish files, create remote folders, write a publication journal | Never | Never |

Structural results are diagnostic, not a guarantee that all values will
satisfy rules, report output limits or publication requirements. In
rehearsal the existing stager executes the normal pipeline's derived
artifact generation and validation gates in private temporary storage.
A staging failure is reported by stage and exception type, not with
arbitrary exception text. No published completion manifest is produced.
Even a successful rehearsal is not publication authorization: later
publication must explicitly confirm and independently verify fresh inputs,
destination readiness and all gates.

## Output and privacy

The CLI displays a table, or JSON with `--json`. The JSON includes
configuration and plan hashes, ordinal source references, worksheet IDs,
validation check names/statuses, counts, dimensions, findings, execution
mode, source verification and workspace cleanup flags. When a source is
rejected the worksheet may be marked incomplete. Fully explicit source
bindings reject missing and unexpected workbooks. An unbound worksheet
selects all eligible sources according to the normal plan semantics.

By default, no observed filenames, source headers, cell contents,
absolute paths, credentials, raw exception messages or derived reports
are included in the assessment result. Worksheet IDs are part of the
user-authored plan. `--include-plan-labels` deliberately exposes
configured workbook, worksheet and column names only. Treat all
assessment reports as private operational information; even counts and
plan IDs can be sensitive. Unrecognised layout errors use generic codes.

A missing required note sheet/column, mapping collision, unexpected
unmapped column (unless explicitly allowed), missing worksheet, source
change, or failed validation blocks success. Optional missing columns
and optional notes produce warnings. Rehearsal additionally uses the
normal plan's business-rule warning policy.

## Storage and safety

The assessment supports the existing local, OneDrive and SharePoint
configurations under the same single-worker values-only, security and
integrity restrictions as the established pipeline. There is no
publication confirmation option. Do not disable existing integrity
checks to make a workbook pass. The configured workspace must be
private and separate from local input/output roots. Cloud operation
requires legitimate source access and existing authentication settings;
no actual Microsoft credentials are needed to use the synthetic demo.

Local assessment snapshots source bytes into temporary storage. Cloud
assessment retrieves temporary working copies; it does not edit remote
originals, create output folders or upload artifacts. No durable
publication journal is created. Processing uses the configured
values-only engine and formula-cache policy (no new recalculation engine).
Source identity/version and accepted candidates are reverified before
success. Temporary workspaces are cleaned on normal/failing execution;
cleanup failure blocks success. Forced process termination can leave an
orphaned temporary workspace, handled by the existing retention tools.

## CLI exit codes

- 0: requested assessment completed and passed.
- 1: malformed/unsupported configuration or plan, or failure before a
  structured assessment can be returned.
- 2: structured assessment incompatible or failed.

Run the synthetic example without any network access:

```bash
python examples/workbook_compatibility_demo.py
```

The example creates two fictional originals and compiles the existing
example profile. It rehearses both worksheet groups. It deliberately
leaves synthetic configuration, original files and compiled plan for
further experimentation, while the destination stays empty and the
private processing workspace is cleaned. Never use sensitive data in
examples or commit real bindings and assessment output.
