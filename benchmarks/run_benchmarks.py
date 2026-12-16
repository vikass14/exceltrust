"""Execute reproducible ExcelTrust performance benchmarks."""

import argparse
import json
import random

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pandas as pd

from benchmarks.runner import BenchmarkRunner

from benchmarks.analysis import (
    summarise_results,
    compare_pipeline_overhead,
    generate_charts,
)

from exceltrust.reporting.common import (
    normalise_value,
)

from exceltrust.governance.checksum import (
    sha256_file,
)


PROFILES = {

    "quick": [

        ("small", 1000, 10),

        ("medium", 5000, 20),
    ],

    "standard": [

        ("small", 1000, 10),

        ("medium", 5000, 20),

        ("large", 10000, 20),

        ("very_large", 25000, 20),

        ("extra_large", 50000, 20),
    ],

    "stress": [

        ("small", 1000, 10),

        ("medium", 5000, 20),

        ("large", 10000, 20),

        ("very_large", 25000, 20),

        ("extra_large", 50000, 20),

        ("stress", 75000, 20),
    ],
}


def parse_arguments():

    parser = argparse.ArgumentParser(
        description="ExcelTrust performance benchmarks"
    )

    parser.add_argument(
        "--profile",
        choices=PROFILES.keys(),
        default="quick",
    )

    parser.add_argument(
        "--repeats",
        type=int,
        default=3,
    )

    parser.add_argument(
        "--mode",
        choices=[
            "engine",
            "pipeline",
            "both",
        ],
        default="both",
    )

    parser.add_argument(
        "--seed",
        type=int,
        default=42,
    )

    args = parser.parse_args()

    if args.repeats < 1:

        parser.error(
            "--repeats must be positive."
        )

    return args


def write_json(path, payload):

    with path.open(
        "x",
        encoding="utf-8",
    ) as file:

        json.dump(
            normalise_value(payload),
            file,
            indent=2,
            allow_nan=False,
        )


def main():

    args = parse_arguments()

    timestamp = datetime.now(
        timezone.utc
    ).strftime(
        "%Y%m%d_%H%M%S"
    )

    root = (
        Path("outputs")
        / "benchmarks"
        / (
            f"{timestamp}_"
            f"{uuid4().hex[:8]}"
        )
    )

    runner = BenchmarkRunner(
        output_directory=root,
        seed=args.seed,
    )

    environment = runner.environment()

    environment["profile"] = args.profile

    environment["repeats"] = args.repeats

    environment["mode"] = args.mode

    write_json(
        root / "environment.json",
        environment,
    )

    modes = (
        ["engine", "pipeline"]
        if args.mode == "both"
        else [args.mode]
    )

    results = []

    # Seeded randomness is intentional for reproducible benchmarks.
# This generator is not used for cryptographic operations.
    rng = random.Random(args.seed)  # nosec B311

    print("\nEXCELTRUST BENCHMARKING")
    print("=" * 70)

    print("Profile:", args.profile)
    print("Repetitions:", args.repeats)
    print("Modes:", ", ".join(modes))
    print("Output:", root)

    for name, rows, columns in PROFILES[
        args.profile
    ]:

        print(
            f"\nCreating dataset: {name}"
        )

        source = runner.create_dataset(
            name,
            rows,
            columns,
        )

        schedule = [
            (mode, repetition)
            for repetition in range(
                1,
                args.repeats + 1,
            )
            for mode in modes
        ]

        rng.shuffle(schedule)

        for mode, repetition in schedule:

            print(
                f"Running {name} | "
                f"{mode} | "
                f"repeat {repetition}",
                flush=True,
            )

            result = runner.benchmark(
                source=source,
                dataset=name,
                rows=rows,
                columns=columns,
                mode=mode,
                repetition=repetition,
            )

            results.append(result)

            # Persist each result immediately.

            pd.DataFrame(results).to_csv(
                root / "benchmark_results.csv",
                index=False,
            )

            duration = result.get(
                "duration_seconds",
                0,
            )

            print(
                f"  {result['status']} | "
                f"{duration:.3f} seconds"
            )

            if result["error_type"]:

                print(
                    "  Error:",
                    result["error_type"],
                )

    raw = pd.DataFrame(results)

    summary = summarise_results(raw)

    overhead = compare_pipeline_overhead(
        summary
    )

    summary.to_csv(
        root / "benchmark_summary.csv",
        index=False,
    )

    overhead.to_csv(
        root / "pipeline_overhead.csv",
        index=False,
    )

    with pd.ExcelWriter(
        root / "benchmark_report.xlsx",
        engine="openpyxl",
    ) as writer:

        raw.to_excel(
            writer,
            sheet_name="Raw Results",
            index=False,
        )

        summary.to_excel(
            writer,
            sheet_name="Summary",
            index=False,
        )

        overhead.to_excel(
            writer,
            sheet_name="Pipeline Overhead",
            index=False,
        )

        pd.DataFrame([
            {
                "parameter": key,
                "value": value,
            }
            for key, value in environment.items()
        ]).to_excel(
            writer,
            sheet_name="Environment",
            index=False,
        )

    write_json(
        root / "benchmark_results.json",
        results,
    )

    charts = generate_charts(
        summary,
        root / "charts",
    )

    report_paths = [

        root / "environment.json",

        root / "benchmark_results.csv",

        root / "benchmark_summary.csv",

        root / "pipeline_overhead.csv",

        root / "benchmark_report.xlsx",

        root / "benchmark_results.json",

        *charts,
    ]

    manifest = {

        "profile": args.profile,

        "total_runs": len(results),

        "successful_runs": sum(
            item["status"] == "success"
            for item in results
        ),

        "failed_runs": sum(
            item["status"] != "success"
            for item in results
        ),

        "files": [
            {
                "path": path.relative_to(
                    root
                ).as_posix(),

                "size_bytes": (
                    path.stat().st_size
                ),

                "sha256": sha256_file(path),
            }
            for path in report_paths
        ],
    }

    write_json(
        root / "benchmark_manifest.json",
        manifest,
    )

    print("\nBENCHMARK SUMMARY")
    print("=" * 70)

    print(
        summary[
            [
                "dataset",
                "mode",
                "successful_runs",
                "failed_runs",
                "duration_seconds_median",
                "success_rate_pct",
            ]
        ].to_string(index=False)
    )

    print("\nTotal runs:", manifest["total_runs"])

    print(
        "Successful:",
        manifest["successful_runs"],
    )

    print(
        "Failed:",
        manifest["failed_runs"],
    )

    print("\nResults directory:")
    print(root)

    if manifest["failed_runs"]:

        raise SystemExit(2)


if __name__ == "__main__":

    main()
