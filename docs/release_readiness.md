# Phase 14.9.1 — Release readiness and package verification

This phase adds repository-only release checks and user guidance. It leaves
the core pipeline, public API, project metadata, workflows and version
untouched. It does not publish to PyPI, create Git tags, create a GitHub
release, connect to GitHub, or contact Microsoft.

## 1. Validate the checkout

Run from the ExcelTrust repository with its development environment active.
If needed, install the declared extras with
`python -m pip install -e ".[dev,benchmark]"`.

```bash
python -m compileall -q src/exceltrust/ release_tools/
python -m pytest tests/unit/test_release_readiness.py -v
python -m pytest tests/ -q
python -m security_tools.scan
python -m pip check
git diff --check
python examples/workflow_acceptance_demo.py
```

Resolve regressions, unexpected warnings and scanner findings before release.
Record the actual results and commit ID. Confirm the synthetic workflow
publishes and verifies two values-only files and thirteen derived reports
with no live credentials.

## 2. Build fresh artifacts and validate metadata

Run each step only if the last succeeded. Do not reuse an old dist folder.

```bash
REPO_ROOT="$(pwd)"
DIST_DIR="$(mktemp -d)"
python -m build --outdir "$DIST_DIR" &&
python -m release_tools.check_release --dist-dir "$DIST_DIR" &&
python -m twine check --strict "$DIST_DIR"/*.whl "$DIST_DIR"/*.tar.gz &&
ls -lh "$DIST_DIR"
```

The verifier requires exactly one wheel and one source distribution, with
matching static project version, required Python version, required dependency
names, nonempty summary and long description, description content type,
expected CLI entry point and core modules including Phase 14.8.7.
It inspects archive members without extracting them, checks wheel CRCs,
rejects links, path traversal/collisions, known private/generated filenames
and oversized inventories, then returns both SHA-256 checksums.

Only static versions in the current ExcelTrust package naming convention
are supported. The checks are intentionally conservative. A legitimate
future distribution containing a currently prohibited filename or using
dynamic metadata requires a deliberate revision of the policy and tests;
do not bypass the verifier. The checks do not constitute a full content
secret scan, dependency-resolution proof, reproducible-build guarantee
or code-signing service. Review the actual contents and licence as well.

If Twine reports a missing long description, check that the project README
is nonempty and that `pyproject.toml` references it correctly. Rebuild in a
new clean distribution directory and repeat validation; do not use an old
wheel. A strict Twine warning is a failed release gate.

## 3. Install the wheel into a separate virtual environment

```bash
ISOLATED="$(mktemp -d)"
python -m venv "$ISOLATED/venv" &&
"$ISOLATED/venv/bin/python" -I -m pip install "$DIST_DIR"/*.whl &&
(
    cd "$ISOLATED" &&
    "$ISOLATED/venv/bin/python" -I "$REPO_ROOT/release_tools/check_release.py" \
        --project-root "$REPO_ROOT" --installed
) &&
"$ISOLATED/venv/bin/exceltrust" info
```

The isolated check verifies package metadata version, console entry point,
module inventory and import origin in a fresh virtual environment without
system site packages. It runs dependency consistency, the installed CLI
help, its version/info command, and all 17 documented subcommand help
checks from a separate temporary working directory. It removes Python path
overrides for those subprocesses. It does not execute publication commands
or require cloud credentials.

Installing the wheel may need network access to the configured package
index to resolve its dependencies. In an approved offline environment use
an existing trusted wheelhouse with pip's `--no-index --find-links` options.
A failed or deferred install is not a pass. Build and installation paths
are fresh temporary directories; keep them until all checks finish and
record the actual artifact digests. Remove only the specific temporary
directories you created when no longer needed.

Before an initial release, repeat the full test suite and build/installation
checks under both Python 3.11 and 3.12. Existing GitHub workflows can be
run through the owner's normal process if desired; this phase needs no
GitHub connector and makes no changes to them.

## 4. Record release evidence

Use this checklist with actual results. Mark a gate passed only after it
has been executed successfully for the intended release candidate.

| Gate | Required evidence |
| --- | --- |
| Full regression tests | Test counts, failure status and reviewed warnings |
| Security assessment | Bandit, dependency audit, dependency consistency and reviewed exceptions |
| Source integrity | Synthetic workflow and completion verification; clean diff checks |
| Package metadata | Both fresh artifacts pass verifier and strict Twine |
| Installed package | Fresh isolated wheel installation and installed CLI smoke result |
| Compatibility | Python 3.11 and 3.12 test and packaging evidence |
| Documentation | Quickstart, reusable profiles, approval/recovery, known limitations |
| Repository hygiene | No private input, credentials, run evidence or generated ZIPs in release |
| Live cloud acceptance | Authorised test-tenant run before claiming production Microsoft interoperability |

Distinguish a local/synthetic release candidate from a production cloud
deployment. The final live cloud acceptance gate needs genuine authorised
Microsoft credentials. If not available, record it as **not executed**.
An initial experimental release may document this limitation, but do not
claim live cloud verification.

## 5. Release decision

After all applicable checks pass, the owner may decide whether to prepare
a public release, package index publication, Git tag and announcement.
That is a separate step. Retain the already tested version unless an
explicit version change is reviewed and the new version is rebuilt.
Never publish unreviewed source, real organisational data, or secrets.
