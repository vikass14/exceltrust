"""Phase 14.7.7: exercise the real batch, Graph client and provider connectors.

Only authentication settings, token acquisition, and HTTP responses are
simulated. Tests never create an actual network connection or use credentials.
"""
from collections import Counter
from copy import deepcopy
from importlib.util import find_spec
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree import ElementTree
from zipfile import ZipFile

import requests
from openpyxl import Workbook, load_workbook

from exceltrust.authentication.token_manager import TokenManager
from exceltrust.config import PipelineConfig
from exceltrust.connectors.graph_client import GraphClient
from exceltrust.connectors.onedrive import OneDriveConnector
from exceltrust.connectors.sharepoint import SharePointConnector
from exceltrust.exceptions import PipelineError
from exceltrust.orchestration.cloud_batch_execution import CloudBatchPublicationExecutor
from exceltrust.orchestration.cloud_batch_plan import CloudBatchPlan, load_batch_plan
from exceltrust.orchestration.cloud_multi_batch_execution import CloudMultiBatchPublicationExecutor
from exceltrust.orchestration.multi_worksheet_plan import MultiWorksheetPlan
from exceltrust.orchestration.cloud_inspection import CloudRunInspector
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal, DERIVED_TARGETS
from exceltrust.orchestration.cloud_recovery import CloudRecoveryInspector

TOKEN = "synthetic-offline-token"
GRAPH = "https://graph.microsoft.com/v1.0"
STORAGE = "https://synthetic.sharepoint.com"


def workbook_bytes(*, alternative=False, formula=False, cached=True, notes=True,
                   missing_sheet=False, large=False):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Other" if missing_sheet else "Data"
    sheet.append(["Identifier" if alternative else "ID", "Score", "Flag", "Label"])
    sheet.append(["001", 10, False, "Exact"])
    sheet.append(["002" if not alternative else "001", 0, True, "Different"])
    calculation = workbook.create_sheet("Calculation")
    calculation["A1"] = "=5+5" if formula else 10
    if notes:
        note = workbook.create_sheet("Notes")
        note["A1"] = "Synthetic note"
        note["B2"] = "literal = text"
    if large:
        other = workbook.create_sheet("Extra")
        for n in range(12500):
            other.append([sha256(str(n).encode("ascii")).hexdigest()])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    data = stream.getvalue()
    if not (formula and cached):
        return data
    # Simulate a saved Excel formula cache in a known synthetic workbook.
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    output = BytesIO()
    with ZipFile(BytesIO(data), "r") as source, ZipFile(output, "w") as target:
        for entry in source.infolist():
            content = source.read(entry.filename)
            if entry.filename == "xl/worksheets/sheet2.xml":
                tree = ElementTree.fromstring(content)
                cell = tree.find(f".//{namespace}c[@r='A1']")
                assert cell is not None and cell.find(namespace + "f") is not None
                value = cell.find(namespace + "v")
                if value is None:
                    value = ElementTree.SubElement(cell, namespace + "v")
                value.text = "10"
                content = ElementTree.tostring(tree, encoding="utf-8")
            target.writestr(entry, content)
    return output.getvalue()


class SyntheticAuthenticator:
    def __init__(self):
        self.calls = 0

    def acquire_token(self, **kwargs):
        self.calls += 1
        return {"access_token": TOKEN, "token_type": "Bearer", "expires_in": 3600}


