# ExcelTrust

ExcelTrust is a validation-driven, auditable framework for spreadsheet data
engineering. It turns Excel workbooks into values-only copies and records
enough evidence to show that nothing was lost or changed along the way.

For each workbook it:

1. Checks file integrity: extension, size, ZIP structure, CRC, path traversal
   and zip-bomb limits, and a SHA-256 fingerprint.
2. Profiles the workbook: formulas, cached results, macros, external links,
   pivot tables, protection, charts, comments, and hidden rows, columns and
   sheets.
3. Picks an engine that can safely do the job, or refuses with a reason.
4. Replaces each formula with the result Excel last calculated, in a new file.
   The source is never modified.
5. Verifies the output: no formulas left, the same sheets, every value equal
   to what Excel showed.
6. Writes a hash-chained audit log, provenance and lineage records, and Excel,
   CSV, JSON and HTML reports.

## Status

Version 0.1.0, alpha. The end-to-end pipeline supports **local `.xlsx` files
with the openpyxl engine, using cached formula results**. The SharePoint and
OneDrive connectors and Microsoft authentication are implemented and tested
but not yet wired into the pipeline. Recalculation through Excel (xlwings) or
Spire.XLS is not available yet.

## Install

Python 3.11 or newer.

```bash
git clone https://github.com/vikass14/exceltrust.git
cd exceltrust
python -m pip install -e ".[dev]"
```

## Quick start

Create `config.yaml`:

```yaml
source:
  type: local
  local_path: input
  extensions: [.xlsx]

destination:
  type: local
  local_path: output

processing:
  engine: auto
  recalculate_formulas: false
  allow_cached_formula_values: true
```

Put workbooks in `input/`, then:

```bash
exceltrust validate-config --config config.yaml
exceltrust run --config config.yaml
```

Each run writes a timestamped folder under `output/`:

```
EXCELTRUST_OUTPUT_<timestamp>_<run>/
  values_only/          converted workbooks
  governance/           audit.jsonl (hash-chained) and checkpoint.json
  reports/              dashboard.html, Excel, JSON and CSV reports, manifest
  run_summary.json
  performance_metrics.csv
```

`exceltrust run` exits with:

| Code | Meaning |
| --- | --- |
| 0 | Every workbook was published |
| 1 | The configuration or pipeline failed before processing |
| 2 | At least one workbook failed, was rejected or was not processed |
| 3 | Workbooks were processed but report generation failed |

## What gets refused, and why

ExcelTrust prefers refusing a workbook to publishing a copy it cannot vouch
for. The openpyxl engine refuses a workbook with:

- formulas that have no cached result, or whose result is an error such as
  `#DIV/0!` (open and save it in Excel first);
- protected sheets or workbook structure;
- macros, external links, pivot tables, slicers, data models, connections,
  form controls, threaded comments, charts or images.

Formulas that return empty text, such as `IF(x,"",y)`, become empty cells.
Classic cell comments are kept.

## Python API

```python
from exceltrust.validation.integrity import assert_file_integrity
from exceltrust.profiling.workbook_profiler import WorkbookProfiler
from exceltrust.transformations.values_only import ValuesOnlyTransformer

assert_file_integrity("input/survey.xlsx")

profile = WorkbookProfiler().profile("input/survey.xlsx")
print(profile.total_formulas, profile.missing_formula_caches)

ValuesOnlyTransformer().transform(
    "input/survey.xlsx",
    "output/survey_values_only.xlsx",
    recalculate_formulas=False,
    allow_cached_values=True,
)
```

More examples are in [`examples/`](examples).

## Microsoft 365 credentials

Credentials are read from the environment or a `.env` file, never from the
YAML configuration. Copy `.env.example` and fill in `EXCELTRUST_TENANT_ID`,
`EXCELTRUST_CLIENT_ID`, `EXCELTRUST_MODE` (`device_code` or
`client_credentials`) and, for client credentials, `EXCELTRUST_CLIENT_SECRET`.
See `configs/sharepoint.example.yaml` and `configs/onedrive.example.yaml`.

## Testing

```bash
python -m pytest --cov=exceltrust
```

| Folder | What it checks |
| --- | --- |
| `tests/unit` | Each module behaves as written |
| `tests/integration` | The pipeline end to end, and business rules |
| `tests/regression` | Data preservation does not regress |
| `tests/efficacy` | ExcelTrust achieves its purpose against known answers: conversion accuracy, tamper detection, fuzzing, profiling accuracy and redaction. See [its README](tests/efficacy/README.md). |

CI runs the suite on Python 3.11 to 3.14, requires 85% coverage, and
smoke-tests the built wheel in a clean environment.

## Security

See [SECURITY.md](SECURITY.md). Audit logs and provenance records redact
secrets, tokens, email addresses and URLs.

## Licence

MIT. See [LICENSE](LICENSE).
