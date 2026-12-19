"""ExcelTrust command-line interface."""

from pathlib import Path
from importlib.metadata import version
import json

import typer

from rich.console import Console
from rich.table import Table
from rich.text import Text

from exceltrust.config import load_config

from exceltrust.pipeline import ExcelTrustPipeline
from exceltrust.validation.preflight import (
    CloudPreflightValidator,
)
app = typer.Typer(
    name="exceltrust",
    help="Validation-gated spreadsheet engineering.",
    no_args_is_help=True,
)

console = Console()

@app.command()
def preflight(
    config: Path = typer.Option(
        ...,
        "--config",
        help="Path to the cloud configuration file.",
    ),
    remote: bool = typer.Option(
        False,
        "--remote",
        help="Check remote folder access and file discovery.",
    ),
):

    """Validate cloud readiness without remote writes."""

    try:

        settings = load_config(config)

        validator = CloudPreflightValidator(
            settings
        )

        result = validator.run(
            check_remote=remote
        )

    except Exception as exc:

        console.print(
            "[red]Preflight error: "
            f"{type(exc).__name__}[/red]"
        )

        raise typer.Exit(code=1)

    table = Table(
        title="ExcelTrust Cloud Preflight"
    )

    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Description")

    styles = {
        "passed": "green",
        "failed": "red",
        "warning": "yellow",
        "skipped": "dim",
    }

    for check in result.checks:

        style = styles.get(
            check.status,
            "white",
        )

        table.add_row(
            check.name,
            f"[{style}]{check.status.upper()}[/{style}]",
            check.message,
        )

    console.print(table)

    console.print(
        "Configuration hash:",
        result.configuration_hash,
    )

    console.print(
        "Remote checks completed:",
        result.remote_checked,
    )

    console.print(
        "Discovered files:",
        result.discovered_files,
    )

    console.print(
        "Total source size (MiB):",
        round(
            result.total_source_bytes
            / (1024 * 1024),
            2,
        ),
    )

    console.print(
        "Write permission verified:",
        result.write_permission_verified,
    )

    if not result.passed:

        console.print(
            "[red]Preflight failed.[/red]"
        )

        raise typer.Exit(code=1)

    if result.remote_checked:

        console.print(
            "[green]Read-only remote preflight passed.[/green]"
        )

    else:

        console.print(
            "[green]Static preflight passed.[/green]"
        )

        console.print(
            "[yellow]Remote access remains unverified.[/yellow]"
        )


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


@app.command()
def recover(
    config: Path = typer.Option(..., "--config"),
    run_directory: Path = typer.Option(..., "--run-directory"),
    apply: bool = typer.Option(False, "--apply", help="Reconcile verified existing publications."),
):
    """Inspect an interrupted local run; apply only verified reconciliation."""
    try:
        result = ExcelTrustPipeline(load_config(config)).recover(run_directory, apply=apply)
    except Exception as exc:
        console.print(f"[red]Recovery error: {type(exc).__name__}[/red]")
        raise typer.Exit(code=1)
    table = Table(title="ExcelTrust Recovery (apply)" if apply else "ExcelTrust Recovery (inspection)")
    for heading in ("File ID", "Action", "Reason"):
        table.add_column(heading)
    for row in result["results"]:
        table.add_row(row["file_id"], row["action"], row["reason"])
    console.print(table)
    if result["manual_review"] or result["pending_processing"]:
        raise typer.Exit(code=2)


@app.command("preview-cloud")
def preview_cloud(
    config: Path = typer.Option(
        ...,
        "--config",
        help="Path to the cloud configuration file.",
    ),
):

    """Process cloud workbooks without publishing outputs."""

    try:

        settings = load_config(config)

        pipeline = ExcelTrustPipeline(
            settings
        )

        summary = pipeline.preview_cloud()

    except Exception as exc:

        console.print(
            "[red]Cloud preview failed: "
            f"{type(exc).__name__}[/red]"
        )

        raise typer.Exit(code=1)

    table = Table(
        title="ExcelTrust Cloud Preview"
    )

    table.add_column("Metric")
    table.add_column("Value")

    metrics = (
        ("Run ID", "run_id"),
        ("Source provider", "source_type"),
        ("Discovered files", "discovered_files"),
        ("Validated files", "validated_files"),
        ("Rejected files", "rejected_files"),
        ("Failed files", "failed_files"),
        ("Unprocessed files", "unprocessed_files"),
        ("Published files", "published_files"),
    )

    for label, key in metrics:

        table.add_row(
            label,
            str(summary[key]),
        )

    console.print(table)

    console.print(
        "Configuration hash:",
        summary["configuration_hash"],
    )

    console.print(
        "[yellow]Preview only. "
        "Remote publication is disabled.[/yellow]"
    )

    if not summary["passed"]:

        console.print(
            "[red]Cloud preview did not fully pass.[/red]"
        )

        raise typer.Exit(code=2)

    console.print(
        "[green]All discovered workbooks "
        "passed preview validation.[/green]"
    )

