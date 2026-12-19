# Phase 14.8.3 — Explicit advanced worksheet layouts

Both established multi-worksheet commands support optional advanced
layout extraction. This is opt-in; existing plans, single-row behaviour,
legacy plan fingerprints and sealed legacy journals remain unchanged.
This example uses fictional orders, but no business-specific names or
fields are hardcoded in the extractor.

## Plan

Use `configs/multi_worksheet_advanced.example.json` as a template. For the
example, store_a.xlsx has an Orders worksheet with a title in row 1,
a vertically merged ID across A2:A3, and Spend merged across B2:C2.
B3 and C3 contain January and February. Its two data rows are 4 and 5.
store_b.xlsx has a conventional header at row 2 on Sales and uses
Order Number, January, February. Adjust the plan and mappings to match
your own workbook layout before execution.

| Field | Meaning |
|---|---|
| header_row | Physical Excel row of the first header, 1-based; existing field |
| table_layout.header_rows | Number of header rows, 1–32 (default 1) |
| table_layout.first_column | First included physical column, 1-based (default 1) |
| table_layout.last_column | Inclusive last included column (null: infer from the populated header or actual header merges) |
| table_layout.data_start_row | First data row (null: immediately after the header) |
| table_layout.data_end_row | Inclusive last data row (null: read through stored worksheet rows) |
| table_layout.header_separator | Printable nonblank separator, 1–16 characters (default " \| ") |
| table_layout.expand_merged_headers | Expand actual Excel merge metadata in headers (default true) |

A per-source `source_layouts` entry replaces the complete worksheet
layout. Omit its `table_layout` to use the legacy single-row extraction
for that source. Add its own `table_layout` when it is also complex.
The legacy default is unchanged when no advanced layout is selected.
Use the exact flattened names in harmonisation, and use canonical names
for duplicate checks, long-format roles and business validation.

## What is preserved and what is selected

- The original XLSX is not modified. The existing values-only conversion,
  original-verification and validation gates still apply.
- Headers are constructed top-to-bottom using the declared separator.
  Actual horizontal and vertical merged header spans are expanded only
  within the selected header rectangle; vertical spans contribute their
  anchor only once per output column.
- No guessed forward fill, case folding or fuzzy header matching. Blank
  unmerged header components are simply absent, and entirely unnamed or
  duplicate flattened columns are refused. Nonblank components must be
  text. Dates/numbers must be represented as text in headers.
- Data values are kept as object dtype, preserving text IDs, numeric
  values, booleans and internal blank rows. No merged data is filled;
  merged cells crossing the selected header or intersecting its selected
  non-header region cause failure.
- Explicit bounds are intentional table selection: cells outside an
  explicitly declared left/right boundary and rows before the header or
  after an explicit data end are excluded from derived tables, not from
  the full values-only workbook. Use an explicit last row to exclude
  known footers. There is no automatic footer or subtotal detection.
- An intentional gap following the header must be blank within the
  selected columns; an explicit data end must be present within stored
  worksheet rows. With an inferred right boundary, nonempty cells to its
  right cause refusal instead of silently losing them.
- Selected formulas/errors, overlapping merge declarations, ambiguous
  headers, invalid bounds and budget violations are refused.
- The existing merged provenance `_source_row` remains a 1-based
  logical record number. The physical Excel row is
  `data_first + _source_row - 1`, including internal blank rows.

## Evidence and limitations

ProcessingSummary.xlsx gains a `worksheet_layouts` sheet when advanced
layouts were used, recording the exact selected physical rectangle,
header and data row bounds and header expansion settings. MappingReport
continues to record the flattened-to-canonical mapping. Local manifest
and cloud journal retain the supplied advanced layout; report generation
reopens checksum-bound candidate workbooks with the same layout and
reconciles every mapped value with the merged workbook.

Existing report metrics count selected records, not all Excel cells or
out-of-rectangle footer rows. The new extractor reads merge declarations
using bounded XML streams, rejects DTD/entity declarations and only
accepts internal conventional OOXML worksheet targets. Advanced layout
limits include 10,000 merge declarations, 256 MiB uncompressed selected
worksheet XML and 2 MiB per workbook/relationship metadata member.
Existing workbook expansion and output/cell budgets continue to apply.

This does not detect arbitrary tables, non-contiguous ranges, repeating
headers, merged data semantics, multi-table worksheets or infer business
schema. It does not recalculate formulas. Live Microsoft 365 permissions,
service behaviour and deployment remain unverified.

## Commands

Use an existing, valid local or cloud pipeline config. For synthetic
local workbooks matching the example:

```bash
exceltrust run-local-multi-batch --config configs/your-local.yaml \
    --batch-plan configs/multi_worksheet_advanced.example.json \
    --confirm-publication
```

The equivalent cloud command remains `publish-cloud-multi-batch`. Do
not run live cloud publication until you possess authorised credentials
and have verified the source/destination and plan in a test tenant.
