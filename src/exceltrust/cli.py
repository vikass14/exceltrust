"""ExcelTrust command-line interface."""

from pathlib import Path
from importlib.metadata import version

import typer

from rich.console import Console
from rich.table import Table

from exceltrust.config import load_config

from exceltrust.pipeline import ExcelTrustPipeline

app = typer.Typer(
    name="exceltrust",
    help="Validation-gated spreadsheet engineering.",
    no_args_is_help=True,
)

console = Console()


@app.command()
def info():

    """Display ExcelTrust package information."""

    console.print(
        f"ExcelTrust {version('exceltrust')}"
    )

    console.print(
        "Spreadsheet processing, validation and governance."
    )


@app.command()
def validate_config(
    config: Path = typer.Option(
        ...,
        "--config",
    ),
):

    """Validate the pipeline configuration."""

    try:

        settings = load_config(config)

        console.print(
            "[green]Configuration is valid.[/green]"
        )

        console.print(
            "Configuration hash:",
            settings.configuration_hash(),
        )

    except Exception as exc:

        console.print(
            f"[red]Configuration error: "
            f"{type(exc).__name__}[/red]"
        )

        raise typer.Exit(code=1)


@app.command()
def run(
    config: Path = typer.Option(
        ...,
        "--config",
        help="Path to the YAML configuration file.",
    ),
):

    """Execute the ExcelTrust processing pipeline."""

    try:

        settings = load_config(config)

        pipeline = ExcelTrustPipeline(settings)

        summary = pipeline.run()

    except Exception as exc:

        console.print(
            f"[red]Pipeline error: "
            f"{type(exc).__name__}[/red]"
        )

        raise typer.Exit(code=1)

    table = Table(
        title="ExcelTrust Processing Summary"
    )

    table.add_column("Metric")
    table.add_column("Value")

    for key in [
        "run_id",
        "discovered_files",
        "processed_files",
        "unprocessed_files",
        "published_files",
        "failed_files",
        "rejected_files",
        "output_directory",
    ]:

        table.add_row(
            key.replace("_", " ").title(),
            str(summary[key]),
        )

    console.print(table)
    reporting = summary.get("reporting", {})

    if reporting.get("status") == "success":

        console.print(
            "[green]Reports generated:[/green]",
            reporting["total_reports"],
        )

        console.print(
            "Report directory:",
            reporting["directory"],
        )

    elif reporting.get("status") == "failed":

        console.print(
            "[red]Report generation failed:[/red]",
            reporting.get("error_type"),
        )

        raise typer.Exit(code=3)
    if (
        summary["failed_files"]
        or summary["rejected_files"]
        or summary["unprocessed_files"]
    ):

        raise typer.Exit(code=2)


def main():

    app()


if __name__ == "__main__":

    main()
