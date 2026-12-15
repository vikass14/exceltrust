"""Formatted multi-sheet Excel reports."""

from pathlib import Path

import pandas as pd

from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

from exceltrust.exceptions import ReportingError
from exceltrust.reporting.common import spreadsheet_safe_frame


class ExcelReportGenerator:

    HEADER_COLOUR = "17365D"
    HEADER_TEXT = "FFFFFF"

    MAX_ROWS = 1_048_576
    MAX_COLUMNS = 16_384

    def generate(
        self,
        tables: dict[str, pd.DataFrame],
        output_path: str | Path,
    ) -> Path:

        output_path = Path(output_path)

        if output_path.suffix.lower() != ".xlsx":
            raise ReportingError(
                "Excel report must use .xlsx."
            )

        if not tables:
            raise ReportingError(
                "No report tables supplied."
            )

        names = set()
        prepared = {}

        for name, data in tables.items():

            if (
                not isinstance(name, str)
                or not name.strip()
                or len(name) > 31
                or any(
                    character in name
                    for character in "[]:*?/\\"
                )
                or name.startswith("'")
                or name.endswith("'")
            ):
                raise ReportingError(
                    "Invalid Excel worksheet name."
                )

            if name.casefold() in names:
                raise ReportingError(
                    "Duplicate Excel worksheet name."
                )

            names.add(name.casefold())

            if not isinstance(data, pd.DataFrame):
                raise ReportingError(
                    "Report table must be a DataFrame."
                )

            if len(data) + 1 > self.MAX_ROWS:
                raise ReportingError(
                    "Excel row limit exceeded."
                )

            if len(data.columns) > self.MAX_COLUMNS:
                raise ReportingError(
                    "Excel column limit exceeded."
                )

            safe_data = spreadsheet_safe_frame(data)

            for column in safe_data.columns:

                if len(str(column)) > 32767:
                    raise ReportingError(
                        "Excel header length exceeded."
                    )

                for value in safe_data[column]:

                    if (
                        isinstance(value, str)
                        and len(value) > 32767
                    ):
                        raise ReportingError(
                            "Excel cell length exceeded."
                        )

            prepared[name] = safe_data

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        created = False

        try:

            with output_path.open("xb") as stream:

                created = True

                with pd.ExcelWriter(
                    stream,
                    engine="openpyxl",
                ) as writer:

                    for name, data in prepared.items():

                        data.to_excel(
                            writer,
                            sheet_name=name,
                            index=False,
                        )

                        sheet = writer.sheets[name]

                        sheet.freeze_panes = "A2"

                        if len(data.columns):
                            sheet.auto_filter.ref = (
                                sheet.dimensions
                            )

                        for cell in sheet[1]:

                            cell.font = Font(
                                bold=True,
                                color=self.HEADER_TEXT,
                            )

                            cell.fill = PatternFill(
                                "solid",
                                fgColor=self.HEADER_COLOUR,
                            )

                            cell.alignment = Alignment(
                                vertical="center",
                                wrap_text=True,
                            )

                        sheet.row_dimensions[1].height = 25

                        for index, column in enumerate(
                            data.columns,
                            start=1,
                        ):

                            sample = data[column].head(1000)

                            width = max(
                                len(str(column)),
                                max(
                                    (
                                        len(str(value))
                                        for value in sample
                                    ),
                                    default=0,
                                ),
                            )

                            sheet.column_dimensions[
                                get_column_letter(index)
                            ].width = min(
                                max(width + 3, 12),
                                55,
                            )

                        # Ensure exported text is not interpreted
                        # as an Excel formula or error cell.

                        for row in sheet.iter_rows():

                            for cell in row:

                                if isinstance(cell.value, str):
                                    cell.data_type = "s"

        except Exception as exc:

            if created:
                output_path.unlink(missing_ok=True)

            raise ReportingError(
                f"Excel export failed: {type(exc).__name__}"
            ) from None

        return output_path
