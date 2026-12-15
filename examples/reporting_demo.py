"""Generate reports from the latest pipeline demonstration."""

import json

from pathlib import Path
from uuid import uuid4

import pandas as pd

from exceltrust.reporting.manager import ReportingManager


def main():

    candidates = list(
        Path("outputs").glob(
            "PIPELINE_DEMO_*/run_summary.json"
        )
    )

    if not candidates:
        raise RuntimeError(
            "Run the Phase 10 pipeline demonstration first."
        )

    summary_path = max(
        candidates,
        key=lambda path: path.stat().st_mtime_ns,
    )

    with summary_path.open(
        encoding="utf-8"
    ) as file:

        summary = json.load(file)

    run_directory = summary_path.parent

    performance_path = (
        run_directory / "performance_metrics.csv"
    )

    performance = (
        pd.read_csv(performance_path)
        if performance_path.exists()
        else None
    )

    output_directory = (
        run_directory
        / f"reports_demo_{uuid4().hex[:8]}"
    )

    manifest = ReportingManager().generate(
        summary=summary,
        performance=performance,
        output_directory=output_directory,
    )

    print("\nEXCELTRUST REPORTING DEMONSTRATION")
    print("=" * 55)

    print("Run ID:", manifest["run_id"])

    print(
        "Reports generated:",
        manifest["total_reports"],
    )

    print("\nGENERATED REPORTS")
    print("-" * 55)

    for report in manifest["files"]:

        print(
            f"{report['path']:<40}"
            f"{report['size_bytes']:>10} bytes"
        )

    print("\nOutput directory:")
    print(output_directory)

    print("\nDashboard:")
    print(output_directory / "dashboard.html")

    print("\nIntegrity manifest:")
    print(output_directory / "report_manifest.json")


if __name__ == "__main__":

    main()
