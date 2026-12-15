"""Reproducible synthetic Excel workbooks for testing."""

import random

from pathlib import Path

from openpyxl import Workbook


class SyntheticWorkbookGenerator:

    HEADERS = [
        "Participant_ID",
        "Age",
        "Height_cm",
        "Weight_kg",
        "Region",
        "Visit",
    ]

    def __init__(self, seed: int = 42):

        self.seed = seed

    def generate_rows(self, n_rows: int = 100):

        if n_rows < 1:
            raise ValueError(
                "n_rows must be positive."
            )

        rng = random.Random(self.seed)

        return [
            [
                f"P{i + 1:06d}",
                rng.randint(12, 75),
                round(rng.uniform(140, 195), 2),
                round(rng.uniform(45, 110), 2),
                rng.choice([
                    "North",
                    "South",
                    "East",
                    "West",
                ]),
                1,
            ]
            for i in range(n_rows)
        ]

    def create_workbook(self, rows):

        workbook = Workbook()

        sheet = workbook.active
        sheet.title = "Participants"

        sheet.append(self.HEADERS)

        for row in rows:
            sheet.append(row)

        return workbook

    def save_workbook(
        self,
        workbook,
        path: Path,
    ):

        try:

            with path.open("xb") as stream:
                workbook.save(stream)

        finally:

            workbook.close()

        return path

    def generate_suite(
        self,
        output_directory: str | Path,
        n_rows: int = 100,
    ) -> dict[str, Path]:

        root = Path(output_directory)

        root.mkdir(
            parents=True,
            exist_ok=False,
        )

        rows = self.generate_rows(n_rows)

        generated = {}

        def save(name, workbook):

            path = root / name

            generated[name] = self.save_workbook(
                workbook,
                path,
            )

        # 1. Valid workbook

        save(
            "01_valid.xlsx",
            self.create_workbook(rows),
        )

        # 2. Multiple worksheets

        workbook = self.create_workbook(rows)

        visits = workbook.create_sheet("Visits")

        visits.append([
            "Participant_ID",
            "Visit",
            "Score",
        ])

        for row in rows:

            visits.append([
                row[0],
                1,
                50,
            ])

            visits.append([
                row[0],
                2,
                55,
            ])

        save(
            "02_multiple_sheets.xlsx",
            workbook,
        )

        # 3. Missing observations

        workbook = self.create_workbook(rows)

        workbook.active["B2"] = None
        workbook.active["C2"] = None

        save(
            "03_missing_values.xlsx",
            workbook,
        )

        # 4. Duplicate records

        workbook = self.create_workbook(rows)

        workbook.active.append(rows[0])

        save(
            "04_duplicates.xlsx",
            workbook,
        )

        # 5. Invalid business-rule values

        workbook = self.create_workbook(rows)

        workbook.active["B2"] = -10
        workbook.active["C2"] = 350

        save(
            "05_invalid_ranges.xlsx",
            workbook,
        )

        # 6. Formula without cached value

        workbook = self.create_workbook(rows)

        workbook.active["B2"] = "=20+5"

        save(
            "06_formula.xlsx",
            workbook,
        )

        # 7. Excel calculation error

        workbook = self.create_workbook(rows)

        workbook.active["B2"] = "#DIV/0!"

        save(
            "07_excel_error.xlsx",
            workbook,
        )

        # 8. Protected worksheet

        workbook = self.create_workbook(rows)

        workbook.active.protection.sheet = True

        save(
            "08_protected.xlsx",
            workbook,
        )

        # 9. Corrupted workbook

        path = root / "09_corrupted.xlsx"

        with path.open("xb") as stream:

            stream.write(
                b"This is not a valid Excel workbook."
            )

        generated[path.name] = path

        # 10. Text identifiers

        workbook = self.create_workbook(rows)

        workbook.active["A2"] = "000001"

        workbook.active["A2"].number_format = "@"

        save(
            "10_text_identifiers.xlsx",
            workbook,
        )

        # 11. Unicode data

        workbook = self.create_workbook(rows)

        workbook.active["E2"] = "भारत – Éire – 日本"

        save(
            "11_unicode.xlsx",
            workbook,
        )

        # 12. Empty worksheet

        workbook = Workbook()

        workbook.active.title = "Empty"

        save(
            "12_empty_sheet.xlsx",
            workbook,
        )

        return generated

    def generate_large_workbook(
        self,
        output_path: str | Path,
        n_rows: int = 10000,
        n_columns: int = 20,
    ) -> Path:

        if n_rows < 1 or n_columns < 1:

            raise ValueError(
                "Dimensions must be positive."
            )

        if n_rows + 1 > 1048576:

            raise ValueError(
                "Excel row limit exceeded."
            )

        if n_columns > 16384:

            raise ValueError(
                "Excel column limit exceeded."
            )

        path = Path(output_path)

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        rng = random.Random(self.seed)

        workbook = Workbook(write_only=True)

        sheet = workbook.create_sheet("Data")

        sheet.append([
            f"variable_{i + 1}"
            for i in range(n_columns)
        ])

        for _ in range(n_rows):

            sheet.append([
                rng.randint(0, 100000)
                for _ in range(n_columns)
            ])

        return self.save_workbook(
            workbook,
            path,
        )
