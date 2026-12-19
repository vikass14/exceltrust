"""Synthetic release verification tests; no network, credentials or uploads."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import stat
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import warnings
import zipfile

from release_tools import check_release as release


PROJECT = {
    "name": "exceltrust", "version": "0.1.0", "requires-python": ">=3.11",
    "dependencies": ["openpyxl", "pandas>=2"],
    "scripts": {"exceltrust": "exceltrust.cli:main"},
}
META = (
    "Metadata-Version: 2.4\n"
    "Name: exceltrust\n"
    "Version: 0.1.0\n"
    "Summary: Test package\n"
    "Requires-Python: >=3.11\n"
    "Requires-Dist: openpyxl\n"
    "Requires-Dist: pandas>=2\n"
    "Description-Content-Type: text/markdown\n\n"
    "# ExcelTrust\nA synthetic test description.\n"
).encode()
DIST_INFO = "exceltrust-0.1.0.dist-info"
SDIST_ROOT = "exceltrust-0.1.0"


class TestReleaseArtifacts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.wheel = self.root / "exceltrust-0.1.0-py3-none-any.whl"
        self.sdist = self.root / "exceltrust-0.1.0.tar.gz"
        self.wheel_files = {name: b"# synthetic module\n" for name in release.REQUIRED_MODULES}
        self.wheel_files.update({
            f"{DIST_INFO}/METADATA": META,
            f"{DIST_INFO}/WHEEL": b"Wheel-Version: 1.0\n",
            f"{DIST_INFO}/RECORD": b"",
            f"{DIST_INFO}/entry_points.txt": b"[console_scripts]\nexceltrust = exceltrust.cli:main\n",
        })
        self.sdist_files = {
            f"{SDIST_ROOT}/src/{name}": b"# synthetic module\n"
            for name in release.REQUIRED_MODULES
        }
        self.sdist_files.update({
            f"{SDIST_ROOT}/PKG-INFO": META,
            f"{SDIST_ROOT}/README.md": b"Test\n",
            f"{SDIST_ROOT}/pyproject.toml": b"# Test metadata\n",
        })
        self.make_wheel()
        self.make_sdist()

    def make_wheel(self):
        with zipfile.ZipFile(self.wheel, "w") as archive:
            for name, contents in self.wheel_files.items():
                archive.writestr(name, contents)

    def make_sdist(self):
        with tarfile.open(self.sdist, "w:gz") as archive:
            for name, contents in self.sdist_files.items():
                item = tarfile.TarInfo(name)
                item.size = len(contents)
                archive.addfile(item, io.BytesIO(contents))

    def verify(self):
        return release.verify_artifacts(PROJECT, self.root)

    def test_valid_artifacts_and_digests(self):
        before = self.wheel.read_bytes(), self.sdist.read_bytes()
        result = self.verify()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["wheel_sha256"], hashlib.sha256(before[0]).hexdigest())
        self.assertEqual(result["sdist_sha256"], hashlib.sha256(before[1]).hexdigest())
        self.assertEqual(before, (self.wheel.read_bytes(), self.sdist.read_bytes()))

    def test_wrong_version(self):
        self.wheel_files[f"{DIST_INFO}/METADATA"] = META.replace(b"0.1.0", b"9.0.0")
        self.make_wheel()
        with self.assertRaisesRegex(release.ReleaseError, "Version mismatch"):
            self.verify()

    def test_missing_long_description(self):
        self.sdist_files[f"{SDIST_ROOT}/PKG-INFO"] = META.partition(b"\n\n")[0] + b"\n\n"
        self.make_sdist()
        with self.assertRaisesRegex(release.ReleaseError, "Long description"):
            self.verify()

    def test_wrong_python_requirement(self):
        self.wheel_files[f"{DIST_INFO}/METADATA"] = META.replace(b">=3.11", b">=3.12")
        self.make_wheel()
        with self.assertRaisesRegex(release.ReleaseError, "Requires-Python mismatch"):
            self.verify()

    def test_dependency_missing_or_extra_only(self):
        for value in (b"", b'Requires-Dist: pandas>=2; extra == "dev"\n'):
            with self.subTest(value=value):
                self.wheel_files[f"{DIST_INFO}/METADATA"] = META.replace(
                    b"Requires-Dist: pandas>=2\n", value
                )
                self.make_wheel()
                with self.assertRaisesRegex(release.ReleaseError, "dependency missing"):
                    self.verify()

    def test_missing_module_in_wheel(self):
        del self.wheel_files["exceltrust/orchestration/local_batch_verification.py"]
        self.make_wheel()
        with self.assertRaisesRegex(release.ReleaseError, "Wheel missing"):
            self.verify()

    def test_missing_module_in_sdist(self):
        del self.sdist_files[f"{SDIST_ROOT}/src/exceltrust/orchestration/project_profiles.py"]
        self.make_sdist()
        with self.assertRaisesRegex(release.ReleaseError, "Source distribution missing"):
            self.verify()

    def test_bad_entry_point(self):
        self.wheel_files[f"{DIST_INFO}/entry_points.txt"] = b"[console_scripts]\n"
        self.make_wheel()
        with self.assertRaisesRegex(release.ReleaseError, "entry point"):
            self.verify()

    def test_multiple_wheels(self):
        (self.root / "extra.whl").write_bytes(self.wheel.read_bytes())
        with self.assertRaisesRegex(release.ReleaseError, "exactly one"):
            self.verify()

    def test_missing_sdist(self):
        self.sdist.unlink()
        with self.assertRaisesRegex(release.ReleaseError, "exactly one"):
            self.verify()

    def test_private_and_unsafe_paths(self):
        for name in (
            "../secret", "/absolute", "exceltrust\\escape", "exceltrust/.env",
            "exceltrust/.env.production", "exceltrust/config.private.yaml",
            "outputs/run/result.json", "exceltrust/source.xlsx", "a/../b",
            "exceltrust/secret.key", "a//b",
        ):
            with self.subTest(name=name):
                self.wheel_files[name] = b"synthetic"
                self.make_wheel()
                with self.assertRaises(release.ReleaseError):
                    self.verify()
                del self.wheel_files[name]

    def test_env_example_allowed(self):
        self.sdist_files[f"{SDIST_ROOT}/.env.example"] = b"PLACEHOLDER="
        self.make_sdist()
        self.assertEqual(self.verify()["status"], "passed")

    def test_zip_link_rejected(self):
        with zipfile.ZipFile(self.wheel, "a") as archive:
            item = zipfile.ZipInfo("exceltrust/linked.py")
            item.create_system = 3
            item.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(item, "target")
        with self.assertRaisesRegex(release.ReleaseError, "linked"):
            self.verify()

    def test_tar_link_rejected(self):
        with tarfile.open(self.sdist, "w:gz") as archive:
            item = tarfile.TarInfo(f"{SDIST_ROOT}/link")
            item.type = tarfile.SYMTYPE
            item.linkname = "/synthetic"
            archive.addfile(item)
        with self.assertRaisesRegex(release.ReleaseError, "linked"):
            self.verify()

    def test_duplicate_zip_members(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with zipfile.ZipFile(self.wheel, "a") as archive:
                archive.writestr("exceltrust/cli.py", b"duplicate")
        with self.assertRaisesRegex(release.ReleaseError, "Duplicate"):
            self.verify()

    def test_case_collision(self):
        self.wheel_files["ExcelTrust/CLI.py"] = b"collision"
        self.make_wheel()
        with self.assertRaisesRegex(release.ReleaseError, "case-colliding"):
            self.verify()

    def test_archive_member_limit(self):
        with patch.object(release, "MAX_MEMBERS", 3):
            with self.assertRaisesRegex(release.ReleaseError, "member limit"):
                self.verify()

    def test_archive_size_limit(self):
        with patch.object(release, "MAX_TOTAL_BYTES", 2):
            with self.assertRaisesRegex(release.ReleaseError, "size limit"):
                self.verify()

    def test_cli_failure_redacted(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = release.main(["--project-root", str(self.root), "--dist-dir", str(self.root)])
        self.assertEqual(code, 1)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["status"], "failed")
        self.assertNotIn(str(self.root), stdout.getvalue())

    def test_read_project_and_cli_success(self):
        (self.root / "pyproject.toml").write_text(
            '[project]\nname="exceltrust"\nversion="0.1.0"\nrequires-python=">=3.11"\n'
            'dependencies=["openpyxl", "pandas>=2"]\n'
            '[project.scripts]\nexceltrust="exceltrust.cli:main"\n', encoding="utf-8",
        )
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = release.main(["--project-root", str(self.root), "--dist-dir", str(self.root)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "passed")


class TestInstalledGate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
        self.site = self.root / "site"
        for name in release.REQUIRED_MODULES:
            path = self.site / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# synthetic module\n")
        self.script = self.root / ("exceltrust.exe" if release.os.name == "nt" else "exceltrust")
        self.script.write_text("# synthetic CLI\n")
        self.dist = SimpleNamespace(
            version="0.1.0", files=release.REQUIRED_MODULES,
            entry_points=[SimpleNamespace(
                group="console_scripts", name="exceltrust", value="exceltrust.cli:main"
            )],
            locate_file=lambda name: self.site / name,
        )
        self.spec = SimpleNamespace(origin=str(self.site / "exceltrust/__init__.py"))
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for obj, name, value in (
            (release.sys, "prefix", str(self.root)),
            (release.sys, "base_prefix", str(self.root / "base")),
            (release.metadata, "distribution", lambda name: self.dist),
            (release.importlib.util, "find_spec", lambda name: self.spec),
            (release.sysconfig, "get_path", lambda name: str(self.root)),
        ):
            self.stack.enter_context(patch.object(obj, name, value))
        self.run = self.stack.enter_context(patch.object(release.subprocess, "run"))
        self.run.return_value = SimpleNamespace(
            returncode=0, stdout="ExcelTrust 0.1.0 --help " + " ".join(release.COMMANDS)
        )

    def test_isolated_smoke_commands(self):
        result = release.verify_installed(PROJECT)
        self.assertEqual(result["cli_commands_verified"], len(release.COMMANDS))
        self.assertEqual(self.run.call_count, len(release.COMMANDS) + 3)
        for call in self.run.call_args_list:
            self.assertFalse(call.kwargs["shell"])
            self.assertNotIn("PYTHONPATH", call.kwargs["env"])
            self.assertNotEqual(Path(call.kwargs["cwd"]), self.root)
        self.assertEqual(self.run.call_args_list[2].args[0][-1], "info")

    def test_source_shadowing_rejected(self):
        self.spec.origin = str(self.root / "checkout/exceltrust/__init__.py")
        with self.assertRaisesRegex(release.ReleaseError, "import does not resolve"):
            release.verify_installed(PROJECT)
        self.run.assert_not_called()

    def test_nonisolated_interpreter_rejected(self):
        with patch.object(release.sys, "base_prefix", str(self.root)):
            with self.assertRaisesRegex(release.ReleaseError, "virtual environment"):
                release.verify_installed(PROJECT)
        self.run.assert_not_called()

    def test_system_packages_rejected(self):
        (self.root / "pyvenv.cfg").write_text("include-system-site-packages = true\n")
        with self.assertRaisesRegex(release.ReleaseError, "system site packages"):
            release.verify_installed(PROJECT)
        self.run.assert_not_called()

    def test_failed_command_refused(self):
        self.run.return_value = SimpleNamespace(returncode=1, stdout="private synthetic value")
        with self.assertRaisesRegex(release.ReleaseError, "smoke check 1 failed"):
            release.verify_installed(PROJECT)

    def test_wrong_cli_version_refused(self):
        self.run.return_value.stdout = "--help " + " ".join(release.COMMANDS)
        with self.assertRaisesRegex(release.ReleaseError, "CLI version mismatch"):
            release.verify_installed(PROJECT)


if __name__ == "__main__":
    unittest.main()