class FakeResponse:
    def __init__(self, status, payload=None, content=b"", headers=None):
        self.status_code = status
        self.payload = payload
        self.content = content
        self.headers = headers or {}
        self.closed = False

    def json(self):
        assert not self.closed
        return deepcopy(self.payload)

    def iter_content(self, chunk_size):
        assert not self.closed
        for offset in range(0, len(self.content), chunk_size):
            yield self.content[offset:offset + chunk_size]

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class SimulatedBatchHTTP:
    """Synthetic service state. Verifies request policy at every HTTP boundary."""

    def __init__(self, config):
        self.config = config
        self.root = Path(config.orchestration.working_directory)
        self.source_drive = config.source.drive_id
        self.source_parent = config.source.folder_item_id
        self.output_drive = self.source_drive if config.destination.use_source_folder else config.destination.drive_id
        self.output_parent = self.source_parent if config.destination.use_source_folder else config.destination.folder_item_id
        self.items = {}
        self.contents = {}
        self.uploads = {}
        self.downloads = {}
        self.mutations = []
        self.readbacks = []
        self.requests = []
        self.pages = 0
        self.close_count = 0
        self.serial = 0
        self.fault = None
        self.fault_name = "duplicates.xlsx"
        self.redirect_downloads = True
        self.authenticator = SyntheticAuthenticator()
        self.folder(self.source_drive, self.source_parent, "Input", "drive-root")
        if not config.destination.use_source_folder:
            self.folder(self.output_drive, self.output_parent, "Output", "drive-root")

    def new_id(self, prefix):
        self.serial += 1
        return f"{prefix}-{self.serial}"

    def folder(self, drive, item_id, name, parent):
        self.items[drive, item_id] = {
            "id": item_id, "name": name, "folder": {},
            "parentReference": {"driveId": drive, "id": parent},
        }

    def file(self, drive, item_id, name, parent, content):
        item = {
            "id": item_id, "name": name, "size": len(content), "file": {},
            "eTag": f'"version-{item_id}"',
            "parentReference": {"driveId": drive, "id": parent},
        }
        self.items[drive, item_id] = item
        self.contents[drive, item_id] = content
        return item

    def add_source(self, name, content):
        self.file(self.source_drive, self.new_id("source"), name, self.source_parent, content)

    def outputs(self):
        return {self.items[key]["name"]: content for key, content in self.contents.items()
                if key[1].startswith("output-")}

    def journals(self):
        return sorted(self.root.glob("cloud-publications/*/*/journal.sqlite"))

    def claim(self, drive, parent, name, kind):
        active = [path for path in self.journals() if not (path.parent / "complete.json").exists()]
        assert len(active) == 1, "Mutation outside a single active journal"
        path = active[0]
        journal = CloudPublicationJournal(path, path.parent.name, path.parent.parent.name)
        records = journal.records()
        current = [record.intent for record in records if record.status == "attempting"]
        assert len(current) == 1
        intent = current[0]
        roles = {filename: role for role, (_, filename) in DERIVED_TARGETS.items()}
        multi = journal.multi_batch_summary()
        local_role_filename = name.split("__", 1)[-1] if multi is not None else name
        parent_name = self.items[drive, parent]["name"]
        expected_kind = (
            "derived_file" if kind == "file" and local_role_filename in roles
            and (multi is None or parent_name != "values") else kind
        )
        assert (intent.drive_id, intent.parent_id, intent.name, intent.kind) == (
            drive, parent, name, expected_kind
        )
        if expected_kind == "derived_file":
            assert intent.artifact_role == roles[local_role_filename]
            values = [r.intent.source for r in records if r.intent.kind == "file" and r.status == "verified"]
            if multi is None:
                assert set(values) == set(intent.sources)
            else:
                assert intent.worksheet_id == parent_name
                sheet = next(s for s in multi["worksheets"] if s["worksheet_id"] == parent_name)
                assert len(intent.sources) == sheet["source_count"]
                assert set(intent.sources).issubset(values)
            assert len(values) == self.number_of_sources()
            assert intent.batch_plan_hash
        return intent

    def number_of_sources(self):
        return sum(key[1].startswith("source-") for key in self.contents)

    def unique(self, drive, parent, name):
        assert not any(key[0] == drive and item["parentReference"]["id"] == parent
                       and item["name"].casefold() == name.casefold()
                       for key, item in self.items.items()), "Overwrite attempted"

    def graph_request(self, method, url, *, headers, timeout, allow_redirects, verify, **kwargs):
        assert allow_redirects is False and verify is True
        assert headers.get("Authorization") == f"Bearer {TOKEN}"
        assert timeout == self.config.network.timeout_seconds
        parts = urlsplit(url)
        assert parts.scheme == "https" and parts.netloc == "graph.microsoft.com"
        assert parts.path.startswith("/v1.0/")
        endpoint = parts.path[len("/v1.0"):]
        match = re.fullmatch(r"/drives/([^/]+)/items/([^/:]+)(.*)", endpoint)
        assert match is not None, endpoint
        drive, item_id, suffix = (unquote(match.group(1)), unquote(match.group(2)), match.group(3))
        self.requests.append((method, suffix))
        if (drive, item_id) not in self.items:
            return FakeResponse(404)
        if method == "GET":
            if suffix == "":
                return FakeResponse(200, self.items[drive, item_id])
            if suffix == "/children":
                self.pages += 1
                self_items = [item for key, item in self.items.items()
                              if key[0] == drive and item["parentReference"]["id"] == item_id]
                page = int(parse_qs(parts.query).get("page", ["1"])[0])
                payload = {"value": self_items[page - 1:page]}
                if page < len(self_items):
                    payload["@odata.nextLink"] = (
                        "https://untrusted.invalid/page" if self.fault == "unsafe_page"
                        else f"{GRAPH}{endpoint}?page={page + 1}"
                    )
                return FakeResponse(200, payload)
            if suffix == "/content":
                assert kwargs.get("stream") is True
                key = (drive, item_id)
                content = self.contents[key]
                name = self.items[key]["name"]
                if item_id.startswith("source-") and self.fault == "change_on_download":
                    self.items[key]["eTag"] = '"changed"'
                if item_id.startswith("output-"):
                    self.readbacks.append(name)
                    if self.fault == "readback" and name == self.fault_name:
                        content = bytes([content[0] ^ 1]) + content[1:]
                if self.redirect_downloads:
                    location = f"{STORAGE}/downloads/{self.new_id('read')}?signed=synthetic"
                    self.downloads[location] = content
                    return FakeResponse(302, headers={"Location": location})
                return FakeResponse(200, content=content)
            raise AssertionError("Unexpected GET endpoint")
        assert method == "POST"
        body = kwargs["json"]
        if suffix == "/children":
            name = body["name"]
            assert body["@microsoft.graph.conflictBehavior"] == "fail"
            self.claim(drive, item_id, name, "folder")
            self.unique(drive, item_id, name)
            new_id = self.new_id("folder")
            self.folder(drive, new_id, name, item_id)
            self.mutations.append(("folder", name))
            return FakeResponse(201, self.items[drive, new_id])
        match = re.fullmatch(r":/([^/]+):/createUploadSession", suffix)
        assert match is not None
        name = unquote(match.group(1))
        assert body["item"]["name"] == name and body["item"]["@microsoft.graph.conflictBehavior"] == "fail"
        intent = self.claim(drive, item_id, name, "file")
        self.unique(drive, item_id, name)
        self.mutations.append(("session", name))
        if self.fault == "session_503" and name == self.fault_name:
            return FakeResponse(503)
        location = f"{STORAGE}/uploads/{self.new_id('session')}?signed=synthetic"
        if self.fault == "unsafe_upload" and name == self.fault_name:
            location = "https://untrusted.invalid/upload"
        self.uploads[location] = {
            "drive": drive, "parent": item_id, "name": name, "size": intent.expected_size,
            "checksum": intent.expected_checksum, "data": bytearray(), "committed": False, "chunks": 0,
        }
        return FakeResponse(200, {"uploadUrl": location})

    def storage_policy(self, session, url, allow_redirects, verify):
        assert not session.trust_env
        assert allow_redirects is False and verify is True
        assert url.startswith(STORAGE + "/")

    def storage(self):
        graph = self

        class Session:
            trust_env = True

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return None

            def get(self, url, *, stream, timeout, allow_redirects, verify):
                graph.storage_policy(self, url, allow_redirects, verify)
                assert stream is True and timeout == graph.config.network.timeout_seconds
                return FakeResponse(200, content=graph.downloads[url])

            def put(self, url, *, data, headers, timeout, allow_redirects, verify):
                graph.storage_policy(self, url, allow_redirects, verify)
                assert timeout == graph.config.network.timeout_seconds
                assert set(headers) == {"Content-Length", "Content-Range"}
                upload = graph.uploads[url]
                drive, parent, name = upload["drive"], upload["parent"], upload["name"]
                assert upload["committed"] is False
                graph.claim(drive, parent, name, "file")
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers["Content-Range"])
                assert match is not None
                start, end, total = map(int, match.groups())
                assert start == len(upload["data"]) and end - start + 1 == len(data)
                assert total == upload["size"] and int(headers["Content-Length"]) == len(data)
                upload["data"].extend(data)
                upload["chunks"] += 1
                if end + 1 < total:
                    return FakeResponse(202, {"nextExpectedRanges": [f"{end + 1}-"]})
                content = bytes(upload["data"])
                assert len(content) == total and sha256(content).hexdigest() == upload["checksum"]
                graph.unique(drive, parent, name)
                item = graph.file(drive, graph.new_id("output"), name, parent, content)
                upload["committed"] = True
                graph.mutations.append(("file", name))
                if name == graph.fault_name:
                    if graph.fault == "lost_commit":
                        raise requests.exceptions.Timeout("Synthetic lost response")
                    if graph.fault == "move_folder":
                        graph.items[drive, parent]["parentReference"]["id"] = "unexpected-parent"
                    if graph.fault == "change_source":
                        key = next(key for key in graph.contents if key[1].startswith("source-"))
                        graph.items[key]["eTag"] = '"changed-during-publication"'
                return FakeResponse(201, item)

            def delete(self, url, *, timeout, allow_redirects, verify):
                graph.storage_policy(self, url, allow_redirects, verify)
                upload = graph.uploads[url]
                assert not upload["committed"], "Committed output deletion attempted"
                graph.mutations.append(("cancel", upload["name"]))
                return FakeResponse(204)

        return Session()

    def graph_session(self):
        graph = self

        class HTTPSession:
            def request(self, *args, **kwargs):
                return graph.graph_request(*args, **kwargs)

            def close(self):
                graph.close_count += 1
                if graph.fault == "close":
                    raise OSError("Synthetic close failure")

        return HTTPSession()

    def connector(self, config):
        # Nest the patch only during GraphClient construction; subsequent
        # preauthenticated storage sessions use the separate storage double.
        with patch("exceltrust.connectors.graph_client.requests.Session",
                   return_value=self.graph_session()):
            client = GraphClient(TokenManager(self.authenticator), config.network)
        cls = OneDriveConnector if config.source.type.value == "onedrive" else SharePointConnector
        return cls(config.source, config.destination, client, config.security)


