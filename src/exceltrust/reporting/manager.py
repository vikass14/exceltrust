"""Central ExcelTrust reporting manager."""

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from exceltrust.exceptions import ReportingError
from exceltrust.governance.checksum import sha256_file
from exceltrust.governance.security import redact_sensitive

from exceltrust.reporting.common import (
    dataframe_records,
    safe_report_name,
)

from exceltrust.reporting.excel_report import (
    ExcelReportGenerator,
)

from exceltrust.reporting.csv_report import (
    CSVReportGenerator,
)

from exceltrust.reporting.json_report import (
    JSONReportGenerator,
)

from exceltrust.reporting.html_report import (
    HTMLReportGenerator,
)


class ReportingManager:

    SUPPORTED_FORMATS = {
        "excel",
        "csv",
        "json",
        "html",
    }

    def __init__(self):

        self.excel = ExcelReportGenerator()
        self.csv = CSVReportGenerator()
        self.json = JSONReportGenerator()
        self.html = HTMLReportGenerator()

    def build_tables(
        self,
        summary: dict,
        performance: pd.DataFrame | None = None,
    ) -> dict[str, pd.DataFrame]:

        summary_rows = []

        for key in [
            "run_id",
            "started_at",
            "completed_at",
            "discovered_files",
            "processed_files",
            "unprocessed_files",
            "published_files",
            "failed_files",
            "rejected_files",
            "configuration_hash",
        ]:

            summary_rows.append({
                "metric": key,
                "value": summary.get(key),
            })

        files = []
        validations = []
        errors = []

        for result in summary.get("results", []):

            files.append({
                "file_id": result.get("file_id"),
                "source_file": result.get("source_file"),
                "destination_file": result.get(
                    "destination_file"
                ),
                "status": result.get("status"),
                "source_checksum": result.get(
                    "source_checksum"
                ),
                "destination_checksum": result.get(
                    "destination_checksum"
                ),
                "error_type": result.get("error_type"),
            })

            for validation in result.get(
                "validation_results", []
            ):

                validations.append({
                    "file_id": result.get("file_id"),
                    "source_file": result.get(
                        "source_file"
                    ),
                    "check_name": validation.get(
                        "check_name"
                    ),
                    "status": validation.get("status"),
                    "severity": validation.get("severity"),
                })

            if result.get("status") in {
                "failed", "rejected"
            }:

                errors.append({
                    "file_id": result.get("file_id"),
                    "source_file": result.get(
                        "source_file"
                    ),
                    "status": result.get("status"),
                    "error_type": result.get("error_type"),
                    "gate_reasons": result.get(
                        "gate_reasons", []
                    ),
                })

        audit_rows = [
            {
                "metric": key,
                "value": value,
            }
            for key, value in summary.get(
                "audit", {}
            ).items()
        ]

        tables = {

            "processing_summary": pd.DataFrame(
                summary_rows,
                columns=["metric", "value"],
            ),

            "file_results": pd.DataFrame(
                files,
                columns=[
                    "file_id",
                    "source_file",
                    "destination_file",
                    "status",
                    "source_checksum",
                    "destination_checksum",
                    "error_type",
                ],
            ),

            "validation_report": pd.DataFrame(
                validations,
                columns=[
                    "file_id",
                    "source_file",
                    "check_name",
                    "status",
                    "severity",
                ],
            ),

            "error_report": pd.DataFrame(
                errors,
                columns=[
                    "file_id",
                    "source_file",
                    "status",
                    "error_type",
                    "gate_reasons",
                ],
            ),

            "audit_summary": pd.DataFrame(
                audit_rows,
                columns=["metric", "value"],
            ),
        }

        if performance is not None:

            tables["performance_metrics"] = (
                performance.copy(deep=True)
            )

        return tables

    def generate(
        self,
        summary: dict,
        output_directory: str | Path,
        performance: pd.DataFrame | None = None,
        formats: tuple[str, ...] = (
            "excel",
            "csv",
            "json",
            "html",
        ),
        additional_tables: dict[
            str, pd.DataFrame
        ] | None = None,
    ) -> dict:

        formats = tuple(dict.fromkeys(formats))

        if not formats:
            raise ReportingError(
                "No report formats selected."
            )

        if not set(formats).issubset(
            self.SUPPORTED_FORMATS
        ):
            raise ReportingError(
                "Unsupported report format."
            )

        tables = self.build_tables(
            summary,
            performance,
        )

        if additional_tables:

            for name, table in additional_tables.items():

                safe_report_name(name)

                if name in tables:
                    raise ReportingError(
                        "Additional report name collision."
                    )

                if not isinstance(table, pd.DataFrame):
                    raise ReportingError(
                        "Additional report must be a DataFrame."
                    )

                tables[name] = table.copy(deep=True)

        # Best-effort redaction of reporting records.

        for name, table in tables.items():

            safe_report_name(name)

            records = redact_sensitive(
                dataframe_records(table)
            )

            tables[name] = pd.DataFrame(
                records,
                columns=table.columns,
                dtype=object,
            )

        safe_summary = redact_sensitive({
            "run_id": summary.get("run_id"),
            "discovered_files": summary.get(
                "discovered_files", 0
            ),
            "published_files": summary.get(
                "published_files", 0
            ),
            "failed_files": summary.get(
                "failed_files", 0
            ),
            "rejected_files": summary.get(
                "rejected_files", 0
            ),
            "unprocessed_files": summary.get(
                "unprocessed_files", 0
            ),
        })

        output_directory = Path(output_directory)

        output_directory.mkdir(
            parents=True,
            exist_ok=False,
        )

        generated = []

        if "excel" in formats:

            generated.append(
                self.excel.generate(
                    tables,
                    output_directory
                    / "exceltrust_report.xlsx",
                )
            )

        if "csv" in formats:

            csv_directory = output_directory / "csv"
            csv_directory.mkdir()

            for name, table in tables.items():

                generated.append(
                    self.csv.generate(
                        table,
                        csv_directory / f"{name}.csv",
                    )
                )

        if "json" in formats:

            payload = {
                "schema_version": "1.0",
                "run_id": safe_summary.get("run_id"),
                "reports": {
                    name: dataframe_records(table)
                    for name, table in tables.items()
                },
            }

            generated.append(
                self.json.generate(
                    payload,
                    output_directory
                    / "exceltrust_report.json",
                )
            )

        if "html" in formats:

            generated.append(
                self.html.generate(
                    safe_summary,
                    tables,
                    output_directory / "dashboard.html",
                )
            )

        manifest = {

            "schema_version": "1.0",

            "run_id": safe_summary.get("run_id"),

            "generated_at": datetime.now(
                timezone.utc
            ).isoformat(),

            "total_reports": len(generated),

            "files": [
                {
                    "path": path.relative_to(
                        output_directory
                    ).as_posix(),

                    "size_bytes": path.stat().st_size,

                    "sha256": sha256_file(path),
                }
                for path in generated
            ],
        }

        self.json.generate(
            manifest,
            output_directory / "report_manifest.json",
        )

        return manifest
