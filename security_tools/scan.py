from __future__ import annotations

import json
# Required for executing security assessment tools.
import subprocess  # nosec B404
import sys

from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def utc_now() -> str:

    return datetime.now(timezone.utc).isoformat()


def run_command(
    name: str,
    command: list[str],
    output_directory: Path,
    timeout: int = 600,
) -> dict[str, Any]:

    started_at = utc_now()

    stdout = ""
    stderr = ""
    return_code = None
    error_type = None

    try:
        # Internal security-tool runner.
        # Production commands originate from build_commands().
        # Callers must provide trusted argument lists.
        # Shell execution is disabled.
        completed = subprocess.run(  # nosec B603
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
        )

        stdout = completed.stdout
        stderr = completed.stderr
        return_code = completed.returncode

    except subprocess.TimeoutExpired:

        error_type = "TimeoutExpired"

    except OSError as exc:

        error_type = type(exc).__name__

    stdout_path = output_directory / f"{name}_stdout.txt"
    stderr_path = output_directory / f"{name}_stderr.txt"

    stdout_path.write_text(
        stdout,
        encoding="utf-8",
    )

    stderr_path.write_text(
        stderr,
        encoding="utf-8",
    )

    return {
        "name": name,
        "started_at": started_at,
        "completed_at": utc_now(),
        "return_code": return_code,
        "status": (
            "passed"
            if return_code == 0 and error_type is None
            else "attention_required"
        ),
        "error_type": error_type,
        "stdout_file": stdout_path.name,
        "stderr_file": stderr_path.name,
    }


def build_commands(
    output_directory: Path,
) -> dict[str, list[str]]:

    return {
        "bandit": [
            sys.executable,
            "-m",
            "bandit",
            "-r",
            "src/exceltrust",
            "benchmarks",
            "security_tools",
            "-c",
            "security_tools/bandit.yaml",
            "-f",
            "json",
            "-o",
            str(output_directory / "bandit_report.json"),
        ],
        "dependency_audit": [
            sys.executable,
            "-m",
            "pip_audit",
            "--format",
            "json",
            "--output",
            str(
                output_directory
                / "dependency_audit.json"
            ),
        ],
        "dependency_consistency": [
            sys.executable,
            "-m",
            "pip",
            "check",
        ],
    }


def main() -> int:

    run_id = uuid4().hex

    timestamp = datetime.now(
        timezone.utc
    ).strftime("%Y%m%d_%H%M%S")

    output_directory = (
        PROJECT_ROOT
        / "outputs"
        / "security"
        / f"{timestamp}_{run_id[:8]}"
    )

    output_directory.mkdir(
        parents=True,
        exist_ok=False,
        mode=0o700,
    )

    started_at = utc_now()

    results = []

    commands = build_commands(output_directory)

    for name, command in commands.items():

        print(f"Running: {name}")

        result = run_command(
            name=name,
            command=command,
            output_directory=output_directory,
        )

        results.append(result)

        print(
            f"{name}: "
            f"{result['status']}"
        )

    passed = sum(
        item["status"] == "passed"
        for item in results
    )

    summary = {
        "run_id": run_id,
        "started_at": started_at,
        "completed_at": utc_now(),
        "python_version": sys.version,
        "total_checks": len(results),
        "passed_checks": passed,
        "attention_required": len(results) - passed,
        "results": results,
    }

    summary_path = (
        output_directory
        / "security_summary.json"
    )

    summary_path.write_text(
        json.dumps(
            summary,
            indent=2,
            allow_nan=False,
        ),
        encoding="utf-8",
    )

    print("\nSECURITY SCAN SUMMARY")
    print("=" * 60)

    print("Total checks:", len(results))
    print("Passed:", passed)
    print(
        "Attention required:",
        len(results) - passed,
    )
    print("Reports:", output_directory)

    return 0 if passed == len(results) else 1


if __name__ == "__main__":

    raise SystemExit(main())