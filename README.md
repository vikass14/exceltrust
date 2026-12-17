# ExcelTrust

**A validation-driven and auditable spreadsheet data engineering framework.**

ExcelTrust is a Python framework designed to support reliable, reproducible and traceable spreadsheet data processing.

## Key capabilities

- Workbook profiling and complexity assessment
- Values-only spreadsheet conversion
- Data cleaning, standardisation and harmonisation
- Data merging and reshaping
- Schema validation and data quality assessment
- SHA-256 checksum verification
- Validation-gated atomic file publication
- Audit trails and governance modules
- Persistent checkpoints and interrupted-publication recovery
- Structured Excel, CSV, JSON and HTML reporting
- Performance benchmarking
- Command-line interface

## Installation

Requires Python 3.11 or later.

For development installation from the repository:

```bash
python -m pip install -e ".[dev,benchmark]"
```

## Command-line interface

```bash
exceltrust info
exceltrust --help
exceltrust validate-config --config configs/codespaces.yaml
exceltrust run --config configs/codespaces.yaml
```

## Testing

```bash
python -m pytest tests/ -q
```

The development test suite has demonstrated 450 passing tests in a Linux-based Python 3.12 Codespaces environment.

## Security assessment

```bash
python -m security_tools.scan
```

The security assessment includes static code analysis, dependency vulnerability auditing and dependency consistency checks.

## Development status

Version: 0.1.0 — Under active development.

The current integrated pipeline supports local XLSX processing. SharePoint and OneDrive connectors have been developed, but full cloud pipeline integration and live cloud verification remain in progress.

Formula recalculation is not supported by the current openpyxl processing engine. Cached formula values require explicit configuration and validation.

ExcelTrust is not yet independently security-certified or validated for unrestricted production deployment.