@unittest.skipUnless(os.name == "posix", "Private journal requires POSIX")
class TestCloudBatchGraphEndToEnd(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "private"
        self.root.mkdir(mode=0o700)
        # Real static preflight runs. Substitute only credential availability,
        # and guard accidental authenticated HTTP traffic.
        auth = patch("exceltrust.validation.preflight.load_authentication_settings", return_value=object())
        network = patch("requests.sessions.Session.request", side_effect=AssertionError("Live HTTP prohibited"))
        auth.start()
        network.start()
        self.addCleanup(auth.stop)
        self.addCleanup(network.stop)

    def config(self, provider="onedrive", same_folder=False):
        return PipelineConfig.model_validate({
            "source": {"type": provider, "drive_id": "source-drive", "folder_item_id": "source-anchor",
                       "extensions": [".xlsx"], "recursive": False},
            "destination": {"type": provider, "use_source_folder": same_folder,
                            **({} if same_folder else {"drive_id": "output-drive", "folder_item_id": "output-anchor"}),
                            "timestamped_folder": True, "overwrite": False,
                            "filename_suffix": "_values_only", "folder_prefix": "BATCH"},
            "processing": {"engine": "openpyxl", "values_only": True, "recalculate_formulas": False,
                           "allow_cached_formula_values": True, "max_workers": 1},
            "orchestration": {"working_directory": str(self.root), "skip_duplicate_content": False,
                              "failure_policy": "continue"},
            "network": {"max_retries": 2, "upload_chunk_size": 320 * 1024},
        })

    def plan(self, **changes):
        return CloudBatchPlan.model_validate({
            "sheet_name": "Data", "duplicate_key_columns": ["ID"],
            "long_id_columns": ["ID"], "long_value_columns": ["Score", "Flag"],
            "notes_sheets": ["Notes"], "require_notes": True, **changes,
        })

    def setup_graph(self, provider="onedrive", same_folder=False, **workbook_changes):
        config = self.config(provider, same_folder)
        graph = SimulatedBatchHTTP(config)
        graph.add_source("first.xlsx", workbook_bytes(**workbook_changes))
        graph.add_source("second.xlsx", workbook_bytes(**workbook_changes))
        return config, graph

    def run_batch(self, config, graph, plan=None, *, confirm=True):
        executor = CloudBatchPublicationExecutor(config, connector_factory=graph.connector)
        with patch("exceltrust.connectors.graph_drive.requests.Session", side_effect=graph.storage):
            return executor.run(plan or self.plan(), confirm_publication=confirm)

    def journal(self, config, graph, summary):
        path = self.root / "cloud-publications" / config.configuration_hash() / summary["run_id"] / "journal.sqlite"
        return CloudPublicationJournal(path, summary["run_id"], config.configuration_hash())

    def rows(self, content, sheet):
        with BytesIO(content) as stream:
            book = load_workbook(stream, read_only=True, data_only=False)
            try:
                return list(book[sheet].values)
            finally:
                book.close()

    def metrics(self, content):
        return dict(self.rows(content, "summary")[1:])

    def assert_clean_workspace(self):
        self.assertEqual(list(self.root.rglob("*.xlsx")), [])
        self.assertFalse(list(self.root.glob("run_*")))

    def assert_success(self, config, graph, summary, plan):
        self.assertTrue(summary["passed"], summary)
        self.assertEqual(summary["published_values_files"], 2)
        self.assertEqual(summary["published_derived_files"], 7)
        self.assertTrue(summary["journal_completed"])
        self.assertTrue(summary["workspace_cleanup_verified"])
        self.assertEqual(summary["batch_plan_hash"], plan.fingerprint())
        self.assertEqual(graph.close_count, 1)
        self.assertEqual(graph.authenticator.calls, 1)
        names = {"first_values_only.xlsx", "second_values_only.xlsx",
                 *(name for _, name in DERIVED_TARGETS.values())}
        self.assertEqual(set(graph.outputs()), names)
        self.assertEqual(Counter(kind for kind, _ in graph.mutations),
                         {"folder": 7, "session": 9, "file": 9})
        self.assertEqual(Counter(graph.readbacks), {name: 1 for name in names})
        self.assertGreaterEqual(graph.pages, 2)
        journal = self.journal(config, graph, summary)
        self.assertEqual(len(journal.records()), 16)
        self.assertTrue((journal.path.parent / "complete.json").exists())
        for record in journal.records():
            self.assertEqual(record.status, "verified")
            if record.intent.kind in {"file", "derived_file"}:
                receipt = record.receipt
                stored = graph.contents[receipt.drive_id, receipt.item_id]
                self.assertEqual(receipt.sha256, sha256(stored).hexdigest())
                self.assertEqual(receipt.size_bytes, len(stored))
                item = graph.items[receipt.drive_id, receipt.item_id]
                self.assertEqual(item["parentReference"]["id"], receipt.parent_id)
                if record.intent.kind == "derived_file":
                    intent = record.intent
                    self.assertEqual(intent.batch_plan_hash, plan.fingerprint())
                    self.assertEqual(len(intent.sources), 2)
                    self.assertEqual(receipt.source_checksum, intent.lineage_checksum)
                    expected_folder, expected_name = DERIVED_TARGETS[intent.artifact_role]
                    self.assertEqual(item["name"], expected_name)
                    self.assertEqual(graph.items[receipt.drive_id, receipt.parent_id]["name"], expected_folder)
                    for source in intent.sources:
                        self.assertEqual(source.sha256, sha256(graph.contents[source.drive_id, source.item_id]).hexdigest())
        self.assertFalse(CloudRunInspector(self.root, config.configuration_hash()).inspect()["review_required"])
        self.assert_clean_workspace()

    def assert_prepublication_failure(self, graph, result):
        self.assertFalse(result["passed"], result)
        self.assertFalse(result["journal_completed"])
        self.assertEqual(result["run_status"], "prepublication_failed")
        self.assertEqual(graph.mutations, [])
        self.assertEqual(graph.journals(), [])
        self.assert_clean_workspace()

    def assert_blocked(self, config, graph, result):
        self.assertFalse(result["passed"], result)
        self.assertTrue(result["reconciliation_required"])
        self.assertFalse(result["journal_completed"])
        self.assertEqual(result["run_status"], "reconciliation_required")
        self.assertTrue(CloudRunInspector(self.root, config.configuration_hash()).inspect()["review_required"])
        before = list(graph.mutations)
        retry = self.run_batch(config, graph)
        self.assertFalse(retry["passed"])
        self.assertEqual(graph.mutations, before)
        self.assert_clean_workspace()

    def test_onedrive_full_batch_and_cross_artifact_reconciliation(self):
        config, graph = self.setup_graph(formula=True)
        originals = deepcopy(graph.contents)
        plan = self.plan()
        result = self.run_batch(config, graph, plan)
        self.assert_success(config, graph, result, plan)
        for key, value in originals.items():
            self.assertEqual(graph.contents[key], value)
        outputs = graph.outputs()
        for name in ("first_values_only.xlsx", "second_values_only.xlsx"):
            self.assertEqual(self.rows(outputs[name], "Calculation")[0][0], 10)
            self.assertEqual(self.rows(outputs[name], "Data")[1][:3], ("001", 10, False))
        merged = self.rows(outputs["merged.xlsx"], "merged")
        self.assertEqual(len(merged), 5)
        header = merged[0]
        self.assertEqual([row[header.index("ID")] for row in merged[1:]], ["001", "002", "001", "002"])
        self.assertEqual(set(row[header.index("_source_file")] for row in merged[1:]), {"first.xlsx", "second.xlsx"})
        self.assertEqual(len(self.rows(outputs["long.xlsx"], "long")), 9)
        duplicates = self.metrics(outputs["duplicates.xlsx"])
        self.assertEqual(duplicates["exact_duplicate_groups"], 2)
        self.assertEqual(duplicates["exact_duplicate_rows"], 4)
        self.assertEqual(duplicates["key_duplicate_groups"], 2)
        processing = self.metrics(outputs["ProcessingSummary.xlsx"])
        self.assertEqual(processing["merged_rows"], 4)
        self.assertEqual(processing["rows_removed"], 0)
        self.assertEqual(processing["remote_publication"], "not_attempted")
        self.assertEqual(self.metrics(outputs["NotesSummary.xlsx"])["extracted_note_cells"], 4)

    def test_sharepoint_same_folder_with_harmonisation(self):
        config = self.config("sharepoint", True)
        graph = SimulatedBatchHTTP(config)
        graph.add_source("first.xlsx", workbook_bytes(formula=True))
        graph.add_source("second.xlsx", workbook_bytes(alternative=True))
        original_items = deepcopy(graph.items)
        plan = self.plan(harmonisation={
            "canonical_columns": ["ID", "Score", "Flag", "Label"],
            "required_columns": ["ID", "Score"],
            "source_mappings": {"second.xlsx": {"Identifier": "ID"}},
        })
        result = self.run_batch(config, graph, plan)
        self.assert_success(config, graph, result, plan)
        for key, value in original_items.items():
            self.assertEqual(graph.items[key], value)
        root_folder = next(item for item in graph.items.values() if item["name"].startswith("BATCH_"))
        self.assertEqual(root_folder["parentReference"]["id"], graph.source_parent)
        mapping = self.rows(graph.outputs()["MappingReport.xlsx"], "mappings")
        self.assertIn(("second.xlsx", "Data", "Identifier", "ID", "mapped"), mapping)
        self.assertEqual(self.metrics(graph.outputs()["duplicates.xlsx"])["key_duplicate_rows"], 3)

    def test_multichunk_values_upload(self):
        config = self.config()
        graph = SimulatedBatchHTTP(config)
        graph.add_source("first.xlsx", workbook_bytes(large=True))
        graph.add_source("second.xlsx", workbook_bytes())
        plan = self.plan()
        result = self.run_batch(config, graph, plan)
        self.assert_success(config, graph, result, plan)
        first = next(upload for upload in graph.uploads.values() if upload["name"] == "first_values_only.xlsx")
        self.assertGreater(first["chunks"], 1)

    def test_direct_download_path(self):
        config, graph = self.setup_graph()
        graph.redirect_downloads = False
        result = self.run_batch(config, graph)
        self.assert_success(config, graph, result, self.plan())
        self.assertEqual(graph.downloads, {})

    def test_confirmation_guard_without_http(self):
        config, graph = self.setup_graph()
        with self.assertRaises(PipelineError):
            self.run_batch(config, graph, confirm=False)
        self.assertEqual(graph.requests, [])
        self.assertEqual(graph.mutations, [])

    def test_bad_input_stops_entire_batch_even_with_continue(self):
        config = self.config()
        graph = SimulatedBatchHTTP(config)
        graph.add_source("first.xlsx", workbook_bytes())
        graph.add_source("second.xlsx", b"not a workbook")
        self.assert_prepublication_failure(graph, self.run_batch(config, graph))

    def test_uncached_formula_fails_whole_batch(self):
        config, graph = self.setup_graph(formula=True, cached=False)
        self.assert_prepublication_failure(graph, self.run_batch(config, graph))

    def test_required_notes_missing(self):
        config, graph = self.setup_graph(notes=False)
        self.assert_prepublication_failure(graph, self.run_batch(config, graph))

    def test_selected_sheet_missing(self):
        config, graph = self.setup_graph(missing_sheet=True)
        self.assert_prepublication_failure(graph, self.run_batch(config, graph))

    def test_source_version_changes_during_download(self):
        config, graph = self.setup_graph()
        graph.fault = "change_on_download"
        self.assert_prepublication_failure(graph, self.run_batch(config, graph))

    def test_unsafe_pagination_rejected_before_mutation(self):
        config, graph = self.setup_graph()
        graph.fault = "unsafe_page"
        self.assert_prepublication_failure(graph, self.run_batch(config, graph))

    def test_unsafe_derived_upload_url_blocks_run(self):
        config, graph = self.setup_graph()
        graph.fault = "unsafe_upload"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertEqual(result["published_values_files"], 2)
        self.assertEqual(result["published_derived_files"], 1)
        self.assertNotIn("duplicates.xlsx", graph.outputs())
        self.assertNotIn(("session", "long.xlsx"), graph.mutations)

    def test_graph_post_503_never_retried(self):
        config, graph = self.setup_graph()
        graph.fault = "session_503"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertEqual(graph.mutations.count(("session", "duplicates.xlsx")), 1)
        self.assertNotIn("duplicates.xlsx", graph.outputs())

    def test_lost_derived_commit_response_never_deleted_or_retried(self):
        config, graph = self.setup_graph()
        graph.fault = "lost_commit"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertEqual(graph.mutations.count(("file", "duplicates.xlsx")), 1)
        self.assertNotIn(("cancel", "duplicates.xlsx"), graph.mutations)
        self.assertIn("duplicates.xlsx", graph.outputs())
        self.assertEqual(result["published_derived_files"], 1)
        journal = self.journal(config, graph, result)
        record = next(r for r in journal.records() if r.intent.name == "duplicates.xlsx")
        self.assertEqual(record.status, "uncertain")
        decision = next(d for d in CloudRecoveryInspector(journal).assess() if d.operation_id == record.intent.operation_id)
        self.assertEqual(decision.action, "manual_review")
        self.assertNotIn("long.xlsx", graph.outputs())

    def test_corrupt_derived_remote_readback_not_confirmed(self):
        config, graph = self.setup_graph()
        graph.fault = "readback"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertIn("duplicates.xlsx", graph.readbacks)
        self.assertEqual(result["published_derived_files"], 1)
        self.assertNotIn("long.xlsx", graph.outputs())

    def test_moved_folder_after_derived_commit_not_confirmed(self):
        config, graph = self.setup_graph()
        graph.fault = "move_folder"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertEqual(result["published_derived_files"], 1)

    def test_source_changes_during_derived_commit_not_confirmed(self):
        config, graph = self.setup_graph()
        graph.fault = "change_source"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertEqual(result["published_derived_files"], 1)
        self.assertIn("duplicates.xlsx", graph.outputs())
        self.assertNotIn("long.xlsx", graph.outputs())

    def test_close_failure_blocks_seal_after_all_uploads(self):
        config, graph = self.setup_graph()
        graph.fault = "close"
        result = self.run_batch(config, graph)
        self.assert_blocked(config, graph, result)
        self.assertEqual(result["published_derived_files"], 7)
        self.assertFalse((self.journal(config, graph, result).path.parent / "complete.json").exists())

    def test_plan_loaded_from_json(self):
        config, graph = self.setup_graph()
        # A private config file is not a temporary workbook.
        path = self.root / "batch-plan.json"
        path.write_text(self.plan().model_dump_json(), encoding="utf-8")
        plan = load_batch_plan(path)
        self.assert_success(config, graph, self.run_batch(config, graph, plan), plan)

    def test_changed_staged_artifact_refused_before_folder_creation(self):
        config, graph = self.setup_graph()
        original_stage = CloudBatchPublicationExecutor._stage_artifacts
        def change_artifact(executor, *args):
            artifacts = original_stage(executor, *args)
            # Change a verified candidate after all report producers return.
            with artifacts[-1].path.open("ab") as stream:
                stream.write(b"changed")
            return artifacts
        with patch.object(CloudBatchPublicationExecutor, "_stage_artifacts", change_artifact):
            result = self.run_batch(config, graph)
        self.assert_prepublication_failure(graph, result)

    def test_source_count_limit_refuses_before_download(self):
        config, graph = self.setup_graph()
        result = self.run_batch(config, graph, self.plan(max_sources=1))
        self.assert_prepublication_failure(graph, result)
        self.assertEqual(graph.downloads, {})

    def test_completed_run_allows_new_distinct_run_same_source_folder(self):
        config, graph = self.setup_graph(provider="sharepoint", same_folder=True)
        plan = self.plan()
        first = self.run_batch(config, graph, plan)
        self.assert_success(config, graph, first, plan)
        first_contents = deepcopy(graph.contents)
        second = self.run_batch(config, graph, plan)
        self.assertTrue(second["passed"], second)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(second["discovered_files"], 2)
        self.assertEqual(second["published_derived_files"], 7)
        self.assertEqual(len(graph.journals()), 2)
        for key, data in first_contents.items():
            self.assertEqual(graph.contents[key], data)
        roots = [item for item in graph.items.values() if item["name"].startswith("BATCH_")]
        self.assertEqual(len({item["name"] for item in roots}), 2)
        self.assertFalse(CloudRunInspector(self.root, config.configuration_hash()).inspect()["review_required"])
        self.assert_clean_workspace()

    def invoke_cli(self, config, graph, *, confirmation, fault=None):
        from typer.testing import CliRunner
        from exceltrust.cli import app

        graph.fault = fault
        config_path = self.root / "synthetic-config.yaml"
        config_path.write_text(config.model_dump_json(), encoding="utf-8")
        plan_path = self.root / "synthetic-plan.json"
        plan_path.write_text(self.plan().model_dump_json(), encoding="utf-8")
        runner = CliRunner()
        args = ["publish-cloud-batch", "--config", str(config_path),
                "--batch-plan", str(plan_path), "--json"]
        if confirmation:
            args.append("--confirm-publication")
        # Retain the real CLI, model loaders, and executor. Inject the simulated
        # provider factory only; the class alias above remains the original.
        with patch("exceltrust.orchestration.cloud_batch_execution.CloudBatchPublicationExecutor",
                   side_effect=lambda loaded: CloudBatchPublicationExecutor(
                       loaded, connector_factory=graph.connector
                   )) as executor:
            with patch("exceltrust.connectors.graph_drive.requests.Session", side_effect=graph.storage):
                result = runner.invoke(app, args)
            if not confirmation:
                executor.assert_not_called()
        return result, runner, app, config_path

    @unittest.skipUnless(find_spec("typer") and find_spec("rich"), "CLI dependencies unavailable")
    def test_cli_confirmation_refuses_without_connecting(self):
        config, graph = self.setup_graph()
        result, _, _, _ = self.invoke_cli(config, graph, confirmation=False)
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertEqual(json.loads(result.output)["error_type"], "ConfirmationRequired")
        self.assertEqual(graph.requests, [])
        self.assertEqual(graph.mutations, [])

    @unittest.skipUnless(find_spec("typer") and find_spec("rich"), "CLI dependencies unavailable")
    def test_cli_success_and_readonly_recovery(self):
        config, graph = self.setup_graph()
        result, runner, app, config_path = self.invoke_cli(config, graph, confirmation=True)
        self.assertEqual(result.exit_code, 0, result.output)
        summary = json.loads(result.output)
        self.assertTrue(summary["passed"])
        self.assertEqual(summary["published_derived_files"], 7)
        self.assertTrue(summary["journal_completed"])
        for secret in (TOKEN, "first.xlsx", "source-drive", str(self.root), STORAGE):
            self.assertNotIn(secret, result.output)
        before = (list(graph.requests), list(graph.mutations))
        inspection = runner.invoke(app, ["recover-cloud", "--config", str(config_path), "--json",
                                         "--run-id", summary["run_id"]])
        self.assertEqual(inspection.exit_code, 0, inspection.output)
        self.assertFalse(json.loads(inspection.output)["remote_checked"])
        self.assertEqual(before, (graph.requests, graph.mutations))

    @unittest.skipUnless(find_spec("typer") and find_spec("rich"), "CLI dependencies unavailable")
    def test_cli_uncertain_result_and_recovery_exit_two(self):
        config, graph = self.setup_graph()
        result, runner, app, config_path = self.invoke_cli(
            config, graph, confirmation=True, fault="lost_commit"
        )
        self.assertEqual(result.exit_code, 2, result.output)
        summary = json.loads(result.output)
        self.assertTrue(summary["reconciliation_required"])
        self.assertFalse(summary["journal_completed"])
        before = (list(graph.requests), list(graph.mutations))
        inspection = runner.invoke(app, ["recover-cloud", "--config", str(config_path), "--json",
                                         "--run-id", summary["run_id"]])
        self.assertEqual(inspection.exit_code, 2, inspection.output)
        self.assertTrue(json.loads(inspection.output)["review_required"])
        self.assertEqual(before, (graph.requests, graph.mutations))

    def run_multi_graph(self, config, graph):
        plan = MultiWorksheetPlan.model_validate({"worksheets": [
            {"worksheet_id": "data", "sheet_name": "Data",
             "duplicate_key_columns": ["ID"], "long_id_columns": ["ID"],
             "long_value_columns": ["Score", "Flag"], "notes_sheets": ["Notes"]},
            {"worksheet_id": "returns", "sheet_name": "Returns",
             "include_sources": ["second.xlsx"]},
        ]})
        executor = CloudMultiBatchPublicationExecutor(config, connector_factory=graph.connector)
        with patch("exceltrust.connectors.graph_drive.requests.Session", side_effect=graph.storage):
            return executor.run(plan, confirm_publication=True)

    def setup_multi_graph(self, provider="onedrive", same_folder=False):
        config = self.config(provider, same_folder)
        graph = SimulatedBatchHTTP(config)
        for name in ("first.xlsx", "second.xlsx"):
            with BytesIO(workbook_bytes()) as stream:
                book = load_workbook(stream)
                sheet = book.create_sheet("Returns")
                sheet.append(["ReturnID", "Amount"])
                sheet.append(["R001", 20])
                with BytesIO() as output:
                    book.save(output)
                    graph.add_source(name, output.getvalue())
                book.close()
        return config, graph

    def assert_multi_success(self, config, graph, result):
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["published_values_files"], 2)
        self.assertEqual(result["published_derived_files"], 13)
        self.assertEqual(result["multi_batch"]["missing_operations"], 0)
        journal = self.journal(config, graph, result)
        records = journal.completion_records()
        self.assertEqual(len(records), 20)
        self.assertEqual(set(graph.readbacks), set(graph.outputs()))
        for record in records:
            if record.intent.worksheet_id == "returns":
                self.assertEqual([s.name for s in record.intent.sources], ["second.xlsx"])
        self.assert_clean_workspace()

    def test_multi_worksheet_onedrive_through_graph_http(self):
        config, graph = self.setup_multi_graph()
        originals = dict(graph.contents)
        result = self.run_multi_graph(config, graph)
        self.assert_multi_success(config, graph, result)
        for key, content in originals.items():
            self.assertEqual(graph.contents[key], content)

    def test_multi_worksheet_sharepoint_same_folder_through_graph_http(self):
        config, graph = self.setup_multi_graph("sharepoint", same_folder=True)
        result = self.run_multi_graph(config, graph)
        self.assert_multi_success(config, graph, result)
        self.assertIn("returns__merged.xlsx", graph.outputs())

    def test_multi_worksheet_corrupted_remote_readback_requires_review(self):
        config, graph = self.setup_multi_graph()
        graph.fault = "readback"
        graph.fault_name = "returns__merged.xlsx"
        result = self.run_multi_graph(config, graph)
        self.assertFalse(result["passed"], result)
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["published_derived_files"], 7)
        self.assertGreater(result["multi_batch"]["missing_operations"], 0)
        self.assertFalse((self.journal(config, graph, result).path.parent / "complete.json").exists())
        self.assert_clean_workspace()
