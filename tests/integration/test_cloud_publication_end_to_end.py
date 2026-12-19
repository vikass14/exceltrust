"""Offline end-to-end Graph publication contract with real, synthetic XLSX files.

Only remote Graph transport, authentication/preflight, and preauthenticated
storage sessions are simulated. In Codespaces the actual project configuration,
workbook processor, capacity manager, temporary workspace, connector runtime,
GraphDriveConnector, verifier, publication journal and recovery inspector run.
No actual Microsoft or GitHub credentials/network access are needed.
"""

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook

from exceltrust.config import PipelineConfig
from exceltrust.connectors.graph_drive import GraphDriveConnector
from exceltrust.exceptions import CheckpointError, ConnectorError, PipelineError
from exceltrust.orchestration.cloud_execution import CloudPreviewExecutor
from exceltrust.orchestration.cloud_inspection import CloudRunInspector
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
from exceltrust.orchestration.cloud_publication_execution import CloudPublicationExecutor


def synthetic_workbook(*, formula=False, cached=True, large=False) -> bytes:
    workbook = Workbook()
    data = workbook.active
    data.title = "Data"
    data.append(["ID", "Score", "Flag", "Text"])
    data.append(["001", 10, True, "Synthetic"])
    data.append(["002", 0, False, "Preserve zero"])
    summary = workbook.create_sheet("Summary")
    summary["A1"] = "Total"
    summary["B1"] = "=SUM(Data!B2:B3)" if formula else 10
    if large:
        for row in range(10000):
            data.append([str(row), row, False, sha256(str(row).encode()).hexdigest()])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    original = stream.getvalue()
    if not formula or not cached:
        return original

    # Excel normally supplies formula caches; openpyxl cannot calculate them.
    # Inject one known arithmetic result into a synthetic fixture only.
    namespace = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    output = BytesIO()
    with ZipFile(BytesIO(original), "r") as source, ZipFile(output, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet2.xml":
                tree = ElementTree.fromstring(content)
                cell = tree.find(f".//{namespace}c[@r='B1']")
                assert cell is not None and cell.find(namespace + "f") is not None
                value = cell.find(namespace + "v")
                if value is None:
                    value = ElementTree.SubElement(cell, namespace + "v")
                value.text = "10"
                content = ElementTree.tostring(tree, encoding="utf-8")
            target.writestr(item, content)
    return output.getvalue()


class FakeResponse:
    def __init__(self, status, payload=None, content=b""):
        self.status_code = status
        self.payload = payload
        self.content = content
        self.headers = {}
        self.closed = False

    def json(self):
        return deepcopy(self.payload)

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.content), chunk_size):
            yield self.content[offset:offset + chunk_size]

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class SimulatedGraph:
    """Minimal stateful fake Graph API, with no network or real remote writes."""

    def __init__(self, config):
        self.config = config
        self.network = config.network
        self.root = Path(config.orchestration.working_directory)
        self.items = {}
        self.contents = {}
        self.sessions = {}
        self.mutations = []
        self.content_reads = []
        self.chunk_count = 0
        self.close_count = 0
        self.serial = 0
        self.folder_timeout = False
        self.final_timeout = False
        self.corrupt_readback = False
        self.move_destination = False
        self.change_source_on_read = False
        self.change_source_on_commit = False
        self.source_drive = config.source.drive_id
        self.source_parent = config.source.folder_item_id
        self.destination_drive = (
            self.source_drive if config.destination.use_source_folder else config.destination.drive_id
        )
        self.destination_parent = (
            self.source_parent if config.destination.use_source_folder else config.destination.folder_item_id
        )
        self._folder(self.source_drive, self.source_parent, "Source", "drive-root")
        if (self.destination_drive, self.destination_parent) != (self.source_drive, self.source_parent):
            self._folder(self.destination_drive, self.destination_parent, "Destination", "drive-root")

    def _folder(self, drive, item_id, name, parent):
        self.items[drive, item_id] = {
            "id": item_id, "name": name, "folder": {},
            "parentReference": {"id": parent, "driveId": drive},
        }

    def _file(self, drive, item_id, name, parent, content):
        item = {
            "id": item_id, "name": name, "file": {}, "size": len(content),
            "eTag": f'"version-{item_id}"',
            "parentReference": {"id": parent, "driveId": drive},
        }
        self.items[drive, item_id] = item
        self.contents[drive, item_id] = content
        return item

    def add_source(self, name, content):
        item_id = "source-" + str(len(self.contents) + 1)
        self._file(self.source_drive, item_id, name, self.source_parent, content)
        return item_id

    def _parse(self, endpoint):
        match = re.fullmatch(r"/drives/([^/]+)/items/([^/:]+)(.*)", endpoint)
        assert match is not None, "Unexpected simulated Graph endpoint"
        drive, item, suffix = match.groups()
        return unquote(drive), unquote(item), suffix

    def _lookup(self, drive, item):
        try:
            return self.items[drive, item]
        except KeyError:
            raise ConnectorError("Synthetic missing item") from None

    def get_json(self, endpoint):
        drive, item, suffix = self._parse(endpoint)
        assert suffix == ""
        return deepcopy(self._lookup(drive, item))

    def paginate(self, endpoint):
        drive, parent, suffix = self._parse(endpoint)
        assert suffix == "/children"
        return [
            deepcopy(item) for (entry_drive, _), item in self.items.items()
            if entry_drive == drive and item["parentReference"]["id"] == parent
        ]

    def _claim(self, drive, parent, name, kind):
        # Inspect the actual durable journal at the simulated HTTP boundary.
        paths = [
            path for path in self.root.glob("cloud-publications/*/*/journal.sqlite")
            if not (path.parent / "complete.json").exists()
        ]
        assert len(paths) == 1, "Mutation without a single active journal"
        path = paths[0]
        journal = CloudPublicationJournal(path, path.parent.name, path.parent.parent.name)
        claims = [record.intent for record in journal.records() if record.status == "attempting"]
        assert len(claims) == 1, "Mutation without a durable claim"
        intent = claims[0]
        assert (intent.drive_id, intent.parent_id, intent.name, intent.kind) == (drive, parent, name, kind)
        return intent

    def _unique(self, drive, parent, name):
        assert not any(
            key[0] == drive and value["parentReference"]["id"] == parent
            and value["name"].casefold() == name.casefold()
            for key, value in self.items.items()
        ), "Simulated overwrite/collision"

    def request(self, method, endpoint, **kwargs):
        drive, item, suffix = self._parse(endpoint)
        self._lookup(drive, item)
        if method == "GET" and suffix == "/content":
            assert kwargs["stream"] is True
            self.content_reads.append((drive, item))
            content = self.contents[drive, item]
            if item.startswith("source-") and self.change_source_on_read:
                self.items[drive, item]["eTag"] = '"changed-source"'
            if item.startswith("output-") and self.corrupt_readback:
                content = bytes([content[0] ^ 1]) + content[1:]
            return FakeResponse(200, content=content)
        assert method == "POST", "Unexpected simulated write"
        body = kwargs["json"]
        if suffix == "/children":
            assert body["@microsoft.graph.conflictBehavior"] == "fail"
            name = body["name"]
            self._claim(drive, item, name, "folder")
            self._unique(drive, item, name)
            self.serial += 1
            child = f"folder-{self.serial}"
            self._folder(drive, child, name, item)
            self.mutations.append(("folder", drive, child))
            if self.folder_timeout:
                raise TimeoutError("Synthetic lost folder response")
            return FakeResponse(201, self.items[drive, child])
        match = re.fullmatch(r":/([^/]+):/createUploadSession", suffix)
        assert match is not None
        name = unquote(match.group(1))
        assert body["item"]["@microsoft.graph.conflictBehavior"] == "fail"
        assert body["item"]["name"] == name
        intent = self._claim(drive, item, name, "file")
        self._unique(drive, item, name)
        self.serial += 1
        url = f"https://synthetic.sharepoint.com/upload/{self.serial}"
        self.sessions[url] = {
            "drive": drive, "parent": item, "name": name,
            "expected_size": intent.expected_size, "expected_sha": intent.expected_checksum,
            "data": bytearray(), "committed": False,
        }
        self.mutations.append(("upload_session", drive, item))
        return FakeResponse(200, {"uploadUrl": url})

    def storage(self):
        graph = self

        class StorageSession:
            trust_env = True

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def put(self, url, *, data, headers, timeout, allow_redirects, verify):
                assert self.trust_env is False and allow_redirects is False and verify is True
                session = graph.sessions[url]
                assert not session["committed"]
                graph._claim(session["drive"], session["parent"], session["name"], "file")
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers["Content-Range"])
                assert match is not None
                start, end, total = map(int, match.groups())
                assert start == len(session["data"]) and end - start + 1 == len(data)
                assert int(headers["Content-Length"]) == len(data)
                assert total == session["expected_size"]
                session["data"].extend(data)
                graph.chunk_count += 1
                if end + 1 < total:
                    return FakeResponse(202, {"nextExpectedRanges": [f"{end + 1}-"]})
                content = bytes(session["data"])
                assert len(content) == total and sha256(content).hexdigest() == session["expected_sha"]
                drive, parent, name = session["drive"], session["parent"], session["name"]
                graph._unique(drive, parent, name)
                graph.serial += 1
                output_id = f"output-{graph.serial}"
                item = graph._file(drive, output_id, name, parent, content)
                session["committed"] = True
                graph.mutations.append(("file", drive, output_id))
                if graph.move_destination:
                    graph.items[drive, parent]["parentReference"]["id"] = "unexpected-parent"
                if graph.change_source_on_commit:
                    for key, source in graph.items.items():
                        if key[1].startswith("source-") and "file" in source:
                            source["eTag"] = '"changed-during-publication"'
                if graph.final_timeout:
                    raise TimeoutError("Synthetic lost final upload response")
                return FakeResponse(201, item)

            def delete(self, url, **kwargs):
                assert not graph.sessions[url]["committed"], "Committed remote data must not be deleted"
                graph.mutations.append(("cancel_session", "", ""))
                return FakeResponse(204)

        return StorageSession()

    def close(self):
        self.close_count += 1

    def outputs(self):
        return {
            self.items[key]["name"]: value for key, value in self.contents.items()
            if key[1].startswith("output-")
        }


