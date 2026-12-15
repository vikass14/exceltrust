"""Pipeline execution and resource monitoring."""

import time

from contextlib import contextmanager
from dataclasses import dataclass, asdict

import psutil
import pandas as pd


@dataclass
class StageMetric:

    stage: str
    duration_seconds: float
    cpu_seconds: float
    memory_before_mb: float
    memory_after_mb: float
    memory_change_mb: float
    status: str


class PerformanceMonitor:

    def __init__(self):

        self.process = psutil.Process()
        self.metrics: list[StageMetric] = []

    def memory_mb(self) -> float:

        return (
            self.process.memory_info().rss
            / 1024**2
        )

    def cpu_seconds(self) -> float:

        times = self.process.cpu_times()

        return times.user + times.system

    @contextmanager
    def measure(self, stage: str):

        start = time.perf_counter()
        cpu_before = self.cpu_seconds()
        memory_before = self.memory_mb()

        status = "success"

        try:

            yield

        except BaseException:

            status = "failed"
            raise

        finally:

            memory_after = self.memory_mb()

            self.metrics.append(
                StageMetric(
                    stage=stage,
                    duration_seconds=round(
                        time.perf_counter() - start,
                        6,
                    ),
                    cpu_seconds=round(
                        self.cpu_seconds() - cpu_before,
                        6,
                    ),
                    memory_before_mb=round(
                        memory_before, 4
                    ),
                    memory_after_mb=round(
                        memory_after, 4
                    ),
                    memory_change_mb=round(
                        memory_after - memory_before,
                        4,
                    ),
                    status=status,
                )
            )

    def to_dataframe(self) -> pd.DataFrame:

        return pd.DataFrame(
            [asdict(metric) for metric in self.metrics],
            columns=list(
                StageMetric.__dataclass_fields__
            ),
        )

    def summary(self) -> dict:

        return {
            "total_stages": len(self.metrics),
            "successful_stages": sum(
                metric.status == "success"
                for metric in self.metrics
            ),
            "failed_stages": sum(
                metric.status == "failed"
                for metric in self.metrics
            ),
            "total_stage_seconds": round(
                sum(
                    metric.duration_seconds
                    for metric in self.metrics
                ),
                6,
            ),
        }
