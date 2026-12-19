# Publishing the initial ExcelTrust release

This guide prepares a release of the exact reviewed source commit. It does not
automatically publish any code, artifacts, tags, or announcements.

The intended initial version is 0.1.0, matching the previously reported
project metadata. Check the actual `pyproject.toml` and existing release history.
Do not overwrite any previously used release version or tag. A name or version
conflict requires an explicit decision, new validation and a fresh build.

## 1. Review and select the source commit

Follow [release readiness](release_readiness.md). Review the repository
licence, README, changelog, citation metadata (if used), dependency metadata,
configuration examples, quality checks and known limitations.

Before making a repository public, review tracked files and relevant Git
history, including old commits, for passwords, API tokens, client secrets,
real workbook data, research data, private configuration, output evidence,
and other confidential content. A filename-based artifact check cannot do
this review. If a real secret has been committed, stop, revoke or rotate the
secret, address the history exposure, and obtain any necessary organisational
approval before release. Do not paste suspected credentials or private
filenames into issue reports or chat.

Use the normal reviewed branch/merge process. In particular, if development
is on a feature branch, do not assume that main contains the same code.
Merge the intended changes through your normal workflow and test the exact
commit you plan to release. A public tag must identify that commit.
Avoid staging generated ZIPs, test data, output directories or local secrets.

Inspect:

```bash
git status --short
git branch --show-current
git log -1 --oneline
git tag --list
git ls-files
```

The owner should also check existing remote tags and release records through
their usual GitHub account. This guide does not access GitHub.

Before calling a candidate release-ready, record actual regression and
security scans, synthetic workflow, Python 3.11 and 3.12 compatibility,
isolated installation and artifact review. Record unavailable checks as
not executed. If live cloud acceptance is unavailable, retain the experimental
label and the limitation in the release notes. A local release does not
establish production cloud readiness.

## 2. Build from the selected commit

From the checkout with the development virtual environment active, create a
new temporary directory and export only the reviewed tracked commit. This
avoids accidentally using uncommitted working-tree files or old dist files.
Do not proceed if required changes are uncommitted.

Run this as one block in the same terminal:

```bash
REPO_ROOT="$(pwd -P)"
RELEASE_COMMIT="$(git rev-parse HEAD)" &&
RELEASE_DIR="$(mktemp -d)" &&
mkdir -p "$RELEASE_DIR/source" "$RELEASE_DIR/dist" &&
(
    set -euo pipefail
    git archive "$RELEASE_COMMIT" | tar -x -C "$RELEASE_DIR/source"
    cd "$RELEASE_DIR/source"
    python -m build --outdir "$RELEASE_DIR/dist"
    python -m release_tools.check_release --dist-dir "$RELEASE_DIR/dist"
    python -m twine check --strict "$RELEASE_DIR/dist"/*.whl "$RELEASE_DIR/dist"/*.tar.gz
    cd "$RELEASE_DIR/dist"
    sha256sum *.whl *.tar.gz > SHA256SUMS
    sha256sum -c SHA256SUMS
)
```

Do not continue if any step fails. Verify the version matches the intended tag:

```bash
DIST_DIR="$RELEASE_DIR/dist"
VERSION="$(python -c 'import sys,tomllib; print(tomllib.load(open(sys.argv[1],"rb"))["project"]["version"])' "$RELEASE_DIR/source/pyproject.toml")"
printf 'Commit: %s\nVersion: %s\nArtifacts: %s\n' "$RELEASE_COMMIT" "$VERSION" "$DIST_DIR"
ls -lh "$DIST_DIR"
```

Save the exact commit and SHA-256 digests privately for the evidence record.
The SHA-256 file verifies artifact integrity against the recorded digests;
it is not a signature and does not prove authorship or reproducible builds.

Install that exact wheel in a new virtual environment and verify the real CLI:

```bash
ISOLATED="$(mktemp -d)" &&
python -m venv "$ISOLATED/venv" &&
"$ISOLATED/venv/bin/python" -I -m pip install "$DIST_DIR"/*.whl &&
(
    cd "$ISOLATED" &&
    "$ISOLATED/venv/bin/python" -I "$RELEASE_DIR/source/release_tools/check_release.py" \
        --project-root "$RELEASE_DIR/source" --installed
)
```

Repeat applicable tests on both supported test-matrix Python versions.
Verify the actual build and installed CLI, rather than substituting local
editable installation results. Retain this specific verified distribution
pair. If you change source or version, build and validate a new candidate.

## 3. Choose the distribution route

**Option A — GitHub release only (recommended first).** Publish a reviewed
source tag and the verified wheel and source distribution as release assets.
A user can install the wheel with pip directly after downloading it, without
a PyPI publication.

**Option B — TestPyPI, then PyPI.** Publish the verified distributions to a
separate testing index first, verify the uploaded bytes and installed package,
and then decide if the real package index publication is appropriate.

Neither option requires working Microsoft credentials. Do not describe live
Microsoft testing as completed.

### A. Create a GitHub release manually

Only after reviewing the exact source commit, permissions, repository
visibility, licensing and release gates, decide to publish the tag.

Check the tag does not already exist in your local or remote repository.
If it exists, stop and inspect it; do not force-update or reuse it for a
different commit. For a new release, the owner may run:

