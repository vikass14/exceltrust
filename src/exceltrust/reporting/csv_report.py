"""CSV report generation."""

import csv

from pathlib import Path

import pandas as pd

from exceltrust.exceptions import ReportingError
from exceltrust.reporting.common import spreadsheet_safe_frame


class CSVReportGenerator:

    def generate(
        self,
        data: pd.DataFrame,
        output_path: str | Path,
    ) -> Path:

        output_path = Path(output_path)

        if output_path.suffix.lower() != ".csv":
            raise ReportingError(
                "CSV report must use .csv."
            )

        if not isinstance(data, pd.DataFrame):
            raise ReportingError(
                "CSV report requires a DataFrame."
            )

        safe_data = spreadsheet_safe_frame(data)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        created = False

        try:

            with output_path.open(
                "x",
                encoding="utf-8-sig",
                newline="",
            ) as file:

                created = True

                safe_data.to_csv(
                    file,
                    index=False,
                    quoting=csv.QUOTE_ALL,
                    lineterminator="\n",
                )

        except Exception as exc:

            if created:
                output_path.unlink(missing_ok=True)

            raise ReportingError(
                f"CSV export failed: {type(exc).__name__}"
            ) from None

        return output_path
