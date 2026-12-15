"""Structured JSON report generation."""

import json

from pathlib import Path

from exceltrust.exceptions import ReportingError
from exceltrust.reporting.common import normalise_value


class JSONReportGenerator:

    def generate(
        self,
        data,
        output_path: str | Path,
    ) -> Path:

        output_path = Path(output_path)

        if output_path.suffix.lower() != ".json":
            raise ReportingError(
                "JSON report must use .json."
            )

        payload = normalise_value(data)

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        created = False

        try:

            with output_path.open(
                "x",
                encoding="utf-8",
            ) as file:

                created = True

                json.dump(
                    payload,
                    file,
                    indent=2,
                    ensure_ascii=False,
                    allow_nan=False,
                )

        except Exception as exc:

            if created:
                output_path.unlink(missing_ok=True)

            raise ReportingError(
                f"JSON export failed: {type(exc).__name__}"
            ) from None

        return output_path