# Cloud publication is an explicit command, never an alias for run or preview.
_CLOUD_PUBLICATION_FIELDS = (
    "run_id", "configuration_hash", "source_type", "execution_mode",
    "publication_enabled", "passed", "run_status", "discovered_files",
    "processed_files", "published_files", "rejected_files", "failed_files",
    "unprocessed_files", "cleanup_failures", "output_root_verified",
    "reconciliation_required", "journal_completed", "unresolved_mutations",
)


def _cloud_error(message: str, error_type: str, json_output: bool) -> None:
    if json_output:
        typer.echo(json.dumps({"error_type": error_type, "message": message}))
    else:
        console.print(f"[red]{message} ({error_type})[/red]")
    raise typer.Exit(code=1)


@app.command("publish-cloud")
def publish_cloud(
    config: Path = typer.Option(..., "--config", help="Path to the cloud configuration file."),
    confirm_publication: bool = typer.Option(
        False, "--confirm-publication",
        help="Explicitly authorize verified new cloud output folder creation and uploads.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit a redacted JSON summary."),
):
    """Publish accepted cloud workbooks; explicit confirmation is mandatory."""
    if confirm_publication is not True:
        _cloud_error(
            "Publication refused. Use preview-cloud first; confirmation is required.",
            "ConfirmationRequired", json_output,
        )
    try:
        pipeline = ExcelTrustPipeline(load_config(config))
        result = pipeline.publish_cloud(confirm_publication=True)
        # Deliberately omit detailed connector responses, paths, source names
        # and per-workbook values even if added to the executor in future.
        summary = {key: result[key] for key in _CLOUD_PUBLICATION_FIELDS}
        if (
            summary["execution_mode"] != "cloud_publication"
            or summary["publication_enabled"] is not True
            or type(summary["passed"]) is not bool
            or type(summary["reconciliation_required"]) is not bool
        ):
            raise ValueError("Invalid cloud publication summary.")
    except Exception as exc:
        _cloud_error(
            "Cloud publication failed. Inspect recover-cloud before retrying.",
            type(exc).__name__, json_output,
        )

    if json_output:
        typer.echo(json.dumps(summary, allow_nan=False))
    else:
        table = Table(title="ExcelTrust Cloud Publication")
        table.add_column("Metric")
        table.add_column("Value")
        for key, value in summary.items():
            table.add_row(key.replace("_", " ").title(), str(value))
        console.print(table)

    if (
        summary["passed"] is not True
        or summary["reconciliation_required"] is True
        or summary["journal_completed"] is not True
        or summary["run_status"] != "completed"
        or summary["published_files"] != summary["discovered_files"]
        or summary["discovered_files"] <= 0
        or any(summary[key] for key in (
            "failed_files", "rejected_files", "unprocessed_files", "cleanup_failures",
            "unresolved_mutations",
        ))
    ):
        if not json_output:
            console.print(
                "[yellow]Cloud publication did not fully pass. "
                "Inspect the journal before any retry.[/yellow]"
            )
        raise typer.Exit(code=2)

    if not json_output:
        console.print("[green]All discovered workbooks published with verified receipts.[/green]")


