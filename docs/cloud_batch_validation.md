# Cloud batch validation and recovery test matrix

The Phase 14.7.7 integration suite exercises the existing one-worksheet
cloud batch executor using synthetic Excel workbooks, the actual Graph
client, OneDrive and SharePoint drive connectors, local processing,
capacity checks, validation, folder management, upload verification,
durable SQLite journals, and recovery inspection. HTTP responses and
token acquisition are simulated; authentication settings availability is
mocked. Static configuration preflight is otherwise exercised.

Run it with:

```bash
python -m pytest tests/integration/test_cloud_batch_graph_end_to_end.py -v
```

The focused suite contains 25 test methods. Three CLI tests require Typer
and Rich; these should be installed as project dependencies in Codespaces.
All 25 should pass there before closing the phase. Tests require POSIX
private journal storage. No Microsoft tenant, GitHub integration,
credentials, signed real URLs, or real remote files are necessary.

## Verification matrix

| Area | Expected contract |
| --- | --- |
| OneDrive complete batch | Two source workbooks produce two values-only files, seven derived files, verified independent byte read-back, and a sealed 16-operation journal |
| SharePoint same-folder destination | Original items remain unchanged; timestamped root is created under the original folder; explicit harmonisation is reflected in mapping output |
| XLSX evidence | Formula caches are preserved as values, leading-zero IDs and zero/false survive, row provenance remains, duplicates are reported without deleting rows, long-format and processing counts reconcile |
| HTTP transfer | Trusted Graph URLs only; authenticated metadata requests; separate credential-free storage session; TLS verification enabled and automatic redirects disabled (trusted download redirect is handled explicitly); paginated source discovery; contiguous chunk offsets; checksum and byte count match |
| Multiple runs | A sealed prior run allows a distinct timestamped run without overwriting originals or earlier outputs |
| Refusal before mutation | Missing confirmation, invalid workbook, uncached formula, missing worksheet, required notes missing, source count limit, source changes during download, changed staged artifact, unsafe pagination |
| Fail-closed publication | Untrusted upload URL, 503 on a non-idempotent POST, lost final response, corrupted read-back, moved folder, changed source after upload, connector close failure |
| Durable recovery | A mutation needs a durable attempting record, verified originals bind every derived file, uncertain operation remains unresolved, no automatic retry or deletion, and subsequent runs are blocked by an unsealed journal |
| CLI | Explicit confirmation; redacted JSON results; success and incomplete-publication exit codes; recovery inspection performs no network requests or mutations |

The synthetic service checks that each folder creation and upload session
is claimed in the durable journal before it handles the request; the
storage double verifies each uploaded chunk against the corresponding
journal intent. Derived intents must reference every verified original
source in the batch. Tests retrieve the actual generated workbook bytes
from the synthetic destination and inspect their content and checksums.

## Release boundaries

Passing these tests demonstrates behaviour against the simulated service,
not correctness of the real Microsoft service or tenant configuration.
The complete Codespaces pytest suite and security scan must still pass.
The batch command currently supports **one explicitly selected data
worksheet**, not a configurable list of worksheet-specific template
rules. A derived report is local-stage evidence; the durable journal
records publication. Cloud writes remain sequential, not a cross-file
transaction. Interrupted operations require conservative manual
reconciliation; the existing recovery command is local inspection only.

Real authentication, permissions, throttling/service variations,
approved destination policy, representative large-workbook performance,
and full multi-worksheet template workflow remain separate acceptance
requirements. Do not exercise a live tenant with real data until the
appropriate owner has granted authorization and approved the environment.
