# ExcelTrust Security Assessment

## Assessment date

15 December 2026

## Security assessment tools

- Bandit — static Python security analysis
- pip-audit — dependency vulnerability assessment
- pip check — dependency consistency assessment

## Initial assessment results

| Assessment | Result |
|---|---|
| High-severity Bandit findings | 0 |
| Medium-severity Bandit findings | 0 |
| Low-severity Bandit findings | 3 |
| Bandit execution errors | 0 |
| Dependency vulnerability audit | Passed |
| Dependency consistency | Passed |

## Security findings

### B311 — Pseudo-random number generation

Seeded pseudo-random number generation is intentionally used for reproducible benchmarking. It is not used for cryptographic operations.

Disposition: Accepted for the documented benchmarking use case.

### B404 — Subprocess module

The subprocess module is required to execute security assessment tools.

Disposition: Accepted for the documented scanner use case.

### B603 — Subprocess execution

The security scanner executes commands using argument lists with shell execution disabled and explicit execution timeouts.

Disposition: Pending verification of command provenance and execution restrictions.

## Limitations

Static security analysis and dependency vulnerability assessments do not guarantee that software is free from vulnerabilities.

Additional assessment is required for authentication, cloud connectors, access control, sensitive data handling, concurrent operations, publication integrity and failure recovery.

## Release status

Security assessment is in progress. Production readiness has not yet been established.