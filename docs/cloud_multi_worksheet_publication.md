# Phase 14.8.2 — Cloud multi-worksheet publication

The multi-worksheet plan introduced in Phase 14.8.1 is reused unchanged
for SharePoint and OneDrive. This is an explicit new command, not an
automatic cloud route for the existing local or single-sheet commands.

## Execution contract

1. Run static and connected preflight, discover the eligible XLSX source
   set, check configured file/count/byte limits and reserve output names.
2. Download every selected original into a private temporary workspace;
   values-only process each workbook once and verify the accepted snapshot
   and candidate. The original remote workbooks are never overwritten.
3. Stage **all** logical worksheet output sets using MultiWorksheetStager.
   Validate explicit layouts, column harmonisation, required notes,
   duplicate keys, long-format choices and configured worksheet rules.
   A failed stage or unpermitted warning prevents all remote writes.
4. Capture a complete private publication manifest containing the
   configuration-bound plan digest, destination drive/anchor, exact
   timestamped root name, expected values-only workbooks, logical worksheet
   IDs, exact original source identities/versions/checksums, original sheet
   names and header rows, row counts, rule status/severity, and every expected
   derived artifact checksum/size. Store the manifest in the journal's
   version-2 context **before the first remote mutation**.
5. Create the exact journaled root, values folder, worksheets folder and
   each logical worksheet subfolder. Upload values-only workbooks first,
   followed by all derived artifacts. Every folder or upload is claimed
   durably before the connector performs the mutation. Names cannot be
   overwritten, and the existing Graph connector independently verifies
   each upload's bytes and identity/version. Source and local staging
   fingerprints are rechecked throughout publication.
6. Verify folder hierarchy, complete private workspace cleanup, close
   the connector, check the full manifest against all verified journal
   records, then write the completion seal.

The journal refuses an unplanned target, wrong path, checksum, size,
source subset, plan hash or duplicate worksheet/role. Derived receipts
bind the worksheet ID, role, plan hash and ordered contributor set.
The same artifact role can occur in different logical worksheets.

## Example output tree

Using a two-workbook plan with two logical worksheets, one requesting
long format and the other not:

```text
TIMESTAMPED_RUN/
  values/
    first_values_only.xlsx
    second_values_only.xlsx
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
```

This produces 2 values-only XLSX files and 13 derived XLSX files, with
5 folder creations (including the timestamped root), hence 20 verified
journal operations. The staged filenames and published filenames agree,
including filenames referenced in reports. Duplicate reports diagnose;
they do not delete records. Original source selection is explicit.

The complete manifest is held in the private local SQLite journal,
not uploaded as an extra JSON file. Keep the private run store on
persistent POSIX storage. It contains potentially sensitive source
metadata (names, remote identifiers, hashes and rule names). Do not
commit it to Git, upload it to public storage or distribute it casually.

## CLI and recovery

```bash
exceltrust publish-cloud-multi-batch --help
```

No credentials are needed to display help or execute the simulated tests.
For users who have an authorised Microsoft tenant and a verified cloud
configuration, the new command accepts that configuration and the generic
multi-worksheet JSON plan:

```bash
exceltrust publish-cloud-multi-batch \
    --config PATH_TO_AUTHORISED_CLOUD_CONFIG.yaml \
    --batch-plan PATH_TO_MULTI_WORKSHEET_PLAN.json \
    --confirm-publication --json
```

The example plan from 14.8.1 is synthetic; adapt worksheet names, headers,
file labels and rules to the actual authorised source files. Do not run
this publication command against real data or placeholder credentials
until the deployment owner has approved the tenant, locations and policy.

Existing recovery inspection supports v2 manifests as well as previous
v1 journals. It is offline; you do not need Microsoft credentials:

```bash
exceltrust recover-cloud --config PATH_TO_MATCHING_CONFIG.yaml --json
```

Use --run-id with the actual recorded run ID to see specific operation
decisions and worksheet expected/verified roles. The v2 summary reports
expected operations and missing operations; unresolved_operations now
includes unattempted planned operations for v2 runs. No source filenames
or remote item IDs are printed. Worksheet IDs, counts, rule gate status
and plan hash are shown; these may themselves be sensitive metadata.

A run that has verified every operation attempted so far but is missing
even one planned file or folder cannot be sealed. A crash, lost response,
wrong remote read-back, failed cleanup or failed connector closure
requires manual review. The run store blocks subsequent publication
while an unsealed/invalid prior run exists. Preserve all journal files
and any remote partial output; do not delete a journal merely to bypass
the block. Inspection cannot mutate, retry, resume, adopt or delete remote
objects. A recorded verified operation was verified when published;
offline recovery does not assert the remote object is still unchanged.

## Compatibility and limitations

- Prior v1 journal bodies, lineage checksums and completion seal format
  remain compatible. New runs use the same storage/locking system and
  a v2 context with a full manifest and a seal bound to that context.
- Cloud writes are serial, not a multi-file atomic transaction. Partial
  results may be visible in the destination before successful completion.
  The authoritative completion evidence is the private local journal
  and its seal. A verified receipt is not an automatic rollback.
- The connector continues to use its existing verified upload mechanism;
  no new Graph API or permission is introduced. Inputs and outputs are
  still XLSX; single physical header rows and cached formula values only.
- Source set is the eligible discovery snapshot. Individual source
  identities and versions are checked; newly added files after discovery
  are not incorporated mid-run. Upload read-back is at each publication,
  not a final second download of all prior outputs.
- Local journal digests and checksums detect accidental corruption and
  mismatched evidence, not malicious edits by a writer with access to
  the whole store. Persistent private storage and deployment permissions
  remain required. Per-stage and combined size/cell checks are not hard
  RAM or filesystem quotas. Repeated full-source verification and journal
  checks intentionally prioritize integrity over throughput.
- There was no live Microsoft or GitHub access during development.
  The automated Graph tests simulate the HTTP service; real tenant
  permissions, server behavior and a representative workload must still
  be validated before claiming production readiness.

## Focused checks

```bash
python -m pytest tests/unit/test_cloud_multi_journal.py \
    tests/integration/test_cloud_multi_batch_publication.py -v

python -m pytest tests/integration/test_cloud_batch_graph_end_to_end.py \
    -k test_multi_worksheet -v
```

Test coverage includes full expected-operation sealing, distinct worksheet
lineage, exact source subsets, wrong targets/bytes/receipts, context
corruption, partial runs, no overwrite, original source changes,
unpermitted and explicitly permitted warnings, missing sheets, combined
budgets, workspace cleanup and connector closure failures. The new
Graph tests exercise actual OneDrive and SharePoint connector code using
simulated HTTP, including same-source-folder destination and corrupted
remote read-back. The full repository and security scan remain acceptance
requirements in Codespaces.
