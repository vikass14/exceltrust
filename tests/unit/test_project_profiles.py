"""Reusable profile validation, deterministic binding and private plan export."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from pydantic import ValidationError

from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.multi_worksheet_plan import load_multi_worksheet_plan
from exceltrust.orchestration.project_profiles import (
    MAX_JSON_BYTES, ProjectBindings, ProjectProfile, ProjectProfileError,
    compile_project_profile, describe_profile, initialise_bindings,
    load_project_bindings, load_project_profile, write_binding_template, write_compiled_plan,
)


def profile_payload():
    return {
        "profile_id": "orders_reporting",
        "roles": [
            {"role_id": "standard", "min_files": 1, "max_files": 3},
            {"role_id": "legacy", "min_files": 0, "max_files": 2},
        ],
        "template": {
            "worksheets": [
                {"worksheet_id": "orders", "sheet_name": "Orders", "header_row": 2,
                 "table_layout": {"header_rows": 2},
                 "harmonisation": {"canonical_columns": ["ID", "Jan"], "required_columns": ["ID"]},
                 "duplicate_key_columns": ["ID"], "long_id_columns": ["ID"],
                 "long_value_columns": ["Jan"]},
                {"worksheet_id": "returns", "sheet_name": "Returns"},
            ]
        },
        "worksheet_roles": {
            "orders": {"source_roles": ["standard", "legacy"],
                       "role_layouts": {"legacy": {"sheet_name": "Sales", "header_row": 3}},
                       "role_mappings": {"standard": {"Spend | January": "Jan"},
                                         "legacy": {"Order ID": "ID"}}},
            "returns": {"source_roles": ["standard"]},
        },
    }


class TestProjectProfiles(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = ProjectProfile.model_validate(profile_payload())

    def bindings(self, sources=None, **changes):
        data = initialise_bindings(self.profile).model_dump(mode="json")
        data["sources"] = sources if sources is not None else {
            "standard": ["b.xlsx", "a.xlsx"], "legacy": ["old.xlsx"]
        }
        data.update(changes)
        return ProjectBindings.model_validate(data)

    def compile(self, sources=None):
        return compile_project_profile(self.profile, self.bindings(sources))

    def test_role_expansion_and_explicit_selection(self):
        compiled = self.compile()
        first, second = compiled.plan.worksheets
        self.assertEqual(first.include_sources, ("a.xlsx", "b.xlsx", "old.xlsx"))
        self.assertEqual(second.include_sources, ("a.xlsx", "b.xlsx"))
        self.assertEqual(first.table_layout.header_rows, 2)
        self.assertEqual(first.source_layouts["old.xlsx"].sheet_name, "Sales")
        self.assertIsNone(first.source_layouts["old.xlsx"].table_layout)
        self.assertEqual(first.harmonisation.source_mappings, {
            "a.xlsx": {"Spend | January": "Jan"},
            "b.xlsx": {"Spend | January": "Jan"},
            "old.xlsx": {"Order ID": "ID"},
        })
        self.assertEqual(compiled.plan.select(("old.xlsx", "a.xlsx", "b.xlsx")),
                         {"orders": ("old.xlsx", "a.xlsx", "b.xlsx"), "returns": ("a.xlsx", "b.xlsx")})

    def test_repeat_projects_with_different_names(self):
        a = self.compile()
        b = self.compile({"standard": ["north.xlsx"], "legacy": ["west.xlsx"]})
        self.assertEqual(a.profile_sha256, b.profile_sha256)
        self.assertNotEqual(a.bindings_sha256, b.bindings_sha256)
        self.assertNotEqual(a.batch_plan_hash, b.batch_plan_hash)
        self.assertFalse(self.profile.template.worksheets[0].source_layouts)
        self.assertFalse(self.profile.template.worksheets[0].harmonisation.source_mappings)

    def test_order_independence_and_deterministic_output(self):
        a = self.compile()
        b = self.compile({"legacy": ["old.xlsx"], "standard": ["a.xlsx", "b.xlsx"]})
        self.assertEqual(a.batch_plan_hash, b.batch_plan_hash)
        self.assertEqual(a.bindings_sha256, b.bindings_sha256)
        write_compiled_plan(a, self.root / "a.json")
        write_compiled_plan(b, self.root / "b.json")
        self.assertEqual((self.root / "a.json").read_bytes(), (self.root / "b.json").read_bytes())

    def test_optional_role(self):
        plan = self.compile({"standard": ["one.xlsx"], "legacy": []}).plan
        self.assertEqual(plan.worksheets[0].include_sources, ("one.xlsx",))
        self.assertFalse(plan.worksheets[0].source_layouts)

    def test_empty_selected_worksheet_is_never_all_sources(self):
        payload = profile_payload()
        payload["worksheet_roles"]["returns"]["source_roles"] = ["legacy"]
        self.profile = ProjectProfile.model_validate(payload)
        with self.assertRaisesRegex(ProjectProfileError, "No bound sources"):
            self.compile({"standard": ["one.xlsx"], "legacy": []})

    def test_missing_or_extra_discovered_input_refused_by_existing_plan(self):
        plan = self.compile().plan
        for names in (("a.xlsx", "old.xlsx"), ("a.xlsx", "b.xlsx", "old.xlsx", "unexpected.xlsx")):
            with self.subTest(names=names), self.assertRaises(PipelineError):
                plan.select(names)

    def test_pinned_profile_changes_invalidate_bindings(self):
        b = self.bindings()
        changed = profile_payload()
        changed["template"]["worksheets"][0]["table_layout"]["header_rows"] = 3
        changed = ProjectProfile.model_validate(changed)
        with self.assertRaisesRegex(ProjectProfileError, "fingerprint"):
            compile_project_profile(changed, b)

    def test_profile_id_must_match(self):
        with self.assertRaisesRegex(ProjectProfileError, "fingerprint"):
            compile_project_profile(self.profile, self.bindings(profile_id="other"))

    def test_invalid_binding_role_sets(self):
        for mapping in ({"standard": ["a.xlsx"]},
                        {"standard": ["a.xlsx"], "legacy": [], "extra": []}):
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ProjectProfileError, "every declared role"):
                self.compile(mapping)

    def test_role_min_max(self):
        for mapping in ({"standard": [], "legacy": ["a.xlsx"]},
                        {"standard": ["a.xlsx", "b.xlsx", "c.xlsx", "d.xlsx"], "legacy": []}):
            with self.subTest(mapping=mapping), self.assertRaisesRegex(ProjectProfileError, "count outside"):
                self.compile(mapping)

    def test_batch_max_sources(self):
        payload = profile_payload()
        payload["template"]["max_sources"] = 2
        self.profile = ProjectProfile.model_validate(payload)
        with self.assertRaisesRegex(ProjectProfileError, "count exceeds"):
            self.compile()

    def test_duplicate_and_unsafe_filenames(self):
        for sources in (
            {"standard": ["same.xlsx"], "legacy": ["SAME.xlsx"]},
            {"standard": ["same.xlsx", "same.xlsx"], "legacy": []},
            {"standard": ["../unsafe.xlsx"], "legacy": []},
            {"standard": ["unsafe.xlsm"], "legacy": []},
            {"standard": ["CON.xlsx"], "legacy": []},
            {"standard": [123], "legacy": []},
        ):
            with self.subTest(sources=sources), self.assertRaises(ValidationError):
                self.bindings(sources)

    def assert_bad_profile(self, mutate):
        payload = profile_payload()
        mutate(payload)
        with self.assertRaises(ValidationError):
            ProjectProfile.model_validate(payload)

    def test_unknown_role_and_unused_role(self):
        self.assert_bad_profile(lambda p: p["worksheet_roles"]["orders"]["source_roles"].append("unknown"))
        self.assert_bad_profile(lambda p: p["roles"].append({"role_id": "unused"}))

    def test_duplicate_roles_and_invalid_limits(self):
        self.assert_bad_profile(lambda p: p["roles"].append({"role_id": "legacy"}))
        self.assert_bad_profile(lambda p: p["roles"][0].update(min_files=True))
        self.assert_bad_profile(lambda p: p["roles"][0].update(min_files=4))
        def excessive_minimum(p):
            p["roles"][1]["min_files"] = 1
            p["template"]["max_sources"] = 1

        self.assert_bad_profile(excessive_minimum)
        self.assert_bad_profile(lambda p: p["roles"][0].update(role_id="con"))

    def test_missing_worksheet_role_configuration(self):
        self.assert_bad_profile(lambda p: p["worksheet_roles"].pop("returns"))
        self.assert_bad_profile(lambda p: p["worksheet_roles"].update(unknown={"source_roles": ["standard"]}))

    def test_no_workbook_specific_configuration(self):
        self.assert_bad_profile(lambda p: p["template"]["worksheets"][0].update(include_sources=["a.xlsx"]))
        self.assert_bad_profile(lambda p: p["template"]["worksheets"][0].update(
            source_layouts={"a.xlsx": {"sheet_name": "Other"}}))
        self.assert_bad_profile(lambda p: p["template"]["worksheets"][0]["harmonisation"].update(
            source_mappings={"a.xlsx": {"Other": "ID"}}))

    def test_role_mappings_validate_schema(self):
        self.assert_bad_profile(lambda p: p["worksheet_roles"]["orders"]["role_mappings"]["legacy"].update(
            Another="Unknown"))
        self.assert_bad_profile(lambda p: p["worksheet_roles"]["orders"]["role_mappings"]["legacy"].update(
            Another="ID"))
        self.assert_bad_profile(lambda p: p["worksheet_roles"]["orders"]["role_mappings"]["legacy"].update(
            _source_file="Jan"))
        self.assert_bad_profile(lambda p: p["template"]["worksheets"][0].pop("harmonisation"))
        self.assert_bad_profile(lambda p: p["template"]["worksheets"][0].update(long_value_columns=["Unknown"]))

    def test_mutated_nested_profile_revalidated(self):
        b = self.bindings()
        self.profile.worksheet_roles["orders"].role_mappings["legacy"]["Bad"] = "Bad"
        with self.assertRaises(ProjectProfileError):
            compile_project_profile(self.profile, b)

    def test_mutated_compiled_plan_refused(self):
        result = self.compile()
        result.plan.worksheets[0].harmonisation.source_mappings["old.xlsx"]["Order ID"] = "Jan"
        with self.assertRaisesRegex(ProjectProfileError, "fingerprint"):
            write_compiled_plan(result, self.root / "never.json")
        self.assertFalse((self.root / "never.json").exists())

    def test_guidance_and_summary_do_not_expose_filenames(self):
        report = describe_profile(self.profile)
        self.assertEqual(report["roles"][0]["worksheet_ids"], ["orders", "returns"])
        self.assertFalse(report["workbooks_inspected"])
        compiled = self.compile()
        summary = compiled.summary()
        self.assertEqual(summary["source_count"], 3)
        self.assertEqual(summary["status"], "configuration_validated")
        self.assertFalse(summary["publication_attempted"])
        self.assertNotIn("old.xlsx", json.dumps(summary))

    def test_write_read_binding_draft_and_normal_plan(self):
        draft_file = self.root / "bindings.json"
        write_binding_template(self.profile, draft_file)
        draft = load_project_bindings(draft_file)
        self.assertEqual(draft.profile_sha256, self.profile.fingerprint())
        self.assertEqual(draft.sources, {"standard": (), "legacy": ()})
        self.assertIn(b"\n  ", draft_file.read_bytes())
        compiled = self.compile()
        output = self.root / "plan.json"
        write_compiled_plan(compiled, output)
        reloaded = load_multi_worksheet_plan(output)
        self.assertEqual(reloaded.fingerprint(), compiled.batch_plan_hash)

    def test_never_overwrites_existing_file(self):
        output = self.root / "exists.json"
        output.write_text("preserve this")
        with self.assertRaisesRegex(ProjectProfileError, "already exists"):
            write_binding_template(self.profile, output)
        with self.assertRaisesRegex(ProjectProfileError, "already exists"):
            write_compiled_plan(self.compile(), output)
        self.assertEqual(output.read_text(), "preserve this")

    @skipUnless(os.name == "posix", "POSIX symlink and FIFO tests")
    def test_rejects_links_and_nonregular_input(self):
        path = self.root / "profile.json"
        path.write_text(json.dumps(profile_payload()))
        link = self.root / "link.json"
        link.symlink_to(path)
        with self.assertRaises(ProjectProfileError):
            load_project_profile(link)
        with self.assertRaises(ProjectProfileError):
            write_binding_template(self.profile, link)
        dir_link = self.root / "linkdir"
        dir_link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ProjectProfileError):
            write_binding_template(self.profile, dir_link / "new.json")
        fifo = self.root / "fifo.json"
        os.mkfifo(fifo)
        with self.assertRaises(ProjectProfileError):
            load_project_profile(fifo)

    def test_bounded_json_duplicate_keys_and_nonfinite(self):
        path = self.root / "bad.json"
        for raw in (b'{"roles": [], "roles": []}', b'{"value": NaN}',
                    b'{"nested": {"a": 1, "a": 2}}', b'x' * (MAX_JSON_BYTES + 1)):
            path.write_bytes(raw)
            with self.subTest(length=len(raw)), self.assertRaises(ProjectProfileError):
                load_project_profile(path)
            with self.assertRaises(ProjectProfileError):
                load_project_bindings(path)

    def test_compiled_expansion_limit(self):
        # A small reusable role mapping expands over many source labels.
        payload = profile_payload()
        payload["roles"][0]["max_files"] = 100
        payload["template"]["worksheets"][0]["harmonisation"]["canonical_columns"] += [
            f"V{i}" for i in range(900)]
        payload["worksheet_roles"]["orders"]["role_mappings"]["standard"] = {
            f"Original_{i:04d}": f"V{i}" for i in range(900)}
        self.profile = ProjectProfile.model_validate(payload)
        with self.assertRaisesRegex(ProjectProfileError, "JSON size limit"):
            self.compile({"standard": [f"source_{i}.xlsx" for i in range(100)], "legacy": []})

    def test_example_profile_loads(self):
        path = Path(__file__).resolve().parents[2] / "configs/project_profile.example.json"
        loaded = load_project_profile(path)
        self.assertEqual(loaded.profile_id, "multi_store_reporting")


@skipUnless(all(find_spec(n) for n in ("typer", "rich", "requests", "msal")),
            "Full CLI dependencies unavailable")
class TestProjectProfilesCLI(TestCase):
    def test_guided_cli_and_no_overwrite(self):
        from typer.testing import CliRunner
        from exceltrust.cli import app

        runner = CliRunner()
        with TemporaryDirectory() as temp:
            root = Path(temp)
            profile = root / "profile.json"
            profile.write_text(json.dumps(profile_payload()))
            bindings, plan = root / "bindings.json", root / "plan.json"
            result = runner.invoke(app, ["describe-project-profile", "--profile", str(profile), "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(json.loads(result.output)["profile_id"], "orders_reporting")
            result = runner.invoke(app, ["init-project-bindings", "--profile", str(profile),
                                         "--output", str(bindings), "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            commands = ["compile-project-profile", "--profile", str(profile),
                        "--bindings", str(bindings), "--json"]
            result = runner.invoke(app, commands + ["--output-plan", str(plan)])
            self.assertNotEqual(result.exit_code, 0)
            self.assertFalse(plan.exists())
            data = json.loads(bindings.read_text())
            data["sources"]["standard"] = ["secret_source.xlsx"]
            bindings.write_text(json.dumps(data))
            result = runner.invoke(app, commands)
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertFalse(json.loads(result.output)["plan_written"])
            self.assertFalse(plan.exists())
            result = runner.invoke(app, commands + ["--output-plan", str(plan)])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertNotIn("secret_source.xlsx", result.output)
            self.assertEqual(load_multi_worksheet_plan(plan).fingerprint(),
                             json.loads(result.output)["batch_plan_hash"])
            original = plan.read_bytes()
            result = runner.invoke(app, commands + ["--output-plan", str(plan)])
            self.assertNotEqual(result.exit_code, 0)
            self.assertEqual(plan.read_bytes(), original)
