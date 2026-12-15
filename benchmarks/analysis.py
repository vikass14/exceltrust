"""Analyse ExcelTrust benchmark results."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pandas as pd


def summarise_results(
    results: pd.DataFrame,
) -> pd.DataFrame:

    required = {
        "dataset",
        "mode",
        "rows",
        "columns",
        "cells",
        "status",
    }

    if not required.issubset(
        results.columns
    ):

        raise ValueError(
            "Benchmark results are incomplete."
        )

    summaries = []

    grouped = results.groupby(
        [
            "dataset",
            "mode",
            "rows",
            "columns",
            "cells",
        ],
        sort=False,
    )

    for keys, group in grouped:

        dataset, mode, rows, columns, cells = keys

        successful = group[
            group["status"] == "success"
        ]

        record = {

            "dataset": dataset,

            "mode": mode,

            "rows": rows,

            "columns": columns,

            "cells": cells,

            "total_runs": len(group),

            "successful_runs": len(successful),

            "failed_runs": (
                len(group)
                - len(successful)
            ),

            "success_rate_pct": (
                len(successful)
                / len(group)
                * 100
            ),
        }

        metrics = [

            "duration_seconds",

            "cpu_seconds",

            "peak_memory_mb",

            "peak_memory_increase_mb",

            "rows_per_second",

            "cells_per_second",

            "input_size_bytes",

            "output_size_bytes",
        ]

        for metric in metrics:

            if metric not in successful.columns:

                record[
                    f"{metric}_median"
                ] = None

                continue

            values = pd.to_numeric(
                successful[metric],
                errors="coerce",
            )

            record[
                f"{metric}_median"
            ] = values.median()

        if "duration_seconds" in successful:

            duration = pd.to_numeric(
                successful["duration_seconds"],
                errors="coerce",
            )

            record["duration_seconds_min"] = (
                duration.min()
            )

            record["duration_seconds_max"] = (
                duration.max()
            )

            record["duration_seconds_sd"] = (
                duration.std()
            )

        summaries.append(record)

    return pd.DataFrame(
        summaries
    ).sort_values(
        ["cells", "mode"]
    ).reset_index(drop=True)


def compare_pipeline_overhead(
    summary: pd.DataFrame,
) -> pd.DataFrame:

    successful = summary[
        summary["successful_runs"] > 0
    ]

    comparison = successful.pivot(
        index=[
            "dataset",
            "rows",
            "columns",
            "cells",
        ],
        columns="mode",
        values="duration_seconds_median",
    ).reset_index()

    if not {
        "engine",
        "pipeline",
    }.issubset(comparison.columns):

        return pd.DataFrame()

    comparison = comparison.dropna(
        subset=["engine", "pipeline"]
    )

    comparison = comparison[
        comparison["engine"] > 0
    ].copy()

    comparison["additional_seconds"] = (
        comparison["pipeline"]
        - comparison["engine"]
    )

    comparison["pipeline_engine_ratio"] = (
        comparison["pipeline"]
        / comparison["engine"]
    )

    comparison["overhead_pct"] = (
        comparison["pipeline_engine_ratio"]
        - 1
    ) * 100

    return comparison.sort_values(
        "cells"
    ).reset_index(drop=True)


def generate_charts(
    summary: pd.DataFrame,
    output_directory: str | Path,
):

    root = Path(output_directory)

    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    charts = [

        (
            "duration_seconds_median",
            "Processing Time",
            "Median execution time (seconds)",
            "processing_time.png",
        ),

        (
            "peak_memory_mb_median",
            "Peak Memory Consumption",
            "Median sampled peak RSS (MiB)",
            "peak_memory.png",
        ),

        (
            "peak_memory_increase_mb_median",
            "Additional Memory Consumption",
            "Median sampled RSS increase (MiB)",
            "memory_increase.png",
        ),

        (
            "cells_per_second_median",
            "Processing Throughput",
            "Median cells per second",
            "throughput.png",
        ),

        (
            "cpu_seconds_median",
            "CPU Consumption",
            "Median CPU time (seconds)",
            "cpu_time.png",
        ),
    ]

    generated = []

    successful = summary[
        summary["successful_runs"] > 0
    ]

    if successful.empty:

        return generated

    for metric, title, ylabel, filename in charts:

        if metric not in successful.columns:

            continue

        fig, ax = plt.subplots(
            figsize=(9, 5)
        )

        for mode, group in successful.groupby(
            "mode"
        ):

            group = group.sort_values(
                "cells"
            )

            ax.plot(
                group["cells"],
                group[metric],
                marker="o",
                linewidth=2,
                label=mode.title(),
            )

        ax.set_title(
            f"ExcelTrust — {title}"
        )

        ax.set_xlabel(
            "Number of data cells"
        )

        ax.set_ylabel(ylabel)

        ax.ticklabel_format(
            style="plain",
            axis="x",
        )

        ax.grid(
            alpha=0.25
        )

        ax.legend()

        fig.tight_layout()

        path = root / filename

        fig.savefig(
            path,
            dpi=300,
            bbox_inches="tight",
        )

        plt.close(fig)

        generated.append(path)

    return generated
