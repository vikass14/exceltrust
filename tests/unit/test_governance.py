"""Tests for ExcelTrust governance utilities."""

import json

import pytest

from exceltrust.exceptions import (
    SecurityError,
    ProvenanceError,
    LineageError,
    RetentionError,
)

from exceltrust.governance.security import (
    redact_sensitive,
    redact_text,
    validate_filename,
    safe_join,
    assert_no_overwrite,
)

from exceltrust.governance.provenance import (
    collect_software_versions,
    create_provenance,
    provenance_hash,
    save_provenance,
    verify_provenance,
    verify_provenance_assets,
)

from exceltrust.governance.lineage import LineageTracker

from exceltrust.governance.retention import (
    TemporaryWorkspace,
)

from exceltrust.governance.checksum import sha256_file

from exceltrust.models import (
    FileMetadata,
    SourceType,
    EngineType,
    ProcessingResult,
)


# ============================================================
# SECURITY TESTS
# ============================================================


def test_sensitive_key_redaction():

    result = redact_sensitive(
        {
            "client_secret": "synthetic-secret",
            "status": "success",
        }
    )

    assert result["client_secret"] == "[REDACTED]"
    assert result["status"] == "success"


def test_nested_redaction():

    result = redact_sensitive(
        {
            "authentication": {
                "access_token": "synthetic-token"
            }
        }
    )

    assert (
        result["authentication"]["access_token"]
        == "[REDACTED]"
    )


def test_camelcase_redaction():

    result = redact_sensitive(
        {"accessToken": "synthetic-token"}
    )

    assert result["accessToken"] == "[REDACTED]"


def test_email_redaction():

    assert (
        "test@example.com"
        not in redact_text("Email: test@example.com")
    )


def test_bearer_redaction():

    assert (
        "synthetic-token"
        not in redact_text("Bearer synthetic-token")
    )


def test_url_redaction():

    assert (
        "example.com"
        not in redact_text(
            "https://example.com/file?sig=synthetic"
        )
    )


def test_valid_filename():

    assert (
        validate_filename("workbook.xlsx")
        == "workbook.xlsx"
    )


@pytest.mark.parametrize(
    "filename",
    [
        "../workbook.xlsx",
        "/workbook.xlsx",
        "folder\\workbook.xlsx",
        "",
        "..",
        "CON.xlsx",
        "workbook.xlsx.",
        "file?.xlsx",
    ],
)
def test_unsafe_filename(filename):

    with pytest.raises(SecurityError):
        validate_filename(filename)


def test_safe_join(tmp_path):

    result = safe_join(
        tmp_path,
        "workbook.xlsx",
    )

    assert result.parent == tmp_path.resolve()


def test_overwrite_rejected(tmp_path):

    path = tmp_path / "existing.xlsx"
    path.touch()

    with pytest.raises(SecurityError):
        assert_no_overwrite(path)


def test_symlink_destination_rejected(tmp_path):

    target = tmp_path / "target.xlsx"
    target.touch()

    link = tmp_path / "link.xlsx"
    link.symlink_to(target)

    with pytest.raises(SecurityError):
        safe_join(tmp_path, "link.xlsx")


# ============================================================
# PROVENANCE TESTS
# ============================================================


@pytest.fixture
def processing_result(tmp_path):

    source_path = tmp_path / "original.xlsx"
    output_path = tmp_path / "output.xlsx"

    source_path.write_bytes(b"original content")
    output_path.write_bytes(b"processed content")

    source = FileMetadata(
        name=source_path.name,
        extension=".xlsx",
        size_bytes=source_path.stat().st_size,
        source_type=SourceType.LOCAL,
        local_path=source_path,
        sha256=sha256_file(source_path),
    )

    destination = FileMetadata(
        name=output_path.name,
        extension=".xlsx",
        size_bytes=output_path.stat().st_size,
        source_type=SourceType.LOCAL,
        local_path=output_path,
        sha256=sha256_file(output_path),
    )

    return ProcessingResult(
        run_id="test-run",
        source=source,
        destination=destination,
        engine=EngineType.OPENPYXL,
    )


def test_software_versions():

    versions = collect_software_versions()

    assert "python" in versions
    assert "openpyxl" in versions


def test_create_provenance(processing_result):

    record = create_provenance(processing_result)

    assert record.run_id == "test-run"
    assert record.engine == EngineType.OPENPYXL
    assert record.source.sha256


def test_missing_engine(processing_result):

    processing_result.engine = None

    with pytest.raises(ProvenanceError):
        create_provenance(processing_result)


def test_provenance_hash(processing_result):

    record = create_provenance(processing_result)

    assert len(provenance_hash(record)) == 64


def test_save_provenance(
    processing_result,
    tmp_path,
):

    record = create_provenance(processing_result)

    path = save_provenance(
        record,
        tmp_path / "provenance.json",
    )

    assert path.exists()
    assert verify_provenance(path)


def test_provenance_paths_minimised(
    processing_result,
    tmp_path,
):

    record = create_provenance(processing_result)

    path = save_provenance(
        record,
        tmp_path / "provenance.json",
    )

    payload = json.loads(path.read_text())

    assert (
        "local_path"
        not in payload["provenance"]["source"]
    )


