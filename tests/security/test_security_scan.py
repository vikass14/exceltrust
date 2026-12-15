import sys

from security_tools.scan import (
    build_commands,
    run_command,
    utc_now,
)


def test_utc_timestamp():

    timestamp = utc_now()

    assert timestamp.endswith("+00:00")


def test_build_commands(tmp_path):

    commands = build_commands(tmp_path)

    assert "bandit" in commands
    assert "dependency_audit" in commands
    assert "dependency_consistency" in commands


def test_commands_use_current_python(tmp_path):

    commands = build_commands(tmp_path)

    for command in commands.values():

        assert command[0] == sys.executable


def test_successful_command(tmp_path):

    result = run_command(
        name="successful_test",
        command=[
            sys.executable,
            "-c",
            "print('success')",
        ],
        output_directory=tmp_path,
    )

    assert result["status"] == "passed"

    assert result["return_code"] == 0

    output = (
        tmp_path
        / result["stdout_file"]
    ).read_text()

    assert "success" in output


def test_failed_command(tmp_path):

    result = run_command(
        name="failed_test",
        command=[
            sys.executable,
            "-c",
            "raise SystemExit(2)",
        ],
        output_directory=tmp_path,
    )

    assert result["status"] == "attention_required"

    assert result["return_code"] == 2


def test_command_timeout(tmp_path):

    result = run_command(
        name="timeout_test",
        command=[
            sys.executable,
            "-c",
            "import time; time.sleep(5)",
        ],
        output_directory=tmp_path,
        timeout=1,
    )

    assert result["status"] == "attention_required"

    assert result["error_type"] == "TimeoutExpired"