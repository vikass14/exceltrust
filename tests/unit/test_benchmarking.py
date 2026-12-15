"""Tests for the benchmarking framework."""

import time

import pandas as pd
import pytest

from benchmarks.metrics import (
    PerformanceTracker,
    calculate_throughput,
)

from benchmarks.analysis import (
    summarise_results,
    compare_pipeline_overhead,
    generate_charts,
)

from benchmarks.runner import BenchmarkRunner


@pytest.fixture
def benchmark_data():

    return pd.DataFrame([

        {
            "dataset": "small",
            "mode": "engine",
            "rows": 1000,
            "columns": 10,
            "cells": 10000,
            "status": "success",
            "duration_seconds": 2.0,
            "peak_memory_mb": 100.0,
        },

        {
            "dataset": "small",
            "mode": "engine",
            "rows": 1000,
            "columns": 10,
            "cells": 10000,
            "status": "success",
            "duration_seconds": 4.0,
            "peak_memory_mb": 120.0,
        },

        {
            "dataset": "small",
            "mode": "pipeline",
            "rows": 1000,
            "columns": 10,
            "cells": 10000,
            "status": "success",
            "duration_seconds": 6.0,
            "peak_memory_mb": 150.0,
        },
    ])


def test_throughput():

    assert calculate_throughput(
        1000,
        2,
    ) == 500


def test_zero_duration():

    assert calculate_throughput(
        1000,
        0,
    ) == 0


def test_negative_count():

    with pytest.raises(ValueError):

        calculate_throughput(-1, 2)


def test_negative_duration():

    with pytest.raises(ValueError):

        calculate_throughput(100, -2)


def test_invalid_sampling_interval():

    with pytest.raises(ValueError):

        PerformanceTracker(
            sampling_interval=0
        )


def test_performance_tracker():

    tracker = PerformanceTracker()

    with tracker.measure() as metrics:

        time.sleep(0.05)

    assert metrics.status == "success"

    assert metrics.duration_seconds > 0

    assert metrics.cpu_seconds >= 0

    assert metrics.peak_memory_mb >= (
        metrics.memory_start_mb
    )


def test_performance_tracker_failure():

    tracker = PerformanceTracker()

    with pytest.raises(RuntimeError):

        with tracker.measure() as metrics:

            raise RuntimeError("Test failure")

    assert metrics.status == "failed"

    assert metrics.duration_seconds >= 0


def test_benchmark_summary(benchmark_data):

    summary = summarise_results(
        benchmark_data
    )

    engine = summary[
        summary["mode"] == "engine"
    ].iloc[0]

    assert engine["total_runs"] == 2

    assert engine["successful_runs"] == 2

    assert engine[
        "duration_seconds_median"
    ] == 3.0


def test_pipeline_overhead(benchmark_data):

    summary = summarise_results(
        benchmark_data
    )

    comparison = compare_pipeline_overhead(
        summary
    )

    assert comparison.iloc[0][
        "pipeline_engine_ratio"
    ] == 2.0

    assert comparison.iloc[0][
        "overhead_pct"
    ] == 100.0


def test_failed_runs_excluded_from_median(
    benchmark_data,
):

    failed = benchmark_data.iloc[0].copy()

    failed["status"] = "failed"

    failed["duration_seconds"] = 1000

    data = pd.concat(
        [
            benchmark_data,
            failed.to_frame().T,
        ],
        ignore_index=True,
    )

    summary = summarise_results(data)

    engine = summary[
        summary["mode"] == "engine"
    ].iloc[0]

    assert engine["failed_runs"] == 1

    assert engine[
        "duration_seconds_median"
    ] == 3.0


def test_chart_generation(
    tmp_path,
    benchmark_data,
):

    summary = summarise_results(
        benchmark_data
    )

    charts = generate_charts(
        summary,
        tmp_path / "charts",
    )

    assert len(charts) > 0

    assert all(
        path.is_file()
        for path in charts
    )


def test_dataset_generation(tmp_path):

    runner = BenchmarkRunner(
        tmp_path / "benchmark"
    )

    source = runner.create_dataset(
        "tiny",
        rows=10,
        columns=5,
    )

    assert source.is_file()


def test_engine_benchmark(tmp_path):

    runner = BenchmarkRunner(
        tmp_path / "benchmark"
    )

    source = runner.create_dataset(
        "tiny",
        rows=10,
        columns=5,
    )

    result = runner.benchmark(
        source=source,
        dataset="tiny",
        rows=10,
        columns=5,
        mode="engine",
        repetition=1,
    )

    assert result["status"] == "success"

    assert result["source_unchanged"]

    assert result["data_preserved"]

    assert result["cells"] == 50


def test_pipeline_benchmark(tmp_path):

    runner = BenchmarkRunner(
        tmp_path / "benchmark"
    )

    source = runner.create_dataset(
        "tiny",
        rows=10,
        columns=5,
    )

    result = runner.benchmark(
        source=source,
        dataset="tiny",
        rows=10,
        columns=5,
        mode="pipeline",
        repetition=1,
    )

    assert result["status"] == "success", result

    assert result["source_unchanged"]

    assert result["data_preserved"]