```bash
git tag -a "v$VERSION" "$RELEASE_COMMIT" -m "ExcelTrust $VERSION initial release"
git show --no-patch "v$VERSION"
```

Check that this identifies the candidate's commit. Only then, with the
intention to share the reviewed commit on the existing remote:

```bash
git push origin "refs/tags/v$VERSION"
```

This shares code reachable from the tag; do not do it before privacy review.
The repository owner can instead create the tag using the GitHub release
editor, selecting the exact reviewed target.

In the repository's Releases section, create a draft release, select the
tag, title it `ExcelTrust v0.1.0 — Initial experimental release` (adjust
the version if needed), and paste the reviewed [release notes](releases/v0.1.0.md).
When pasting into the release editor, replace repository-relative links with
links to the corresponding files at the reviewed tag.
Add only the verified wheel, source distribution and SHA256SUMS from the
candidate's dist directory. Review the release and mark it as a pre-release
if using GitHub's experimental release designation. Use the publish button
only when you are ready for the release to be visible to its audience.

GitHub guidance:
https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository

### B. Optional public package-index distribution

An online upload is a publishing action, not just a test command. Even
TestPyPI is publicly accessible. Do not upload non-public work or credentials.
Use an account you control, enable the required account protections, and
verify that the normalized distribution name is available or that you own
the target project. TestPyPI and PyPI are separate services. An absent project
page does not guarantee that a name can be registered. If a name is unavailable,
choose a new distribution name deliberately and update/retest metadata,
documentation and release validation (the current verifier expects exceltrust).

Follow the official guide:
https://packaging.python.org/en/latest/tutorials/packaging-projects/
https://packaging.python.org/en/latest/guides/using-testpypi/

Check that the terminal variables still identify the verified candidate.
Verify hashes again:

```bash
(cd "$DIST_DIR" && sha256sum -c SHA256SUMS)
```

For TestPyPI, create a TestPyPI account and API token using its official
account settings. Only when explicitly ready to upload:

```bash
python -m twine upload --repository-url https://test.pypi.org/legacy/ \
    --username __token__ "$DIST_DIR"/*.whl "$DIST_DIR"/*.tar.gz
```

Enter the token privately at the authentication prompt. Never paste it in
chat, source code, shell commands, shell history or public logs. Use the
narrowest scope available, and revoke temporary tokens after use.

Download only your exact version's wheel from TestPyPI without fetching its
dependencies there. Compare the downloaded artifact with the local candidate
before installing it:

```bash
TEST_DOWNLOAD="$(mktemp -d)" &&
python -m pip download --no-deps --only-binary=:all: \
    --index-url https://test.pypi.org/simple/ \
    --dest "$TEST_DOWNLOAD" "exceltrust==$VERSION" &&
cmp "$DIST_DIR"/*.whl "$TEST_DOWNLOAD"/*.whl
```

Stop if the file differs or the requested version is not available under
your ownership. Do not use a combined TestPyPI/PyPI extra-index resolver for
this exercise. Install the compared wheel by local path in a fresh venv
using the normal trusted dependency index, then repeat the isolated check:

```bash
TEST_VENV="$(mktemp -d)" &&
python -m venv "$TEST_VENV/venv" &&
"$TEST_VENV/venv/bin/python" -I -m pip install "$TEST_DOWNLOAD"/*.whl &&
(
    cd "$TEST_VENV" &&
    "$TEST_VENV/venv/bin/python" -I "$RELEASE_DIR/source/release_tools/check_release.py" \
      --project-root "$RELEASE_DIR/source" --installed
)
```

If and only if all applicable checks pass, licensing and privacy are reviewed,
the name is owned/available on real PyPI, and the owner decides to publish,
use a real PyPI token (not the TestPyPI token):

```bash
(cd "$DIST_DIR" && sha256sum -c SHA256SUMS) &&
python -m twine upload --repository-url https://upload.pypi.org/legacy/ \
    --username __token__ "$DIST_DIR"/*.whl "$DIST_DIR"/*.tar.gz
```

Verify the official project page and version. Repeat the exact-version wheel
download and byte comparison using `https://pypi.org/simple/` in place of
the TestPyPI index, then repeat the isolated installation. Only after that
verification may the documentation and announcements state that the package
is available from PyPI:

```bash
python -m pip install exceltrust==0.1.0
exceltrust info
```

Adjust the version if the release version changes. Do not advise users to
install an unverified project with the same name. If publication fails or is
partial, inspect the index record before retrying. PyPI does not allow a
published distribution filename to be reused; never overwrite or hide a
failed upload using skip-existing. Resolve conflicts and use a new version
when needed.

PyPI troubleshooting:
https://docs.pypi.org/publishing/troubleshooting/

## 4. Post-release verification and maintenance

Record the actual source commit, tag, version, distribution SHA-256 hashes,
test and security results, installation and repository/index URLs. Keep
non-public evidence separate. Update announcements only with confirmed
facts. Prefer an explicit experimental release with limitations to an
unsupported claim of production readiness.

Collect feedback using fictional reproductions, triage issues, document
fixes in the changelog and release a new version rather than changing the
contents of an existing package or force-moving a public tag. Revisit the
actual Microsoft test-tenant gate before announcing cloud production
readiness. A later Cloud UAT or maintenance release is valuable work,
not a failure of the initial local release.
