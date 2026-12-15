"""Benchmark ExcelTrust engines and complete pipelines."""

import gc
import platform
import sys

from pathlib import Path
from importlib.metadata import version

import psutil

from exceltrust.config import PipelineConfig
from exceltrust.pipeline import ExcelTrustPipeline

from exceltrust.engines.openpyxl_engine import (
    OpenPyXLEngine,
)

from exceltrust.governance.checksum import (
    sha256_file,
)

from exceltrust.validation.data_loss import (
    DataLossValidator,
)

from exceltrust.models import ValidationStatus

from synthetic_data.generator import (
    SyntheticWorkbookGenerator,
)

from benchmarks.metrics import (
    PerformanceTracker,
    calculate_throughput,
)


class BenchmarkRunner:

    def __init__(
        self,
        output_directory: str | Path,
        seed: int = 42,
    ):

        self.root = Path(output_directory)

        self.root.mkdir(
            parents=True,
            exist_ok=False,
        )

        self.generator = SyntheticWorkbookGenerator(
            seed=seed
        )

        self.tracker = PerformanceTracker()

        self.seed = seed

    def environment(self):

        return {
            "python_version": sys.version,
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_cpu_count": psutil.cpu_count(),
            "physical_cpu_count": psutil.cpu_count(
                logical=False
            ),
            "system_memory_mb": (
                psutil.virtual_memory().total
                / (1024 ** 2)
            ),
            "exceltrust_version": version(
                "exceltrust"
            ),
            "openpyxl_version": version(
                "openpyxl"
            ),
            "pandas_version": version(
                "pandas"
            ),
            "psutil_version": version(
                "psutil"
            ),
            "random_seed": self.seed,
            "sampling_interval_seconds": (
                self.tracker.sampling_interval
            ),
        }

    def create_dataset(
        self,
        name: str,
        rows: int,
        columns: int,
    ):

        source_directory = (
            self.root
            / "datasets"
            / name
        )

        source_directory.mkdir(
            parents=True,
            exist_ok=False,
        )

        source = (
            source_directory
            / f"{name}.xlsx"
        )

        self.generator.generate_large_workbook(
            output_path=source,
            n_rows=rows,
            n_columns=columns,
        )

        return source

    def run_engine(
        self,
        source: Path,
        destination: Path,
    ):

        OpenPyXLEngine().convert_values_only(
            source,
            destination,
            allow_cached_values=False,
        )

        return destination

    def run_pipeline(
        self,
        source: Path,
        output_directory: Path,
    ):

        config = PipelineConfig.model_validate({

            "source": {
                "type": "local",
                "local_path": str(source.parent),
                "extensions": [".xlsx"],
                "recursive": False,
            },

            "destination": {
                "type": "local",
                "local_path": str(
                    output_directory
                ),
                "folder_prefix": "BENCHMARK",
                "overwrite": False,
            },

            "processing": {
                "engine": "openpyxl",
                "values_only": True,
                "recalculate_formulas": False,
                "allow_cached_formula_values": True,
                "max_workers": 1,
            },

            "orchestration": {
                "failure_policy": "stop",
            },

            "reporting": {
                "formats": [
                    "excel",
                    "csv",
                    "json",
                    "html",
                ],
            },
        })

        summary = ExcelTrustPipeline(
            config
        ).run()

        if summary["published_files"] != 1:

            raise RuntimeError(
                "Pipeline did not publish one workbook."
            )

        if summary.get(
            "reporting", {}
        ).get("status") != "success":

            raise RuntimeError(
                "Pipeline reporting failed."
            )

        result = next(
            item
            for item in summary["results"]
            if item["status"] == "published"
        )

        destination = (
            Path(summary["output_directory"])
            / "values_only"
            / result["destination_file"]
        )

        return destination

    def benchmark(
        self,
        source: Path,
        dataset: str,
        rows: int,
        columns: int,
        mode: str,
        repetition: int,
    ):

        if mode not in {
            "engine",
            "pipeline",
        }:

            raise ValueError(
                "Unsupported benchmark mode."
            )

        run_directory = (
            self.root
            / "runs"
            / dataset
            / mode
            / f"repeat_{repetition}"
        )

        run_directory.mkdir(
            parents=True,
            exist_ok=False,
        )

        original_checksum = sha256_file(
            source
        )

        result = {

            "dataset": dataset,

            "mode": mode,

            "repetition": repetition,

            "rows": rows,

            "columns": columns,

            "cells": rows * columns,

            "input_size_bytes": (
                source.stat().st_size
            ),

            "output_size_bytes": None,

            "source_checksum": original_checksum,

            "destination_checksum": None,

            "source_unchanged": False,

            "data_preserved": False,

            "rows_per_second": None,

            "cells_per_second": None,

            "error_type": None,

            "status": "failed",
        }

        gc.collect()

        metrics = None

        try:

            with self.tracker.measure() as metrics:

                if mode == "engine":

                    destination = self.run_engine(
                        source,
                        run_directory
                        / "converted.xlsx",
                    )

                else:

                    destination = self.run_pipeline(
                        source,
                        run_directory / "outputs",
                    )

            # Independent verification is deliberately
            # outside the measured processing interval.

            result["source_unchanged"] = (
                sha256_file(source)
                == original_checksum
            )

            result["destination_checksum"] = (
                sha256_file(destination)
            )

            result["output_size_bytes"] = (
                destination.stat().st_size
            )

            validations = (
                DataLossValidator()
                .compare_workbooks(
                    source,
                    destination,
                )
            )

            result["data_preserved"] = (
                bool(validations)
                and all(
                    item.status
                    == ValidationStatus.PASSED
                    for item in validations
                )
            )

            if not result["source_unchanged"]:

                raise RuntimeError(
                    "Source checksum changed."
                )

            if not result["data_preserved"]:

                raise RuntimeError(
                    "Data preservation check failed."
                )

            result["status"] = "success"

        except Exception as exc:

            result["error_type"] = (
                type(exc).__name__
            )

            result["source_unchanged"] = (
                sha256_file(source)
                == original_checksum
            )

        if metrics is not None:

            measured = metrics.to_dict()

            measured.pop("status", None)

            result.update(measured)

            if result["status"] == "success":

                result["rows_per_second"] = (
                    calculate_throughput(
                        rows,
                        metrics.duration_seconds,
                    )
                )

                result["cells_per_second"] = (
                    calculate_throughput(
                        rows * columns,
                        metrics.duration_seconds,
                    )
                )

        return result
