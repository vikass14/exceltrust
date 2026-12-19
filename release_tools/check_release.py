"""Read-only package and isolated-installation gates (no uploads)."""

from __future__ import annotations

import argparse
import configparser
from email import policy
from email.parser import BytesParser
import hashlib
import importlib.metadata as metadata
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess  # nosec B404 -- local, fixed CLI smoke commands only
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
import zipfile

MAX_MEMBERS = 50_000
MAX_TOTAL_BYTES = 1_000_000_000
MAX_METADATA_BYTES = 2_000_000

REQUIRED_MODULES = (
    "exceltrust/__init__.py",
    "exceltrust/cli.py",
    "exceltrust/config.py",
    "exceltrust/pipeline.py",
    "exceltrust/orchestration/assessment_evidence.py",
    "exceltrust/orchestration/project_profiles.py",
    "exceltrust/orchestration/workbook_compatibility.py",
    "exceltrust/orchestration/local_multi_batch.py",
    "exceltrust/orchestration/local_batch_verification.py",
    "exceltrust/orchestration/cloud_multi_batch_execution.py",
    "exceltrust/orchestration/cloud_recovery.py",
)
COMMANDS = (
    "info", "validate-config", "run", "recover", "preflight",
    "preview-cloud", "publish-cloud", "publish-cloud-batch",
    "publish-cloud-multi-batch", "recover-cloud", "run-local-multi-batch",
    "describe-project-profile", "init-project-bindings",
    "compile-project-profile", "assess-workbooks", "approve-assessment",
    "verify-local-multi-batch",
)
PRIVATE_DIRS = {
    ".git", ".venv", ".exceltrust", ".pytest_cache", "__pycache__",
    "outputs", "dist", "build", "htmlcov", "synthetic_data",
}
PRIVATE_SUFFIXES = (
    ".xlsx", ".xls", ".xlsm", ".xlsb", ".ods", ".p12", ".pfx",
    ".pem", ".key", ".zip", ".whl", ".tar.gz",
)


