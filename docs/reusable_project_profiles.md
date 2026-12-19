# Phase 14.8.4 — Reusable project profiles and guided configuration

A project profile is a local, reusable specification of worksheet layout,
canonical business columns, validation rules, duplicate keys, long-format
roles, notes, source-role membership and budget limits. It is deliberately
separate from the storage pipeline configuration (local/SharePoint/OneDrive)
and the actual filenames for one execution.

The compiler is **offline and configuration-only**. It creates ordinary
Phase 14.8.3 multi-worksheet JSON plans. Existing local and cloud executors,
source checks, business-validation gates, manifests, recovery behaviour and
publication confirmation remain unchanged. It does not inspect Excel data,
discover sources, authenticate to Microsoft, or publish anything.

## 1. Describe a profile

Use the fictional example in `configs/project_profile.example.json` as
a starting point, or copy it and edit the template to suit a new project.

```bash
exceltrust describe-project-profile \
    --profile configs/project_profile.example.json
```

The guide displays each role's minimum and maximum number of files, which
worksheet outputs use that role, the overall source budget, and the
normalized profile hash. Use `--json` for machine-readable output.

## 2. Create a binding draft

```bash
mkdir -p outputs/project_profile_config

exceltrust init-project-bindings \
    --profile configs/project_profile.example.json \
    --output outputs/project_profile_config/bindings.json
```

Open the created JSON file and edit only the `sources` dictionary for
this execution. For the fictional example it will look like the following
excerpt (retain version, profile ID and generated fingerprint):

```json
{
  "sources": {
    "standard": ["store_a.xlsx"],
    "legacy": ["store_b.xlsx"]
  }
}
```

The actual draft starts with empty arrays, explicitly prompting you to
list real filenames. Use exact workbook *basenames*, including the XLSX
extension. No directories, URLs, globs, regular expressions or guessed
mappings. Each eligible workbook must be assigned exactly once, including
case-insensitive duplicate checks. Optional roles with zero files must
have empty arrays; required roles cannot be empty.

The binding file is pinned to the exact normalized profile fingerprint.
If you edit the profile, initialize a **new** binding draft, review the
new rules, and assign its files again. A stale binding is not accepted.

## 3. Dry-run configuration

```bash
exceltrust compile-project-profile \
    --profile configs/project_profile.example.json \
    --bindings outputs/project_profile_config/bindings.json
```

With no output path, the command validates the schemas, role counts,
profile hash, mappings, per-worksheet source selection and resulting plan
but creates no files. It is not a workbook preview or business-data test.
A success means the configuration can be represented by an existing
multi-worksheet batch plan, not that the workbook data is valid.

## 4. Compile a plan

```bash
exceltrust compile-project-profile \
    --profile configs/project_profile.example.json \
    --bindings outputs/project_profile_config/bindings.json \
    --output-plan outputs/project_profile_config/compiled_plan.json
```

The resulting plan contains explicit exact source labels and role-derived
per-file layouts and mappings, and can be loaded by the existing
`load_multi_worksheet_plan` function. Changing only filenames in the
bindings does not require changing processing code. Binding dictionary
order and order within role arrays do not change the compiled plan or
binding hash.

The compiler gives a normalized profile SHA-256, normalized binding
SHA-256, and existing batch-plan hash. Profile and binding hashes cover
their validated, canonical JSON (sorted keys, single trailing newline;
binding filename lists sorted); they are not raw input-file checksums.
The batch-plan hash uses the existing plan fingerprint method and is the
same hash used in execution evidence. Retain the profile, final bindings,
compiled plan and outputs privately for audit. The existing execution
manifest records the **compiled plan hash**, not the separate profile
or binding hash; the compiler reports the linkage. It is not a signature
or tamper-proof provenance chain.

The output file must be new, its parent directory must exist, and
symbolic-link paths are rejected. Publication of local JSON uses the
existing atomic no-overwrite publisher. The writer assumes a
user-controlled output directory; it is not a sandbox around an
adversarial shared filesystem. Never store credentials in the profile
or bindings; keep real workbook labels and generated plans out of
public version control. Configuration reads and generated plans are
limited to 1 MiB JSON. The compiler rejects duplicate JSON keys,
non-finite constants, unsupported schemas, and excessive role expansion.

## 5. Run the compiled plan

Use an existing valid pipeline config. Local execution:

```bash
exceltrust run-local-multi-batch --config configs/your-local.yaml \
    --batch-plan outputs/project_profile_config/compiled_plan.json \
    --confirm-publication
```

Cloud execution uses the same compiled plan with
`publish-cloud-multi-batch` plus a valid cloud config and authorized
credentials. Do not attempt live publication using placeholders.
The existing executor independently discovers eligible files and
refuses both missing and additional bound source labels before
publication. It then validates actual workbook layouts, mappings,
values and business rules. This strict discovery gate applies to the
compiled plan; it does not mean the compiler itself inspected the files.

## Profile structure

| Field | Purpose |
|---|---|
| version | Profile schema version (1.0). |
| profile_id | Stable lowercase project-template identifier. |
| description | Optional explanatory text. |
| roles | Named template formats with min_files and max_files. |
| template | Existing multi-worksheet plan schema, without any filename-specific selections or mappings. |
| worksheet_roles | One role specification for every worksheet_id in template. |
| source_roles | Explicit roles contributing to that worksheet. |
| role_layouts | Optional WorksheetLayout overrides per role, including advanced table_layout. |
| role_mappings | Optional original-header to canonical-column mapping per role. |

A role may contribute to multiple worksheets, but every declared role
must contribute somewhere. An optional role can be empty; if that
would leave a worksheet without any sources, compilation is refused
instead of accidentally using the legacy "all sources" default.

The `template` can use all existing worksheet features, including
Phase 14.8.3 multi-row headers. A role-specific layout replaces the
complete default layout; if its table_layout is omitted, legacy
single-row extraction applies. A role mapping requires harmonisation,
uses distinct canonical targets and cannot map provenance columns.
Where harmonisation is defined, keys, long-format roles and business
validation references must use declared canonical columns, even when
unmapped extras are retained. Actual source columns are verified
only by the executor. There is no schema inference, filename-pattern
matching, automatic role assignment, profile registry or arbitrary code
execution.

The supplied example uses a standard Orders sheet with a title in row 1,
a vertically merged ID across A2:A3, Spend merged across B2:C2, and
January/February in B3/C3. Legacy Sales files use a conventional single
header at row 2. Both contribute to orders; only standard files
contribute to returns.

## Synthetic end-to-end demo

```bash
python examples/project_profile_demo.py
```

Creates a unique private synthetic-data directory, produces two
fictional workbooks, writes a bound plan and runs the existing local
pipeline. Expected: two validated and published values-only files,
13 derived artifacts for two worksheet groups (one long report),
a complete manifest, verified workspace cleanup, unchanged originals.
No cloud credentials or GitHub connection are required.