@app.command("publish-cloud-batch")
def publish_cloud_batch(
    config: Path = typer.Option(..., "--config"),
    batch_plan: Path = typer.Option(..., "--batch-plan"),
    confirm_publication: bool = typer.Option(False, "--confirm-publication"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Publish a fully validated batch and all seven derived artifacts."""
    if confirm_publication is not True:
        _cloud_error("Explicit publication confirmation is required.", "ConfirmationRequired", json_output)
    try:
        from exceltrust.orchestration.cloud_batch_plan import load_batch_plan
        from exceltrust.orchestration.cloud_batch_execution import CloudBatchPublicationExecutor

        result = CloudBatchPublicationExecutor(load_config(config)).run(
            load_batch_plan(batch_plan), confirm_publication=True,
        )
        fields = (
            "execution_mode", "run_id", "configuration_hash", "batch_plan_hash",
            "passed", "run_status", "discovered_files", "validated_files",
            "published_values_files", "published_derived_files", "expected_derived_files",
            "workspace_cleanup_verified", "journal_completed", "reconciliation_required",
            "failure_stage", "error_type",
        )
        summary = {key: result[key] for key in fields}
    except Exception as exc:
        _cloud_error("Cloud batch execution failed.", type(exc).__name__, json_output)
    if json_output:
        typer.echo(json.dumps(summary, allow_nan=False))
    else:
        table = Table(title="ExcelTrust Cloud Batch Publication")
        table.add_column("Metric")
        table.add_column("Value")
        for key, value in summary.items():
            table.add_row(key.replace("_", " ").title(), str(value))
        console.print(table)
    if summary["passed"] is not True:
        raise typer.Exit(code=2)


@app.command("publish-cloud-multi-batch")
def publish_cloud_multi_batch(
    config: Path = typer.Option(..., "--config", help="Cloud pipeline configuration."),
    batch_plan: Path = typer.Option(..., "--batch-plan", help="Multi-worksheet JSON plan."),
    confirm_publication: bool = typer.Option(False, "--confirm-publication"),
    approval: Path | None = typer.Option(None, "--approval", help="Private rehearsal approval JSON."),
    approval_sha256: str | None = typer.Option(None, "--approval-sha256", help="Independently retained approval SHA-256."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Publish all verified worksheet output sets using a durable complete-run manifest."""
    if confirm_publication is not True:
        _cloud_error("Explicit publication confirmation is required.", "ConfirmationRequired", json_output)
    try:
        verified_approval = _publication_approval(approval, approval_sha256)
        from exceltrust.orchestration.cloud_multi_batch_execution import CloudMultiBatchPublicationExecutor
        from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan

        result = CloudMultiBatchPublicationExecutor(load_config(config)).run(
            load_multi_worksheet_plan(batch_plan), confirm_publication=True, approval=verified_approval,
        )
    except Exception as exc:
        _cloud_error("Cloud multi-batch execution failed.", type(exc).__name__, json_output)
    if json_output:
        typer.echo(json.dumps(result, allow_nan=False))
    else:
        table = Table(title="ExcelTrust Cloud Multi-Worksheet Batch")
        table.add_column("Metric")
        table.add_column("Value")
        for key, value in result.items():
            if key != "multi_batch":
                table.add_row(key.replace("_", " ").title(), Text(str(value)))
        console.print(table)
        if result["multi_batch"] is not None:
            details = Table(title="Worksheet publication evidence")
            for heading in ("Worksheet", "Sources", "Verified artifacts", "Expected artifacts"):
                details.add_column(heading)
            for sheet in result["multi_batch"]["worksheets"]:
                details.add_row(Text(sheet["worksheet_id"]), str(sheet["source_count"]),
                                str(len(sheet["verified_artifact_roles"])),
                                str(len(sheet["expected_artifact_roles"])))
            console.print(details)
    if result["passed"] is not True:
        raise typer.Exit(code=2)


@app.command("recover-cloud")
def recover_cloud(
    config: Path = typer.Option(..., "--config", help="Configuration locating the private run store."),
    run_id: str | None = typer.Option(
        None, "--run-id", help="Inspect one recorded run; omit to list all runs.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit redacted local inspection evidence."),
):
    """Inspect local cloud journals without Microsoft access or state changes."""
    from exceltrust.orchestration.cloud_inspection import CloudRunInspector

    try:
        settings = load_config(config)
        report = CloudRunInspector(
            settings.orchestration.working_directory,
            settings.configuration_hash(),
        ).inspect(run_id)
    except Exception as exc:
        _cloud_error(
            "Cloud recovery inspection failed. Preserve the existing journal.",
            type(exc).__name__, json_output,
        )

    if json_output:
        typer.echo(json.dumps(report, allow_nan=False))
    else:
        console.print("[yellow]Local evidence only. No remote checks or writes performed.[/yellow]")
        console.print("Configuration hash:", report["configuration_hash"])
        console.print("Recorded runs:", report["total_runs"])
        console.print("Blocking entries:", report["blocking_entries"])
        table = Table(title="ExcelTrust Cloud Recovery (inspection)")
        for heading in ("Run ID", "Configuration matches", "Status", "Verified", "Unresolved"):
            table.add_column(heading)
        for row in report["runs"]:
            table.add_row(
                row["run_id"] or "Invalid entry",
                "yes" if row["configuration_matches"] else "no",
                row["status"],
                str(row["verified_operations"]) if row["verified_operations"] is not None else "unknown",
                str(row["unresolved_operations"]) if row["unresolved_operations"] is not None else "unknown",
            )
        console.print(table)
        if run_id is not None:
            operations = Table(title="Recorded operation decisions")
            for heading in ("Operation ID", "Kind", "State", "Action", "Reason"):
                operations.add_column(heading)
            for row in report["runs"]:
                for operation in row["operations"]:
                    operations.add_row(
                        Text(operation["operation_id"]), operation["kind"], operation["status"],
                        operation["action"], operation["reason"],
                    )
            console.print(operations)
            for row in report["runs"]:
                batch = row.get("multi_batch")
                if batch is None:
                    continue
                console.print("Expected operations:", batch["expected_operations"])
                console.print("Missing operations:", batch["missing_operations"])
                worksheet_table = Table(title="Recorded worksheet evidence (local only)")
                for heading in ("Worksheet", "Sources", "Verified", "Expected"):
                    worksheet_table.add_column(heading)
                for sheet in batch["worksheets"]:
                    worksheet_table.add_row(
                        Text(sheet["worksheet_id"]), str(sheet["source_count"]),
                        str(len(sheet["verified_artifact_roles"])),
                        str(len(sheet["expected_artifact_roles"])),
                    )
                console.print(worksheet_table)
        if not report["store_exists"]:
            console.print("No cloud publication store has been created.")
        if report["review_required"]:
            console.print(
                "[red]Prior run evidence requires review. "
                "No automatic reconciliation or retry was performed.[/red]"
            )
    if report["review_required"]:
        raise typer.Exit(code=2)


@app.command("run-local-multi-batch")
def run_local_multi_batch(
    config: Path = typer.Option(..., "--config", help="Local pipeline configuration."),
    batch_plan: Path = typer.Option(..., "--batch-plan", help="Multi-worksheet JSON plan."),
    confirm_publication: bool = typer.Option(False, "--confirm-publication"),
    approval: Path | None = typer.Option(None, "--approval", help="Private rehearsal approval JSON."),
    approval_sha256: str | None = typer.Option(None, "--approval-sha256", help="Independently retained approval SHA-256."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Validate and publish separate output sets for configured local worksheets."""
    if confirm_publication is not True:
        _cloud_error("Local publication requires explicit confirmation.",
                     "ConfirmationRequired", json_output)
    from exceltrust.orchestration.local_multi_batch import LocalMultiBatchExecutor
    from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan

    try:
        verified_approval = _publication_approval(approval, approval_sha256)
        result = LocalMultiBatchExecutor(load_config(config)).run(
            load_multi_worksheet_plan(batch_plan), confirm_publication=confirm_publication, approval=verified_approval,
        )
    except Exception as exc:
        _cloud_error("Local multi-batch execution failed.", type(exc).__name__, json_output)
    if json_output:
        typer.echo(json.dumps(result, allow_nan=False))
    else:
        table = Table(title="ExcelTrust Local Multi-Worksheet Batch")
        table.add_column("Metric")
        table.add_column("Value")
        for key, value in result.items():
            table.add_row(key.replace("_", " ").title(), Text(str(value)))
        console.print(table)
    if not result["passed"]:
        raise typer.Exit(code=2)


def _profile_report(report: dict, json_output: bool) -> None:
    if json_output:
        typer.echo(json.dumps(report, allow_nan=False))
        return
    console.print("Project profile:", Text(report["profile_id"]))
    console.print("Profile SHA-256:", report["profile_sha256"])
    if "roles" in report:
        table = Table(title="Workbook binding requirements")
        for heading in ("Role", "Minimum", "Maximum", "Worksheets"):
            table.add_column(heading)
        for role in report["roles"]:
            table.add_row(Text(role["role_id"]), str(role["min_files"]), str(role["max_files"]),
                          Text(", ".join(role["worksheet_ids"])))
        console.print(table)
        console.print("Maximum total workbooks:", report["max_sources"])
        if report.get("binding_template_written"):
            console.print("Binding template created. Fill each role with its actual XLSX filenames.")
    else:
        console.print("Bindings SHA-256:", report["bindings_sha256"])
        console.print("Compiled batch plan SHA-256:", report["batch_plan_hash"])
        console.print("Bound workbooks:", report["source_count"])
        table = Table(title="Compiled worksheet selections")
        table.add_column("Worksheet")
        table.add_column("Source count")
        for sheet in report["worksheets"]:
            table.add_row(Text(sheet["worksheet_id"]), str(sheet["source_count"]))
        console.print(table)
        console.print("Plan written." if report["plan_written"] else "Configuration check only.")
    console.print("Configuration only. No workbook inspection or publication performed.")


@app.command("describe-project-profile")
def describe_project_profile(
    profile: Path = typer.Option(..., "--profile", help="Reusable JSON project profile."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Inspect source-role requirements without accessing workbooks."""
    from exceltrust.orchestration.project_profiles import (
        ProjectProfileError, describe_profile, load_project_profile,
    )
    try:
        report = describe_profile(load_project_profile(profile))
    except ProjectProfileError as exc:
        _cloud_error(str(exc), type(exc).__name__, json_output)
    except Exception as exc:
        _cloud_error("Project profile inspection failed.", type(exc).__name__, json_output)
    _profile_report(report, json_output)


@app.command("init-project-bindings")
def init_project_bindings(
    profile: Path = typer.Option(..., "--profile", help="Reusable JSON project profile."),
    output: Path = typer.Option(..., "--output", help="New binding JSON file; never overwritten."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Create an editable binding skeleton pinned to this profile."""
    from exceltrust.orchestration.project_profiles import (
        ProjectProfileError, describe_profile, load_project_profile, write_binding_template,
    )
    try:
        loaded = load_project_profile(profile)
        report = describe_profile(loaded)
        write_binding_template(loaded, output)
        report["binding_template_written"] = True
    except ProjectProfileError as exc:
        _cloud_error(str(exc), type(exc).__name__, json_output)
    except Exception as exc:
        _cloud_error("Project binding initialization failed.", type(exc).__name__, json_output)
    _profile_report(report, json_output)


@app.command("compile-project-profile")
def compile_project(
    profile: Path = typer.Option(..., "--profile", help="Reusable JSON project profile."),
    bindings: Path = typer.Option(..., "--bindings", help="Explicit workbook bindings JSON."),
    output_plan: Path | None = typer.Option(None, "--output-plan", help="New plan JSON; omit for dry run."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Validate explicit bindings and optionally write a standard multi-worksheet plan."""
    from exceltrust.orchestration.project_profiles import (
        ProjectProfileError, compile_project_profile, load_project_bindings,
        load_project_profile, write_compiled_plan,
    )
    try:
        compiled = compile_project_profile(load_project_profile(profile), load_project_bindings(bindings))
        report = compiled.summary()
        report["plan_written"] = output_plan is not None
        if output_plan is not None:
            write_compiled_plan(compiled, output_plan)
    except ProjectProfileError as exc:
        _cloud_error(str(exc), type(exc).__name__, json_output)
    except Exception as exc:
        _cloud_error("Project profile compilation failed.", type(exc).__name__, json_output)
    _profile_report(report, json_output)


def _print_compatibility(report: dict) -> None:
    table = Table(title="ExcelTrust Workbook Compatibility Assessment")
    table.add_column("Metric")
    table.add_column("Value")
    for field in ("assessment_status", "mode", "validated_files", "original_sources_verified",
                  "workspace_cleanup_verified", "staging_verified", "failure_stage", "error_type"):
        table.add_row(field.replace("_", " ").title(), Text(str(report[field])))
    console.print(table)
    selection = report["source_selection"]
    if selection is not None:
        console.print("Discovered workbooks:", selection["discovered"])
        console.print("Missing declared workbooks:", selection["missing_declared_count"])
        console.print("Unexpected workbooks:", selection["unexpected_count"])
        for issue in selection["issues"]:
            console.print(Text(issue["code"]))
            if "configured_labels" in issue:
                console.print(Text(", ".join(issue["configured_labels"])))
    if report["workbooks"]:
        workbooks = Table(title="Workbook validation")
        for heading in ("Source", "Status", "Failure stage", "Error type"):
            workbooks.add_column(heading)
        for item in report["workbooks"]:
            workbooks.add_row(Text(item.get("configured_workbook", item["source_ref"])),
                              item["status"], str(item.get("failure_stage") or ""),
                              str(item.get("error_type") or ""))
        console.print(workbooks)
    if report["worksheets"]:
        worksheets = Table(title="Worksheet and source compatibility")
        for heading in ("Worksheet", "Source", "Status", "Rows", "Columns", "Findings"):
            worksheets.add_column(heading)
        def finding_text(issues):
            parts = []
            for issue in issues:
                text = f"{issue['severity']}: {issue['code']}"
                if "count" in issue:
                    text += f" ({issue['count']})"
                if "configured_labels" in issue:
                    text += ": " + ", ".join(issue["configured_labels"])
                parts.append(text)
            return Text("; ".join(parts))
        for sheet in report["worksheets"]:
            worksheets.add_row(sheet["worksheet_id"], "Overall", sheet["status"],
                               str(sheet["estimated_merged_rows"]),
                               str(sheet["estimated_merged_columns"]), finding_text(sheet["issues"]))
            for source in sheet["sources"]:
                worksheets.add_row(sheet["worksheet_id"],
                                   Text(source.get("configured_workbook", source["source_ref"])),
                                   source["status"], str(source["rows"]), str(source["columns"]),
                                   finding_text(source["issues"]))
            if sheet.get("rehearsal"):
                worksheets.add_row(sheet["worksheet_id"], "Rehearsal", sheet["rehearsal"]["rule_gate"],
                                   str(sheet["rehearsal"]["rows"]), str(sheet["rehearsal"]["columns"]),
                                   Text(f"{sheet['rehearsal']['artifact_count']} temporary artifacts"))
        console.print(worksheets)
    console.print("Read-only assessment. No destination publication or journal creation.")
    console.print("A compatible result is not publication authorization.")


@app.command("assess-workbooks")
def assess_workbooks(
    config: Path = typer.Option(..., "--config", help="Existing local or cloud pipeline configuration."),
    batch_plan: Path = typer.Option(..., "--batch-plan", help="Multi-worksheet JSON plan."),
    rehearse: bool = typer.Option(False, "--rehearse", help="Also privately stage and validate all reports."),
    include_plan_labels: bool = typer.Option(
        False, "--include-plan-labels", help="Show configured workbook/sheet/column labels; use privately."
    ),
    evidence_out: Path | None = typer.Option(None, "--evidence-out", help="New private approval evidence JSON; requires rehearsal."),
    json_output: bool = typer.Option(False, "--json", help="Emit structured assessment evidence."),
):
    """Check actual workbook compatibility without publishing or writing a run journal."""
    from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan
    from exceltrust.orchestration.workbook_compatibility import WorkbookCompatibilityAssessor
    from exceltrust.orchestration.assessment_evidence import (
        AssessmentEvidence, require_separate_evidence_path, write_record,
    )
    try:
        configuration = load_config(config)
        if evidence_out is not None:
            if not rehearse:
                raise ValueError("Approval evidence requires rehearsal.")
            path = require_separate_evidence_path(configuration, evidence_out)
            if path.exists():
                raise ValueError("Evidence file already exists.")
        report = WorkbookCompatibilityAssessor(configuration).run(
            load_multi_worksheet_plan(batch_plan), rehearse=rehearse,
            include_plan_labels=include_plan_labels, capture_approval_evidence=evidence_out is not None,
        )
        if report["passed"] and evidence_out is not None:
            evidence = AssessmentEvidence.model_validate(report.pop("approval_evidence"))
            report["evidence_sha256"] = write_record(evidence, evidence_out)
            report["evidence_written"] = True
    except Exception as exc:
        _cloud_error("Workbook assessment failed.", type(exc).__name__, json_output)
    if json_output:
        typer.echo(json.dumps(report, allow_nan=False))
    else:
        _print_compatibility(report)
        if report.get("evidence_written"):
            console.print("Assessment evidence SHA-256:", report["evidence_sha256"])
    if not report["passed"]:
        raise typer.Exit(code=2)



def _publication_approval(path: Path | None, digest: str | None):
    from exceltrust.orchestration.assessment_evidence import load_approval
    if (path is None) != (digest is None):
        raise ValueError("Both approval record and independently retained digest are required.")
    return None if path is None else load_approval(path, digest)


@app.command("approve-assessment")
def approve_assessment(
    evidence: Path = typer.Option(..., "--evidence", help="Successful staging assessment evidence JSON."),
    evidence_sha256: str = typer.Option(..., "--evidence-sha256", help="Independently retained assessment SHA-256."),
    approval_out: Path = typer.Option(..., "--approval-out", help="New private approval JSON."),
    confirm: bool = typer.Option(False, "--confirm-approval", help="Confirm review of the assessment."),
    accept_rule_warnings: bool = typer.Option(False, "--accept-rule-warnings"),
    validity_hours: int = typer.Option(2, "--validity-hours", min=1, max=24),
    json_output: bool = typer.Option(False, "--json"),
):
    """Record explicit review of a checksum-pinned successful rehearsal."""
    from exceltrust.orchestration.assessment_evidence import approve_evidence, load_evidence, write_record
    if confirm is not True:
        _cloud_error("Explicit assessment approval is required.", "ConfirmationRequired", json_output)
    try:
        record = approve_evidence(load_evidence(evidence, evidence_sha256),
                                  expected_sha256=evidence_sha256, confirm=confirm,
                                  accept_rule_warnings=accept_rule_warnings,
                                  validity_hours=validity_hours)
        digest = write_record(record, approval_out)
    except Exception as exc:
        _cloud_error("Assessment approval failed.", type(exc).__name__, json_output)
    result = {"approval_written": True, "approval_sha256": digest,
              "assessment_sha256": record.evidence_sha256, "approval_id": record.approval_id,
              "expires_at": record.expires_at, "rule_warnings_accepted": record.rule_warnings_accepted,
              "publication_attempted": False}
    if json_output:
        typer.echo(json.dumps(result, allow_nan=False))
    else:
        for key, value in result.items():
            console.print(key.replace("_", " ").title() + ":", Text(str(value)))


@app.command("verify-local-multi-batch")
def verify_local_multi_batch(
    config: Path = typer.Option(..., "--config", help="Original local pipeline configuration."),
    batch_plan: Path = typer.Option(..., "--batch-plan", help="Original compiled multi-worksheet plan."),
    output_directory: Path = typer.Option(..., "--output-directory", help="Completed run folder."),
    manifest_sha256: str = typer.Option(..., "--manifest-sha256", help="Independently retained publication manifest SHA-256."),
    verify_current_sources: bool = typer.Option(False, "--verify-current-sources", help="Also compare eligible originals to recorded publication checksums."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Verify a completed local publication without repair, retry or output mutation."""
    from exceltrust.orchestration.local_batch_verification import LocalBatchVerifier
    from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan
    try:
        report = LocalBatchVerifier(load_config(config)).run(
            load_multi_worksheet_plan(batch_plan), output_directory,
            manifest_sha256=manifest_sha256, verify_current_sources=verify_current_sources,
        )
    except Exception as exc:
        _cloud_error("Local publication verification failed.", type(exc).__name__, json_output)
    if json_output:
        typer.echo(json.dumps(report, allow_nan=False))
    else:
        table = Table(title="ExcelTrust Local Publication Verification")
        table.add_column("Metric")
        table.add_column("Value")
        for key, value in report.items():
            if key not in {"worksheets", "approval_reference"}:
                table.add_row(key.replace("_", " ").title(), Text(str(value)))
        console.print(table)
        if report["worksheets"]:
            worksheets = Table(title="Recorded worksheet evidence")
            for heading in ("Worksheet", "Rows", "Columns", "Sources", "Reports", "Rule gate"):
                worksheets.add_column(heading)
            for sheet in report["worksheets"]:
                worksheets.add_row(Text(sheet["worksheet_id"]), str(sheet["rows"]),
                                   str(sheet["columns"]), str(sheet["source_count"]),
                                   str(sheet["report_count"]), sheet["rule_gate"])
            console.print(worksheets)
        if report["approval_reference"] is not None:
            console.print("Recorded approval SHA-256:", report["approval_reference"]["approval_sha256"])
        console.print("Read-only inspection. No transformation, repair or retry attempted.")
    if not report["passed"]:
        raise typer.Exit(code=2)

def main():

    app()


if __name__ == "__main__":

    main()