def test_provenance_tampering(
    processing_result,
    tmp_path,
):

    record = create_provenance(processing_result)

    path = save_provenance(
        record,
        tmp_path / "provenance.json",
    )

    payload = json.loads(path.read_text())

    payload["provenance"]["run_id"] = "modified"

    path.write_text(json.dumps(payload))

    assert not verify_provenance(path)


def test_verify_assets(processing_result):

    record = create_provenance(processing_result)

    results = verify_provenance_assets(
        record,
        processing_result.source.local_path,
        processing_result.destination.local_path,
    )

    assert results["source"]
    assert results["destination"]


def test_modified_asset(processing_result):

    record = create_provenance(processing_result)

    processing_result.source.local_path.write_bytes(
        b"modified"
    )

    results = verify_provenance_assets(
        record,
        processing_result.source.local_path,
        processing_result.destination.local_path,
    )

    assert not results["source"]
    assert results["destination"]


# ============================================================
# LINEAGE TESTS
# ============================================================


@pytest.fixture
def tracker():

    return LineageTracker("test-run")


def test_file_lineage(tracker):

    record = tracker.add_file("source", "output")

    assert record.source_file_id == "source"
    assert record.destination_file_id == "output"


def test_sheet_lineage(tracker):

    record = tracker.add_sheet(
        "source",
        "output",
        "Original Sheet",
        "Processed Sheet",
    )

    assert record.destination_sheet == "Processed Sheet"


def test_column_lineage(tracker):

    record = tracker.add_column(
        "source",
        "output",
        "Sheet1",
        "Sheet1",
        "C",
        "D",
    )

    assert record.source_column == "C"
    assert record.destination_column == "D"


def test_duplicate_lineage(tracker):

    tracker.add_file("source", "output")

    with pytest.raises(LineageError):
        tracker.add_file("source", "output")


def test_self_lineage_rejected(tracker):

    with pytest.raises(LineageError):
        tracker.add_file("source", "source")


def test_upstream_lineage(tracker):

    tracker.add_file("source", "output")

    assert len(tracker.upstream("output")) == 1


def test_downstream_lineage(tracker):

    tracker.add_file("source", "output")

    assert len(tracker.downstream("source")) == 1


def test_lineage_summary(tracker):

    tracker.add_file("source", "output")

    tracker.add_sheet(
        "source",
        "output",
        "Sheet1",
        "Sheet1",
    )

    tracker.add_column(
        "source",
        "output",
        "Sheet1",
        "Sheet1",
        "A",
        "A",
    )

    summary = tracker.summary()

    assert summary["total_relationships"] == 3
    assert summary["file_relationships"] == 1
    assert summary["sheet_relationships"] == 1
    assert summary["column_relationships"] == 1


def test_export_graph(tracker):

    tracker.add_file("source", "output")

    graph = tracker.export_graph()

    assert len(graph["nodes"]) == 2
    assert len(graph["edges"]) == 1


def test_save_lineage(tracker, tmp_path):

    tracker.add_file("source", "output")

    path = tracker.save(
        tmp_path / "lineage.json"
    )

    assert path.exists()

    payload = json.loads(path.read_text())

    assert len(payload["sha256"]) == 64


# ============================================================
# RETENTION TESTS
# ============================================================


def test_workspace_creation(tmp_path):

    with TemporaryWorkspace(
        tmp_path,
        "test-run",
    ) as workspace:

        assert workspace.directory("downloads").exists()
        assert workspace.directory("staging").exists()
        assert workspace.directory("processed").exists()


def test_workspace_cleanup(tmp_path):

    with TemporaryWorkspace(
        tmp_path,
        "test-run",
    ) as workspace:

        path = workspace.path

        workspace.file_path(
            "downloads",
            "original.xlsx",
        ).write_bytes(b"synthetic")

    assert not path.exists()


def test_cleanup_on_failure(tmp_path):

    path = None

    with pytest.raises(RuntimeError):

        with TemporaryWorkspace(
            tmp_path,
            "test-run",
        ) as workspace:

            path = workspace.path

            raise RuntimeError("Synthetic failure")

    assert path is not None
    assert not path.exists()


def test_retain_on_failure(tmp_path):

    path = None

    with pytest.raises(RuntimeError):

        with TemporaryWorkspace(
            tmp_path,
            "test-run",
            retain_on_failure=True,
        ) as workspace:

            path = workspace.path

            raise RuntimeError("Synthetic failure")

    assert path is not None
    assert path.exists()


def test_invalid_workspace_directory(tmp_path):

    with TemporaryWorkspace(
        tmp_path,
        "test-run",
    ) as workspace:

        with pytest.raises(RetentionError):
            workspace.directory("unknown")


def test_inactive_workspace(tmp_path):

    workspace = TemporaryWorkspace(
        tmp_path,
        "test-run",
    )

    with pytest.raises(RetentionError):
        workspace.directory("downloads")


def test_workspace_does_not_remove_other_files(
    tmp_path,
):

    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_text("Keep this file")

    with TemporaryWorkspace(
        tmp_path,
        "test-run",
    ):
        pass

    assert unrelated.exists()


def test_unique_workspaces(tmp_path):

    with TemporaryWorkspace(
        tmp_path,
        "same-run",
    ) as first:

        with TemporaryWorkspace(
            tmp_path,
            "same-run",
        ) as second:

            assert first.path != second.path
