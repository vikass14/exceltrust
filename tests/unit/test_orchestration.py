"""Tests for pipeline orchestration."""

import json

import pytest

from exceltrust.exceptions import CheckpointError

from exceltrust.governance.checksum import sha256_file

from exceltrust.orchestration.retry import (
    execute_with_retry,
)

from exceltrust.orchestration.checkpoint import (
    CheckpointStore,
)

from exceltrust.orchestration.recovery import (
    RecoveryManager,
)

from exceltrust.orchestration.monitoring import (
    PerformanceMonitor,
)


def test_retry_success():

    assert execute_with_retry(
        lambda: 25,
        (TimeoutError,),
    ) == 25


def test_retry_transient_failure():

    attempts = []

    def operation():

        attempts.append(1)

        if len(attempts) < 3:
            raise TimeoutError()

        return "success"

    result = execute_with_retry(
        operation,
        (TimeoutError,),
        max_retries=3,
        minimum_wait=0.001,
        maximum_wait=0.002,
        idempotent=True,
    )

    assert result == "success"
    assert len(attempts) == 3


def test_non_idempotent_operation_not_retried():

    attempts = []

    def operation():

        attempts.append(1)
        raise TimeoutError()

    with pytest.raises(TimeoutError):

        execute_with_retry(
            operation,
            (TimeoutError,),
            idempotent=False,
        )

    assert len(attempts) == 1


def test_permanent_failure_not_retried():

    attempts = []

    def operation():

        attempts.append(1)
        raise ValueError()

    with pytest.raises(ValueError):

        execute_with_retry(
            operation,
            (TimeoutError,),
            idempotent=True,
        )

    assert len(attempts) == 1


def test_checkpoint_creation(tmp_path):

    path = tmp_path / "checkpoint.json"

    store = CheckpointStore(
        path, "run-1", "config-1"
    )

    assert path.exists()
    assert store.summary()["pending"] == 0


def test_checkpoint_registration(tmp_path):

    store = CheckpointStore(
        tmp_path / "checkpoint.json",
        "run-1",
        "config-1",
    )

    store.register("file-1", "a" * 64)

    assert store.get("file-1")["status"] == "pending"


def test_checkpoint_transitions(tmp_path):

    store = CheckpointStore(
        tmp_path / "checkpoint.json",
        "run-1",
        "config-1",
    )

    store.register("file-1", "a" * 64)

    store.transition("file-1", "running")

    store.transition(
        "file-1", "validated", "b" * 64
    )

    store.transition(
        "file-1", "published", "b" * 64
    )

    assert store.summary()["published"] == 1


def test_invalid_transition(tmp_path):

    store = CheckpointStore(
        tmp_path / "checkpoint.json",
        "run-1",
        "config-1",
    )

    store.register("file-1", "a" * 64)

    with pytest.raises(CheckpointError):

        store.transition(
            "file-1", "published", "b" * 64
        )


def test_checkpoint_reload(tmp_path):

    path = tmp_path / "checkpoint.json"

    store = CheckpointStore(
        path, "run-1", "config-1"
    )

    store.register("file-1", "a" * 64)

    reopened = CheckpointStore(
        path, "run-1", "config-1"
    )

    assert reopened.get("file-1")["status"] == "pending"


def test_checkpoint_tampering(tmp_path):

    path = tmp_path / "checkpoint.json"

    store = CheckpointStore(
        path, "run-1", "config-1"
    )

    store.register("file-1", "a" * 64)

    envelope = json.loads(path.read_text())

    envelope["state"]["files"]["file-1"]["status"] = (
        "published"
    )

    path.write_text(json.dumps(envelope))

    with pytest.raises(CheckpointError):

        CheckpointStore(
            path, "run-1", "config-1"
        )


def test_checkpoint_configuration_change(tmp_path):

    path = tmp_path / "checkpoint.json"

    CheckpointStore(
        path, "run-1", "config-1"
    )

    with pytest.raises(CheckpointError):

        CheckpointStore(
            path, "run-1", "config-2"
        )


def test_publication_checksum_mismatch(tmp_path):

    store = CheckpointStore(
        tmp_path / "checkpoint.json",
        "run-1",
        "config-1",
    )

    store.register("file-1", "a" * 64)

    store.transition("file-1", "running")

    store.transition(
        "file-1", "validated", "b" * 64
    )

    with pytest.raises(CheckpointError):

        store.transition(
            "file-1", "published", "c" * 64
        )


def test_recovery_pending(tmp_path):

    source = tmp_path / "source.txt"

    source.write_text("synthetic data")

    record = {
        "status": "pending",
        "source_checksum": sha256_file(source),
    }

    decision = RecoveryManager().assess(
        record, source
    )

    assert decision.action == "process"


def test_recovery_source_changed(tmp_path):

    source = tmp_path / "source.txt"

    source.write_text("synthetic data")

    record = {
        "status": "pending",
        "source_checksum": sha256_file(source),
    }

    source.write_text("changed data")

    decision = RecoveryManager().assess(
        record, source
    )

    assert decision.action == "manual_review"


def test_recovery_verified_publication(tmp_path):

    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"

    source.write_text("synthetic data")
    destination.write_text("processed data")

    record = {
        "status": "published",
        "source_checksum": sha256_file(source),
        "destination_checksum": sha256_file(destination),
    }

    decision = RecoveryManager().assess(
        record, source, destination
    )

    assert decision.action == "skip"


def test_monitor_success():

    monitor = PerformanceMonitor()

    with monitor.measure("test"):
        sum(range(100))

    assert len(monitor.metrics) == 1
    assert monitor.metrics[0].status == "success"


def test_monitor_failure():

    monitor = PerformanceMonitor()

    with pytest.raises(ValueError):

        with monitor.measure("test"):
            raise ValueError()

    assert monitor.metrics[0].status == "failed"


def test_monitor_report():

    monitor = PerformanceMonitor()

    with monitor.measure("test"):
        pass

    report = monitor.to_dataframe()

    assert len(report) == 1
    assert "duration_seconds" in report.columns
