# Efficacy tests

Unit tests (`tests/unit`) check that each function behaves as written.
Efficacy tests check that ExcelTrust actually does its job on realistic
inputs, using known answers as the reference.

| File | Question it answers |
| --- | --- |
| `test_values_only_accuracy.py` | Does values-only conversion reproduce every result Excel computed, keep other cells and formats intact, leave no formulas, and never touch the source? |
| `test_tamper_detection.py` | Are flipped bytes, truncated downloads, hostile ZIPs and edited or forged audit records detected? Includes a seeded fuzz test. |
| `test_profiling_accuracy.py` | Do profiler counts match a workbook with known features, and do risky features block the openpyxl engine? |
| `test_redaction.py` | Do secrets and personal data stay out of logs and provenance? |

`workbook_factory.inject_formula_caches` writes Excel-style cached results
into a workbook saved by openpyxl, which never writes them itself. Those
cached values are the reference answers.

Tests marked `xfail` document known bugs or limitations. They pass today
because the bug is present; once a bug is fixed, delete its `xfail` marker
(strict markers will fail the run as a reminder).

Run only these tests:

```bash
python -m pytest tests/efficacy -rxX
```

`-rxX` lists every expected failure with its reason.
