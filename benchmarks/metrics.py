"""Performance measurement utilities for ExcelTrust."""

import os
import time
import threading

from dataclasses import dataclass, asdict
from contextlib import contextmanager

import psutil


@dataclass
class BenchmarkMetrics:

    duration_seconds: float = 0.0

    cpu_seconds: float = 0.0

    memory_start_mb: float = 0.0

    memory_end_mb: float = 0.0

    peak_memory_mb: float = 0.0

    peak_memory_increase_mb: float = 0.0

    status: str = "pending"

    def to_dict(self):

        return asdict(self)


class PerformanceTracker:

    def __init__(
        self,
        sampling_interval: float = 0.05,
    ):

        if sampling_interval <= 0:

            raise ValueError(
                "Sampling interval must be positive."
            )

        self.sampling_interval = sampling_interval

        self.process = psutil.Process(
            os.getpid()
        )

    def memory_mb(self):

        return (
            self.process.memory_info().rss
            / (1024 ** 2)
        )

    def cpu_seconds(self):

        times = self.process.cpu_times()

        return times.user + times.system

    @contextmanager
    def measure(self):

        metrics = BenchmarkMetrics(
            status="running"
        )

        metrics.memory_start_mb = (
            self.memory_mb()
        )

        samples = [
            metrics.memory_start_mb
        ]

        stop_event = threading.Event()

        def sample_memory():

            while not stop_event.wait(
                self.sampling_interval
            ):

                samples.append(
                    self.memory_mb()
                )

        sampler = threading.Thread(
            target=sample_memory,
            daemon=True,
        )

        start_time = time.perf_counter()

        start_cpu = self.cpu_seconds()

        sampler.start()

        try:

            yield metrics

            metrics.status = "success"

        except BaseException:

            metrics.status = "failed"

            raise

        finally:

            stop_event.set()

            sampler.join()

            metrics.duration_seconds = (
                time.perf_counter()
                - start_time
            )

            metrics.cpu_seconds = (
                self.cpu_seconds()
                - start_cpu
            )

            metrics.memory_end_mb = (
                self.memory_mb()
            )

            samples.append(
                metrics.memory_end_mb
            )

            metrics.peak_memory_mb = max(
                samples
            )

            metrics.peak_memory_increase_mb = max(
                0.0,
                metrics.peak_memory_mb
                - metrics.memory_start_mb,
            )


def calculate_throughput(
    count: int,
    duration_seconds: float,
) -> float:

    if count < 0:

        raise ValueError(
            "Count cannot be negative."
        )

    if duration_seconds < 0:

        raise ValueError(
            "Duration cannot be negative."
        )

    if duration_seconds == 0:

        return 0.0

    return count / duration_seconds
