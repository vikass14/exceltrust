"""Standalone HTML processing dashboards."""

from html import escape
from pathlib import Path

import pandas as pd

from exceltrust.exceptions import ReportingError


class HTMLReportGenerator:

    def generate(
        self,
        summary: dict,
        tables: dict[str, pd.DataFrame],
        output_path: str | Path,
    ) -> Path:

        output_path = Path(output_path)

        if output_path.suffix.lower() != ".html":
            raise ReportingError(
                "Dashboard must use .html."
            )

        discovered = int(
            summary.get("discovered_files", 0)
        )

        published = int(
            summary.get("published_files", 0)
        )

        failed = int(
            summary.get("failed_files", 0)
        )

        rejected = int(
            summary.get("rejected_files", 0)
        )

        unprocessed = int(
            summary.get("unprocessed_files", 0)
        )

        rate = (
            round(published / discovered * 100, 2)
            if discovered
            else 0
        )

        metrics = {
            "Discovered files": discovered,
            "Published files": published,
            "Failed files": failed,
            "Rejected files": rejected,
            "Unprocessed files": unprocessed,
            "Publication rate": f"{rate}%",
        }

        cards = "".join(
            f"""
            <div class="metric">
                <span>{escape(label)}</span>
                <strong>{escape(str(value))}</strong>
            </div>
            """
            for label, value in metrics.items()
        )

        sections = []

        for name, data in tables.items():

            table_html = data.head(1000).to_html(
                index=False,
                escape=True,
                border=0,
                classes="report-table",
                na_rep="",
            )

            sections.append(
                f"""
                <details open>
                    <summary>
                        {escape(name.replace('_', ' ').title())}
                    </summary>
                    <p>
                        Showing up to 1,000 of
                        {len(data)} rows.
                    </p>
                    <div class="table-container">
                        {table_html}
                    </div>
                </details>
                """
            )

        sections_html = "".join(sections)

        run_id = escape(
            str(summary.get("run_id", "Unknown"))
        )

        bars = []

        for label, count, colour in [
            ("Published", published, "#15803d"),
            ("Failed", failed, "#dc2626"),
            ("Rejected", rejected, "#d97706"),
            ("Unprocessed", unprocessed, "#64748b"),
        ]:

            percentage = (
                count / discovered * 100
                if discovered
                else 0
            )

            width = min(max(percentage, 0), 100)

            bars.append(
                f"""
                <div class="bar-row">
                    <span>{label}</span>
                    <div class="bar-track">
                        <div class="bar"
                             style="width:{width}%;
                             background:{colour};">
                        </div>
                    </div>
                    <strong>{count}</strong>
                </div>
                """
            )

        bars_html = "".join(bars)

        html = f"""
<!DOCTYPE html>
<html lang="en">
<head>

<meta charset="UTF-8">

<meta name="viewport"
      content="width=device-width, initial-scale=1">

<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'unsafe-inline'">

<title>ExcelTrust Processing Dashboard</title>

<style>

* {{
    box-sizing: border-box;
}}

body {{
    font-family: Arial, sans-serif;
    background: #f3f6fa;
    color: #172033;
    margin: 0;
}}

header {{
    background: #17365d;
    color: white;
    padding: 32px;
}}

header h1 {{
    margin-top: 0;
    font-size: 36px;
}}

main {{
    max-width: 1400px;
    margin: auto;
    padding: 24px;
}}

.metrics {{
    display: grid;
    grid-template-columns:
        repeat(auto-fit, minmax(170px, 1fr));
    gap: 16px;
}}

.metric {{
    background: white;
    padding: 20px;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}}

.metric span {{
    display: block;
    color: #64748b;
    font-size: 14px;
}}

.metric strong {{
    display: block;
    font-size: 30px;
    margin-top: 12px;
}}

.chart {{
    background: white;
    padding: 24px;
    margin-top: 20px;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}}

.bar-row {{
    display: grid;
    grid-template-columns: 110px 1fr 40px;
    align-items: center;
    gap: 12px;
    margin: 18px 0;
}}

.bar-track {{
    height: 22px;
    background: #e2e8f0;
    border-radius: 4px;
    overflow: hidden;
}}

.bar {{
    height: 100%;
    border-radius: 4px;
}}

details {{
    background: white;
    margin-top: 20px;
    padding: 20px;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}}

summary {{
    font-size: 18px;
    font-weight: bold;
    cursor: pointer;
}}

.table-container {{
    overflow-x: auto;
}}

table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
}}

th {{
    background: #17365d;
    color: white;
    text-align: left;
}}

td, th {{
    padding: 10px;
    border-bottom: 1px solid #e2e8f0;
    overflow-wrap: anywhere;
}}

tr:nth-child(even) {{
    background: #f8fafc;
}}

footer {{
    padding: 24px;
    text-align: center;
    color: #64748b;
}}

</style>
</head>

<body>

<header>
    <h1>ExcelTrust</h1>
    <p>Spreadsheet Engineering and Governance Dashboard</p>
    <p>Run ID: {run_id}</p>
</header>

<main>

    <h2>Processing Overview</h2>

    <div class="metrics">
        {cards}
    </div>

    <div class="chart">
        <h2>Processing Outcomes</h2>
        {bars_html}
    </div>

    {sections_html}

</main>

<footer>
    Generated by ExcelTrust
</footer>

</body>
</html>
"""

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
                file.write(html)

        except Exception as exc:

            if created:
                output_path.unlink(missing_ok=True)

            raise ReportingError(
                f"HTML export failed: {type(exc).__name__}"
            ) from None

        return output_path