class TestGraphConnector(GraphDriveConnector):
    """Use actual Graph connector logic with a synthetic connected transport."""

    # Avoid pytest attempting to collect this helper as a test class.
    __test__ = False

    def connect(self):
        self._configure_destination()


@unittest.skipUnless(os.name == "posix", "Cloud publication requires local POSIX storage")
class TestCloudPublicationEndToEnd(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "private-workspace"
        self.root.mkdir(mode=0o700)
        # Bypass only credential/preflight checks; configuration model and
        # execution policy checks still run. No actual connector is created.
        preflight = patch("exceltrust.orchestration.connector_runtime.ConnectorRuntime.validate_configuration")
        preflight.start()
        self.addCleanup(preflight.stop)

        # Make accidental live HTTP calls fail closed. The fake client handles
        # all Graph requests; GraphDrive's isolated storage Session is patched
        # per run below.
        network = patch("requests.sessions.Session.request", side_effect=AssertionError("Live HTTP prohibited"))
        network.start()
        self.addCleanup(network.stop)

    def config(self, *, provider="onedrive", same_folder=False, failure_policy="continue"):
        return PipelineConfig.model_validate({
            "source": {
                "type": provider, "drive_id": "synthetic-source-drive",
                "folder_item_id": "source-anchor", "extensions": [".xlsx"],
                "recursive": False,
            },
            "destination": {
                "type": provider, "use_source_folder": same_folder,
                **({} if same_folder else {
                    "drive_id": "synthetic-output-drive", "folder_item_id": "output-anchor",
                }),
                "folder_prefix": "E2E", "filename_suffix": "_values_only",
                "timestamped_folder": True, "overwrite": False,
            },
            "processing": {
                "engine": "openpyxl", "values_only": True, "recalculate_formulas": False,
                "allow_cached_formula_values": True, "max_workers": 1,
            },
            "network": {"upload_chunk_size": 320 * 1024},
            "orchestration": {
                "working_directory": str(self.root), "failure_policy": failure_policy,
            },
        })

    def connector_factory(self, graph):
        def create(config):
            return TestGraphConnector(config.source, config.destination, graph, config.security)
        return create

    def run_publish(self, config, graph):
        with patch("exceltrust.connectors.graph_drive.requests.Session", side_effect=graph.storage):
            executor = CloudPublicationExecutor(config, connector_factory=self.connector_factory(graph))
            return executor.run(confirm_publication=True)

    def inspect(self, config, run_id=None):
        return CloudRunInspector(self.root, config.configuration_hash()).inspect(run_id)

    def assert_completed(self, summary, expected_files):
        self.assertTrue(summary["passed"], summary)
        self.assertEqual(summary["published_files"], expected_files, summary)
        self.assertEqual(summary["unresolved_mutations"], 0, summary)
        self.assertEqual(summary["run_status"], "completed")
        self.assertTrue(summary["journal_completed"])
        self.assertEqual(len(summary["journal_records"]), expected_files + 2)
        self.assertTrue(all(record["status"] == "verified" for record in summary["journal_records"]))
        self.assertTrue(all(result["workspace_cleanup"] == "verified" for result in summary["results"]))
        self.assertEqual(list(self.root.rglob("*.xlsx")), [], "Temporary workbooks retained")

    def assert_unchanged(self, graph, originals):
        for key, (data, metadata) in originals.items():
            self.assertEqual(graph.contents[key], data)
            self.assertEqual(graph.items[key], metadata)

    def originals(self, graph):
        return {
            key: (data, deepcopy(graph.items[key]))
            for key, data in graph.contents.items() if key[1].startswith("source-")
        }

    def assert_workbook_values(self, data):
        with BytesIO(data) as stream:
            workbook = load_workbook(stream, data_only=False)
            try:
                self.assertEqual(workbook.sheetnames, ["Data", "Summary"])
                self.assertEqual(list(workbook["Data"].values)[:3], [
                    ("ID", "Score", "Flag", "Text"),
                    ("001", 10, True, "Synthetic"),
                    ("002", 0, False, "Preserve zero"),
                ])
                self.assertEqual(workbook["Summary"]["B1"].value, 10)
                self.assertFalse(any(
                    cell.data_type == "f" for sheet in workbook for row in sheet for cell in row
                ))
            finally:
                workbook.close()

    def test_onedrive_verified_publication_two_workbooks(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("first.xlsx", synthetic_workbook())
        graph.add_source("second.xlsx", synthetic_workbook())
        originals = self.originals(graph)
        summary = self.run_publish(config, graph)
        self.assert_completed(summary, 2)
        self.assertEqual(set(graph.outputs()), {"first_values_only.xlsx", "second_values_only.xlsx"})
        for data in graph.outputs().values():
            self.assert_workbook_values(data)
        self.assert_unchanged(graph, originals)
        self.assertEqual(graph.close_count, 1)
        self.assertEqual(sum(item[0] == "folder" for item in graph.mutations), 2)
        self.assertEqual(sum(item[0] == "file" for item in graph.mutations), 2)
        self.assertEqual(sum(item.startswith("output-") for _, item in graph.content_reads), 2)
        self.assertFalse(self.inspect(config, summary["run_id"])["review_required"])
        journal_path = self.root / "cloud-publications" / config.configuration_hash() / summary["run_id"] / "journal.sqlite"
        journal = CloudPublicationJournal(journal_path, summary["run_id"], config.configuration_hash())
        file_records = [record for record in journal.records() if record.intent.kind == "file"]
        self.assertEqual(len(file_records), 2)
        for record in file_records:
            receipt, source = record.receipt, record.intent.source
            content = graph.contents[receipt.drive_id, receipt.item_id]
            self.assertEqual(receipt.sha256, sha256(content).hexdigest())
            self.assertEqual(receipt.source_checksum, sha256(originals[source.drive_id, source.item_id][0]).hexdigest())
            self.assertEqual(receipt.size_bytes, len(content))

    def test_sharepoint_same_source_folder_with_cached_formula(self):
        config = self.config(provider="sharepoint", same_folder=True)
        graph = SimulatedGraph(config)
        source = synthetic_workbook(formula=True)
        # Verify the fixture really contains both the original formula and cache.
        workbook = load_workbook(BytesIO(source), data_only=True)
        self.assertEqual(workbook["Summary"]["B1"].value, 10)
        workbook.close()
        graph.add_source("formula.xlsx", source)
        originals = self.originals(graph)
        summary = self.run_publish(config, graph)
        self.assert_completed(summary, 1)
        self.assert_workbook_values(graph.outputs()["formula_values_only.xlsx"])
        self.assert_unchanged(graph, originals)
        created_folders = [item for item in graph.items.values() if item["id"].startswith("folder-")]
        root = next(item for item in created_folders if item["name"].startswith("E2E_"))
        self.assertEqual(root["parentReference"]["id"], graph.source_parent)

    def test_preview_no_mutation_or_journal(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("preview.xlsx", synthetic_workbook())
        with patch("exceltrust.connectors.graph_drive.requests.Session", side_effect=graph.storage):
            result = CloudPreviewExecutor(config, connector_factory=self.connector_factory(graph)).run()
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["validated_files"], 1)
        self.assertEqual(result["published_files"], 0)
        self.assertEqual(graph.mutations, [])
        self.assertFalse((self.root / "cloud-publications").exists())
        self.assertEqual(list(self.root.rglob("*.xlsx")), [])

    def test_invalid_workbook_never_uploaded_continue(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("bad.xlsx", b"not a valid workbook")
        graph.add_source("good.xlsx", synthetic_workbook())
        originals = self.originals(graph)
        summary = self.run_publish(config, graph)
        self.assertEqual(summary["failed_files"] + summary["rejected_files"], 1, summary)
        self.assertEqual(summary["published_files"], 1, summary)
        self.assertFalse(summary["passed"])
        self.assertTrue(summary["journal_completed"])
        self.assertEqual(set(graph.outputs()), {"good_values_only.xlsx"})
        self.assert_unchanged(graph, originals)

    def test_invalid_workbook_stop_policy(self):
        config = self.config(failure_policy="stop")
        graph = SimulatedGraph(config)
        graph.add_source("bad.xlsx", b"invalid")
        graph.add_source("good.xlsx", synthetic_workbook())
        result = self.run_publish(config, graph)
        self.assertEqual(result["published_files"], 0, result)
        self.assertEqual(result["unprocessed_files"], 1)
        self.assertEqual(graph.mutations, [])
        self.assertTrue(result["journal_completed"])

    def test_uncached_formula_is_not_published(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("uncached.xlsx", synthetic_workbook(formula=True, cached=False))
        summary = self.run_publish(config, graph)
        self.assertFalse(summary["passed"], summary)
        self.assertEqual(summary["published_files"], 0, summary)
        self.assertEqual(graph.mutations, [])

    def test_source_version_changes_during_download(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("changed.xlsx", synthetic_workbook())
        graph.change_source_on_read = True
        summary = self.run_publish(config, graph)
        self.assertEqual(summary["failed_files"], 1, summary)
        self.assertEqual(summary["published_files"], 0)
        self.assertEqual(graph.mutations, [])
        self.assertEqual(list(self.root.rglob("*.xlsx")), [])

    def assert_blocked(self, config, graph, result):
        self.assertTrue(result["reconciliation_required"], result)
        self.assertFalse(result["passed"])
        self.assertFalse(result["journal_completed"])
        self.assertGreater(result["unresolved_mutations"], 0)
        self.assertTrue(self.inspect(config, result["run_id"])["review_required"])
        before = list(graph.mutations)
        with self.assertRaises(CheckpointError):
            self.run_publish(config, graph)
        self.assertEqual(graph.mutations, before)

    def test_final_response_lost_blocks_retries(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("a.xlsx", synthetic_workbook())
        graph.add_source("b.xlsx", synthetic_workbook())
        graph.final_timeout = True
        summary = self.run_publish(config, graph)
        self.assertEqual(summary["published_files"], 0, summary)
        self.assertEqual(summary["unprocessed_files"], 1)
        self.assertEqual(len(graph.outputs()), 1)  # remote success cannot be assumed locally
        self.assertNotIn("cancel_session", [item[0] for item in graph.mutations])
        self.assertEqual(summary["results"][0]["publication_state"], "uncertain")
        self.assert_blocked(config, graph, summary)

    def test_wrong_readback_bytes_never_confirmed(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("bad-readback.xlsx", synthetic_workbook())
        graph.corrupt_readback = True
        result = self.run_publish(config, graph)
        self.assertEqual(result["published_files"], 0, result)
        self.assertEqual(len(graph.outputs()), 1)
        self.assert_blocked(config, graph, result)

    def test_folder_response_lost_blocks_upload(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("input.xlsx", synthetic_workbook())
        graph.folder_timeout = True
        result = self.run_publish(config, graph)
        self.assertEqual(result["published_files"], 0, result)
        self.assertEqual(len(graph.mutations), 1)
        self.assertEqual(graph.mutations[0][0], "folder")
        self.assert_blocked(config, graph, result)

    def test_moved_destination_fails_verification(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("input.xlsx", synthetic_workbook())
        graph.move_destination = True
        result = self.run_publish(config, graph)
        self.assertEqual(result["published_files"], 0, result)
        self.assert_blocked(config, graph, result)

    def test_case_insensitive_duplicate_names_never_mutate(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("Input.xlsx", synthetic_workbook())
        graph.add_source("input.xlsx", synthetic_workbook())
        with self.assertRaises(PipelineError):
            self.run_publish(config, graph)
        self.assertEqual(graph.mutations, [])
        self.assertEqual(graph.content_reads, [])
        self.assertEqual(list(self.root.glob("cloud-publications/*/*/journal.sqlite")), [])

    def test_large_workbook_multiple_upload_chunks(self):
        config = self.config()
        graph = SimulatedGraph(config)
        data = synthetic_workbook(large=True)
        self.assertGreater(len(data), config.network.upload_chunk_size)
        graph.add_source("large.xlsx", data)
        result = self.run_publish(config, graph)
        self.assert_completed(result, 1)
        self.assertGreater(graph.chunk_count, 1)
        self.assert_workbook_values(graph.outputs()["large_values_only.xlsx"])

    def test_clean_sealed_run_allows_distinct_new_run(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("input.xlsx", synthetic_workbook())
        first = self.run_publish(config, graph)
        self.assert_completed(first, 1)
        second = self.run_publish(config, graph)
        self.assert_completed(second, 1)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(sum(item[0] == "file" for item in graph.mutations), 2)
        self.assertFalse(self.inspect(config)["review_required"])

    def test_missing_confirmation_prevents_entire_remote_flow(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("input.xlsx", synthetic_workbook())
        executor = CloudPublicationExecutor(config, connector_factory=self.connector_factory(graph))
        with self.assertRaises(PipelineError):
            executor.run()
        self.assertEqual(graph.mutations, [])
        self.assertEqual(graph.content_reads, [])
        self.assertFalse((self.root / "cloud-publications").exists())

    def test_truncated_source_transfer_never_publishes(self):
        config = self.config()
        graph = SimulatedGraph(config)
        item = graph.add_source("truncated.xlsx", synthetic_workbook())
        graph.contents[graph.source_drive, item] = graph.contents[graph.source_drive, item][:-1]
        result = self.run_publish(config, graph)
        self.assertEqual(result["published_files"], 0, result)
        self.assertEqual(result["failed_files"], 1, result)
        self.assertEqual(graph.mutations, [])
        self.assertEqual(list(self.root.rglob("*.xlsx")), [])

    def test_source_changes_after_commit_requires_reconciliation(self):
        config = self.config()
        graph = SimulatedGraph(config)
        graph.add_source("changed-during-publish.xlsx", synthetic_workbook())
        graph.change_source_on_commit = True
        result = self.run_publish(config, graph)
        self.assertEqual(len(graph.outputs()), 1)
        self.assertEqual(result["published_files"], 0, result)
        self.assert_blocked(config, graph, result)
