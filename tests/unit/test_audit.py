"""Tests for structured audit logging."""

import json

import pytest

from exceltrust.exceptions import AuditError
from exceltrust.governance.audit import (
    AuditTrail,
    GENESIS_HASH,
)
from exceltrust.models import Severity


@pytest.fixture
def audit(tmp_path):

    return AuditTrail(
        path=tmp_path / "audit.jsonl",
        run_id="test-run-001",
    )


def add_event(audit, message="Test event"):

    return audit.record(
        event_type="TEST_EVENT",
        component="unit_test",
        message=message,
    )


def test_audit_file_created(audit):

    assert audit.path.exists()


def test_record_event(audit):

    event = add_event(audit)

    assert event.event_id
    assert event.run_id == "test-run-001"
    assert len(event.event_hash) == 64


def test_genesis_hash(audit):

    event = add_event(audit)

    assert event.previous_hash == GENESIS_HASH


def test_hash_chain(audit):

    first = add_event(audit, "First")
    second = add_event(audit, "Second")

    assert second.previous_hash == first.event_hash

    assert audit.verify_chain()


def test_read_events(audit):

    add_event(audit, "First")
    add_event(audit, "Second")

    assert len(audit.read_events()) == 2


def test_modified_event_detected(audit):

    add_event(audit, "Original message")

    records = audit.path.read_text().splitlines()

    event = json.loads(records[0])
    event["message"] = "Modified message"

    audit.path.write_text(
        json.dumps(event) + "\n"
    )

    assert not audit.verify_chain()


def test_deleted_event_detected(audit):

    add_event(audit, "First")
    add_event(audit, "Second")
    add_event(audit, "Third")

    lines = audit.path.read_text().splitlines()

    audit.path.write_text(
        "\n".join([lines[0], lines[2]]) + "\n"
    )

    assert not audit.verify_chain()


def test_reordered_events_detected(audit):

    add_event(audit, "First")
    add_event(audit, "Second")

    lines = audit.path.read_text().splitlines()

    audit.path.write_text(
        "\n".join(reversed(lines)) + "\n"
    )

    assert not audit.verify_chain()


def test_truncated_tail_detected_with_anchor(audit):

    add_event(audit, "First")
    final = add_event(audit, "Second")

    lines = audit.path.read_text().splitlines()

    audit.path.write_text(lines[0] + "\n")

    assert not audit.verify_chain(
        expected_head=final.event_hash,
        expected_count=2,
    )


def test_resume_existing_audit(audit):

    first = add_event(audit)

    resumed = AuditTrail(
        path=audit.path,
        run_id=audit.run_id,
    )

    second = add_event(resumed)

    assert second.previous_hash == first.event_hash
    assert resumed.verify_chain()


def test_different_run_rejected(audit):

    add_event(audit)

    with pytest.raises(AuditError):

        AuditTrail(
            path=audit.path,
            run_id="different-run",
        )


def test_invalid_json_detected(audit):

    audit.path.write_text("invalid json\n")

    assert not audit.verify_chain()


def test_summary(audit):

    add_event(audit)

    audit.record(
        event_type="WARNING",
        component="test",
        message="Example warning",
        severity=Severity.WARNING,
    )

    audit.record(
        event_type="ERROR",
        component="test",
        message="Example error",
        severity=Severity.ERROR,
    )

    summary = audit.summary()

    assert summary["total_events"] == 3
    assert summary["warnings"] == 1
    assert summary["errors"] == 1
    assert summary["hash_chain_valid"]


def test_disabled_hash_chain(tmp_path):

    audit = AuditTrail(
        path=tmp_path / "plain.jsonl",
        run_id="plain-run",
        hash_chain=False,
    )

    event = add_event(audit)

    assert event.event_hash is None
    assert event.previous_hash is None
    assert audit.verify_chain()


def test_empty_audit_chain(audit):

    assert audit.verify_chain()

    assert audit.summary()["total_events"] == 0