class ReleaseError(RuntimeError):
    """A release gate did not pass."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ReleaseError(message)


def canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def read_project(root: Path) -> dict:
    with (root / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]
    require(canonical_name(project["name"]) == "exceltrust", "Unexpected project name.")
    require(isinstance(project.get("version"), str), "Static project version required.")
    require(bool(project.get("requires-python")), "Requires-Python is missing.")
    require(
        project.get("scripts", {}).get("exceltrust") == "exceltrust.cli:main",
        "Project CLI entry point is missing or incorrect.",
    )
    return project


def check_member(name: str) -> str:
    """Reject unsafe or private archive paths without extracting any files."""
    name = name.rstrip("/")
    parts = name.split("/")
    require(
        bool(name) and not any(part in {"", ".", ".."} for part in parts)
        and not re.search(r"[\\:\x00-\x1f\x7f]", name),
        "Unsafe archive path.",
    )
    require(len(PurePosixPath(name).parts) == len(parts), "Noncanonical archive path.")
    lower = [part.lower() for part in parts]
    require(not PRIVATE_DIRS.intersection(lower), "Generated/private directory in package.")
    require(
        not any(part == ".env" or (part.startswith(".env.") and part != ".env.example")
                or ".private." in part or part in {".coverage", "credentials.json"}
                for part in lower),
        "Private configuration or credentials filename in package.",
    )
    require(not lower[-1].endswith(PRIVATE_SUFFIXES), "Unexpected data/archive in package.")
    return name


def inventory(entries) -> set[str]:
    names = set()
    files = set()
    total = 0
    for count, (name, size, regular) in enumerate(entries, 1):
        require(count <= MAX_MEMBERS, "Archive member limit exceeded.")
        name = check_member(name)
        key = name.casefold()
        require(key not in names, "Duplicate or case-colliding archive member.")
        names.add(key)
        require(size >= 0, "Invalid archive member size.")
        total += size
        require(total <= MAX_TOTAL_BYTES, "Archive size limit exceeded.")
        if regular:
            files.add(name)
    return files


def zip_entries(archive):
    for item in archive.infolist():
        mode = stat.S_IFMT(item.external_attr >> 16)
        require(
            mode in {0, stat.S_IFREG, stat.S_IFDIR},
            "Nonregular or linked wheel member.",
        )
        require(not item.flag_bits & 1, "Encrypted wheel member.")
        yield item.filename, item.file_size, not item.is_dir()


def tar_entries(archive):
    for item in archive:
        require(item.isfile() or item.isdir(), "Nonregular or linked sdist member.")
        yield item.name, item.size, item.isfile()


def dependency_name(requirement: str) -> str:
    match = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", requirement)
    require(match is not None, "Invalid dependency metadata.")
    return canonical_name(match.group(1))


def check_metadata(raw: bytes, project: dict) -> None:
    require(len(raw) <= MAX_METADATA_BYTES, "Package metadata is too large.")
    parsed = BytesParser(policy=policy.default).parsebytes(raw)
    for field in ("Name", "Version", "Requires-Python"):
        require(len(parsed.get_all(field, [])) == 1, f"Missing or duplicate {field}.")
    require(canonical_name(parsed["Name"]) == canonical_name(project["name"]), "Name mismatch.")
    require(parsed["Version"] == project["version"], "Version mismatch.")
    require(
        re.sub(r"\s+", "", parsed["Requires-Python"])
        == re.sub(r"\s+", "", project["requires-python"]),
        "Requires-Python mismatch.",
    )
    require(bool(parsed["Summary"] and parsed["Summary"].strip()), "Summary missing.")
    description = parsed.get_payload()
    require(isinstance(description, str) and bool(description.strip()), "Long description missing.")
    require(bool(parsed["Description-Content-Type"]), "Description content type missing.")
    required = {dependency_name(item) for item in project.get("dependencies", [])}
    # Extra-only dependencies must not masquerade as mandatory dependencies.
    declared = {
        dependency_name(item) for item in parsed.get_all("Requires-Dist", [])
        if not re.search(r"\bextra\b", item.partition(";")[2])
    }
    require(required <= declared, "Required dependency missing from package metadata.")


def check_script(raw: bytes) -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(raw.decode("utf-8"))
    require(
        parser.get("console_scripts", "exceltrust", fallback="") == "exceltrust.cli:main",
        "Wheel CLI entry point missing or incorrect.",
    )


def wheel_check(path: Path, project: dict) -> None:
    with zipfile.ZipFile(path) as archive:
        files = inventory(zip_entries(archive))
        require(set(REQUIRED_MODULES) <= files, "Wheel missing required ExcelTrust modules.")
        records = [
            name for name in files if name.count("/") == 1
            and name.endswith(".dist-info/METADATA")
        ]
        require(len(records) == 1, "Expected exactly one wheel metadata record.")
        record = records[0]
        prefix = record.rsplit("/", 1)[0]
        for name in ("METADATA", "WHEEL", "RECORD", "entry_points.txt"):
            require(f"{prefix}/{name}" in files, "Incomplete wheel metadata.")
        for name in (record, f"{prefix}/entry_points.txt"):
            require(archive.getinfo(name).file_size <= MAX_METADATA_BYTES, "Metadata size limit.")
        check_metadata(archive.read(record), project)
        check_script(archive.read(f"{prefix}/entry_points.txt"))
        require(archive.testzip() is None, "Wheel integrity check failed.")


def sdist_check(path: Path, project: dict) -> None:
    with tarfile.open(path, "r:gz") as archive:
        files = inventory(tar_entries(archive))
        roots = {name.split("/", 1)[0] for name in files}
        require(len(roots) == 1, "Expected a single source distribution root.")
        root = next(iter(roots))
        require(root == f'exceltrust-{project["version"]}', "Sdist root mismatch.")
        required = {f"{root}/src/{name}" for name in REQUIRED_MODULES}
        required.update(f"{root}/{name}" for name in ("README.md", "pyproject.toml", "PKG-INFO"))
        require(required <= files, "Source distribution missing required files.")
        record = archive.getmember(f"{root}/PKG-INFO")
        require(record.size <= MAX_METADATA_BYTES, "Metadata size limit.")
        stream = archive.extractfile(record)
        require(stream is not None, "Missing source distribution metadata.")
        with stream:
            check_metadata(stream.read(MAX_METADATA_BYTES + 1), project)


def verify_artifacts(project: dict, directory: Path) -> dict:
    require(directory.is_dir(), "Distribution directory is missing.")
    wheels = sorted(directory.glob("*.whl"))
    sdists = sorted(directory.glob("*.tar.gz"))
    require(len(wheels) == len(sdists) == 1, "Expected exactly one wheel and one sdist.")
    for path in wheels + sdists:
        require(path.is_file() and not path.is_symlink(), "Artifact must be a regular file.")
    version = project["version"]
    require(wheels[0].name.startswith(f"exceltrust-{version}-"), "Wheel filename mismatch.")
    require(sdists[0].name == f"exceltrust-{version}.tar.gz", "Sdist filename mismatch.")
    wheel_check(wheels[0], project)
    sdist_check(sdists[0], project)

    def digest(path):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "status": "passed", "mode": "artifacts", "version": project["version"],
        "wheel": wheels[0].name, "sdist": sdists[0].name,
        "wheel_sha256": digest(wheels[0]), "sdist_sha256": digest(sdists[0]),
    }


def verify_installed(project: dict) -> dict:
    prefix = Path(sys.prefix).resolve()
    require(sys.prefix != sys.base_prefix, "Run this check in a fresh virtual environment.")
    config = (prefix / "pyvenv.cfg").read_text(encoding="utf-8")
    require(
        bool(re.search(r"^include-system-site-packages\s*=\s*false\s*$", config, re.M | re.I)),
        "Virtual environment must exclude system site packages.",
    )
    dist = metadata.distribution("exceltrust")
    require(dist.version == project["version"], "Installed version mismatch.")
    require(
        any(ep.group == "console_scripts" and ep.name == "exceltrust"
            and ep.value == "exceltrust.cli:main" for ep in dist.entry_points),
        "Installed CLI entry point mismatch.",
    )
    recorded_files = {str(item).replace(os.sep, "/") for item in (dist.files or [])}
    require(set(REQUIRED_MODULES) <= recorded_files, "Installed package missing required modules.")
    for name in REQUIRED_MODULES:
        installed = Path(dist.locate_file(name)).resolve()
        require(installed.is_relative_to(prefix) and installed.is_file(), "Nonisolated install.")
    spec = importlib.util.find_spec("exceltrust")
    expected = Path(dist.locate_file("exceltrust/__init__.py")).resolve()
    require(
        spec is not None and spec.origin is not None and Path(spec.origin).resolve() == expected,
        "ExcelTrust import does not resolve to installed package.",
    )
    script = Path(sysconfig.get_path("scripts")) / (
        "exceltrust.exe" if os.name == "nt" else "exceltrust"
    )
    require(script.is_file() and script.resolve().is_relative_to(prefix), "Installed CLI missing.")
    env = os.environ.copy()
    for name in ("PYTHONPATH", "PYTHONHOME"):
        env.pop(name, None)
    env["PYTHONNOUSERSITE"] = "1"
    env["COLUMNS"] = "160"
    env["NO_COLOR"] = "1"
    with tempfile.TemporaryDirectory(prefix="exceltrust-release-") as directory:
        # Fixed executable and fixed arguments: no shell or user-supplied command strings.
        commands = [[sys.executable, "-I", "-m", "pip", "check"], [str(script), "--help"]]
        commands.append([str(script), "info"])
        commands += [[str(script), command, "--help"] for command in COMMANDS]
        for index, command in enumerate(commands):
            result = subprocess.run(  # nosec B603
                command, cwd=directory, env=env, capture_output=True,
                text=True, timeout=120, check=False, shell=False,
            )
            require(result.returncode == 0, f"Installed smoke check {index + 1} failed.")
            if index == 1:
                require(all(name in result.stdout for name in COMMANDS), "CLI command missing.")
            elif index == 2:
                require(f"ExcelTrust {dist.version}" in result.stdout, "CLI version mismatch.")
            elif index >= 3:
                require("--help" in result.stdout, "Subcommand help missing.")
    return {
        "status": "passed", "mode": "installed", "version": dist.version,
        "python": ".".join(map(str, sys.version_info[:3])),
        "cli_commands_verified": len(COMMANDS),
        "dependency_consistency": "passed",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parents[1])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dist-dir", type=Path)
    mode.add_argument("--installed", action="store_true")
    args = parser.parse_args(argv)
    try:
        project = read_project(args.project_root)
        report = verify_installed(project) if args.installed else verify_artifacts(project, args.dist_dir)
    except (ReleaseError, OSError, ValueError, KeyError, LookupError, RuntimeError,
            configparser.Error, zipfile.BadZipFile, tarfile.TarError,
            subprocess.SubprocessError) as exc:
        # Do not dump package paths, metadata, environment variables or subprocess output.
        error = str(exc) if isinstance(exc, ReleaseError) else type(exc).__name__
        print(json.dumps({"status": "failed", "reason": error}, indent=2))
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
