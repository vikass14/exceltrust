# Generic multi-worksheet processing (Phase 14.8.1)

ExcelTrust's new local multi-batch executor uses a separate JSON plan:
one configuration entry per logical dataset, selected sheets and header
rows, explicit per-source aliases, mappings, duplicate keys, optional
long-format transformation, optional notes, and optional business rules.
There are no project-specific sheet names or columns in the executor.
The example is synthetic retail data, not a required schema.

## Local execution

Use the example source generator:

```bash
python examples/multi_worksheet_demo.py
exceltrust run-local-multi-batch --help
```

The program prints the exact configuration file and completion manifest
paths. To repeat the run with the CLI, use the printed configuration path:

```bash
exceltrust run-local-multi-batch \
    --config PATH_FROM_DEMO \
    --batch-plan configs/multi_worksheet.example.json \
    --confirm-publication --json
```

For a real local dataset, create existing source and destination
directories and a separate private workspace. Start with the generated
configuration but replace the paths, project name and plan selections.
The source must be a nonrecursive directory, extensions must be exactly
`[".xlsx"]`, and processing must be serial and values-only with cached
formula permission, recalculation disabled, no macros or external links.
Original files remain untouched. Exclusions follow the configured
patterns (case-insensitive); every eligible discovered file must
contribute to at least one worksheet. Content-based skipping is refused.
An existing destination root is required; a new uniquely named
timestamped subdirectory is used per run. On POSIX, its subdirectories
are created and verified with private mode 0700. The root must not
be a symlink; use a trusted storage location.

## Plan semantics

- `worksheet_id` is a unique lower-case identifier, not an actual
  workbook sheet name.
- `sheet_name` and `header_row` select one rectangular table per file,
  starting with a single physical header row numbered from 1. Sheet and
  column names are exact, case-sensitive. `source_layouts` can override
  both fields by exact original XLSX filename.
- `include_sources` is an explicit list of source filenames. Empty means
  all eligible files. Unknown names, duplicate labels, overrides outside
  the selection, and uncovered discovered sources fail closed.
- Without harmonisation, the selected tables must have the same schema.
  Harmonisation defines explicit canonical columns, required columns
  and mappings by filename. The established harmoniser checks schema
  and value preservation; it does not infer mappings or silently discard
  populated data. Optional columns may be filled with missing values.
- `duplicate_key_columns` selects a business key or subset. Empty means
  exact whole-business-row duplicate analysis only. Duplicates are
  reported, **never removed**.
- `long_id_columns` and `long_value_columns` must both be nonempty or
  both omitted. They cannot overlap. A long-format artifact is generated
  only when requested.
- `notes_sheets` explicitly selects additional text/cell extraction;
  `require_notes` makes those sheets mandatory. No notes content is
  inferred from particular project names.
- `validation_rules` is an optional existing ExcelTrust rule set
  (`not_null`, `unique`, `range`, `allowed_values`, `relationship`).
  Rules evaluate the merged, harmonised business columns, not provenance
  columns. Failure, missing columns or skipped checks prevents any
  publication. Warnings are refused unless explicitly permitted by
  `allow_rule_warnings`. The manifest records the status and severity,
  not observed cell values. If no rules are configured, the business-rule
  gate is labelled `not_configured` (workbook validation still runs).

Each source is copied once into the private workspace and values-only
processed once. Selected sheets then independently reuse that
validated candidate. _source_row is a one-based row index after the
header; original Excel row = header_row + _source_row. The mapping and
processing reports record actual selected source sheet/header evidence.

## Output layout

```text
NEW_TIMESTAMPED_FOLDER/
  values/
    store_a_values_only.xlsx
    store_b_values_only.xlsx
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
  BatchManifest.json
```

The example produces 2 values-only files and 13 derived XLSX files.
The manifest identifies configuration/plan fingerprints, selected
sources and worksheet row counts, permitted rule results, every
artifact's relative path, size and SHA-256, and workspace cleanup status.
Reports contain original data or notes as required; restrict access to
all output files and treat filenames, checksums and rule names as
potentially sensitive metadata.

## Integrity, capacity and recovery boundaries

All eligible inputs must pass existing workbook validation, source and
candidate fingerprints must agree, and all output sets must stage
successfully before local publication begins. Input snapshots, all
staged artifacts, original source set, and copied output bytes are
checked. Directory identities and parent links are checked before
publication. The plan has bounds on source count/bytes, per-stage
cells, cumulative merged cells, and cumulative output bytes. The
existing storage capacity and ZIP expansion checks are used.
Byte limits are verified after artifact creation; they are not a quota
or hard RAM limit.

Each file is published without overwrite by the existing AtomicPublisher.
The directory is visible while outputs are being written; this is **not**
an atomic multi-file transaction. Only a valid final BatchManifest.json
with matching artifact fingerprints indicates a completed batch.
The manifest is written last, after cleanup and checks; if copying or
cleanup fails, preserve the incomplete directory for manual review.
No automatic recovery, deletion, repair or resumption is implemented
for this new local command. The manifest is not digitally signed;
it does not defend against an adversary who can rewrite all outputs
and their manifest, or guarantee crash durability on every filesystem.
Do not share the workspace with untrusted writers.

Current limitations: local XLSX, single-row headers, append by logical
worksheet, cached formula values only; no multi-row or fuzzy header
detection, cross-sheet joins, fresh formula calculation, CSV/Parquet
exports or general workflow DSL. The old single-sheet cloud publication
command remains unchanged. Remote multi-worksheet publication requires
distinct operation identities, durable journal and recovery changes;
this phase does not add cloud writes or require Microsoft credentials.
