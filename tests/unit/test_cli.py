"""Command-line interface tests."""

from __future__ import annotations

import pytest
import yaml
from openpyxl import Workbook
from typer.testing import CliRunner

from exceltrust import cli

runner = CliRunner()


def write_config(tmp_path, **processing):

    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir(exist_ok=True)
    destination.mkdir(exist_ok=True)

    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "source": {
                    "type": "local",
                    "local_path": str(source),
                    "extensions": [".xlsx"],
                },
                "destination": {
                    "type": "local",
                    "local_path": str(destination),
                },
                "processing": {
                    "engine": "openpyxl",
                    "recalculate_formulas": False,
                    "allow_cached_formula_values": True,
                    **processing,
                },
            }
        ),
        encoding="utf-8",
    )

    return path, source, destination


def add_workbook(folder, name="data.xlsx", formula=False):

    book = Workbook()
    book.active.append(["ID", "Age"])
    book.active.append(["001", "=20+5" if formula else 25])
    book.save(folder / name)


def test_no_arguments_shows_help():

    result = runner.invoke(cli.app, [])

    assert "Usage" in result.output
    assert "run" in result.output


def test_info_prints_version():

    result = runner.invoke(cli.app, ["info"])

    assert result.exit_code == 0
    assert "ExcelTrust" in result.output


def test_validate_config_accepts_valid_file(tmp_path):

    path, _, _ = write_config(tmp_path)

    result = runner.invoke(cli.app, ["validate-config", "--config", str(path)])

    assert result.exit_code == 0
    assert "Configuration is valid" in result.output


@pytest.mark.parametrize(
    "content",
    ["- just\n- a list\n", "source: {type: sharepoint}\n", ": : :"],
    ids=["not-a-mapping", "incomplete", "malformed"],
)
def test_validate_config_rejects_bad_file(tmp_path, content):

    path = tmp_path / "bad.yaml"
    path.write_text(content, encoding="utf-8")

    result = runner.invoke(cli.app, ["validate-config", "--config", str(path)])

    assert result.exit_code == 1
    assert "Configuration error" in result.output


def test_validate_config_missing_file(tmp_path):

    result = runner.invoke(
        cli.app,
        ["validate-config", "--config", str(tmp_path / "missing.yaml")],
    )

    assert result.exit_code == 1


def test_run_publishes_and_exits_zero(tmp_path):

    path, source, destination = write_config(tmp_path)
    add_workbook(source)

    result = runner.invoke(cli.app, ["run", "--config", str(path)])

    assert result.exit_code == 0, result.output
    assert "Published Files" in result.output
    assert list(destination.rglob("values_only/*.xlsx"))


def test_run_exits_two_when_a_file_is_not_published(tmp_path):

    path, source, _ = write_config(tmp_path)
    add_workbook(source, "good.xlsx")
    add_workbook(source, "uncached.xlsx", formula=True)

    result = runner.invoke(cli.app, ["run", "--config", str(path)])

    assert result.exit_code == 2, result.output


def test_run_exits_one_when_nothing_to_process(tmp_path):

    path, _, _ = write_config(tmp_path)

    result = runner.invoke(cli.app, ["run", "--config", str(path)])

    assert result.exit_code == 1
    assert "Pipeline error" in result.output


def test_run_exits_three_when_reporting_fails(tmp_path, monkeypatch):

    path, source, _ = write_config(tmp_path)
    add_workbook(source)

    class FakePipeline:

        def __init__(self, settings):
            pass

        def run(self):
            return {
                "run_id": "r",
                "discovered_files": 1,
                "processed_files": 1,
                "unprocessed_files": 0,
                "published_files": 1,
                "failed_files": 0,
                "rejected_files": 0,
                "output_directory": "out",
                "reporting": {"status": "failed", "error_type": "OSError"},
            }

    monkeypatch.setattr(cli, "ExcelTrustPipeline", FakePipeline)

    result = runner.invoke(cli.app, ["run", "--config", str(path)])

    assert result.exit_code == 3
    assert "Report generation failed" in result.output


def test_main_entry_point(monkeypatch):

    called = []
    monkeypatch.setattr(cli, "app", lambda: called.append(True))

    cli.main()

    assert called == [True]
