"""Journal-backed executor tests using simulated Graph and workbook processing."""

from contextlib import ExitStack
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.exceptions import CheckpointError, PipelineError
from exceltrust.models import FileMetadata, SourceType
from exceltrust.orchestration.cloud_execution import CloudPreviewExecutor
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
from exceltrust.orchestration.cloud_publication_execution import CloudPublicationExecutor


class FakeCapacity:
    def __init__(self, **kwargs):
        self.fail = False

    def assess_before_download(self, directory, size):
        return self

    def assess_before_processing(self, directory, snapshot):
        return self

    def to_dict(self):
        return {"passed": not self.fail}

    def require(self):
        if self.fail:
            raise PipelineError("Insufficient capacity")


class FakeWorkspace:
    fail_cleanup = False

    def __init__(self, root, run_id, cleanup, retain_on_failure):
        assert cleanup and not retain_on_failure
        self.temporary = TemporaryDirectory(dir=root)
        self.path = Path(self.temporary.name)
        for directory in ("downloads", "processed"):
            (self.path / directory).mkdir()

    def __enter__(self):
        return self

    def directory(self, name):
        return self.path / name

    def file_path(self, directory, name):
        return self.directory(directory) / name

    def __exit__(self, *args):
        self.temporary.cleanup()
        if self.fail_cleanup:
            raise OSError("Synthetic cleanup error")


class FakeProcessor:
    def __init__(self):
        self.reject = False
        self.fail = False
        self.events = []

    def process(self, source, destination, *, expected_source_checksum):
        self.events.append("process")
        if self.fail:
            raise PipelineError("Synthetic processing failure")
        original = source.read_bytes()
        assert sha256(original).hexdigest() == expected_source_checksum
        data = b"processed-" + original
        destination.write_bytes(data)
        return SimpleNamespace(
            source=source, destination=destination, source_checksum=expected_source_checksum,
            source_size_bytes=len(original), destination_checksum=sha256(data).hexdigest(),
            destination_size_bytes=len(data), can_publish=not self.reject,
            validation_results=[],
        )

    def verify_candidate(self, outcome):
        self.events.append("verify")
        assert sha256(outcome.destination.read_bytes()).hexdigest() == outcome.destination_checksum


class FakeConnector:
    output_drive_id = "destination-drive"
    output_parent_id = "destination-anchor"

    def __init__(self, root, sources):
        self.root = root
        self.sources = sources
        self.folders = {}
        self.mutations = []
        self.connected = False
        self.connect_count = 0
        self.close_count = 0
        self.close_error = False
        self.upload_error = False
        self.folder_error = False
        self.source_ok = True
        self.download_count = 0
        self.downloaded_paths = []

    def connect(self):
        self.connected = True
        self.connect_count += 1

    def close(self):
        self.connected = False
        self.close_count += 1
        if self.close_error:
            raise OSError("Synthetic close failure")

    def list_files(self):
        assert self.connected
        return self.sources

    def verify_source(self, source):
        return self.source_ok

    def download(self, source, path):
        self.download_count += 1
        data = source.remote_item_id.encode()
        path.write_bytes(data)
        self.downloaded_paths.append(path)
        source.sha256 = sha256(data).hexdigest()
        return path

    def _assert_attempt(self, parent, name):
        assert self.connected
        paths = [
            path for path in self.root.glob("cloud-publications/*/*/journal.sqlite")
            if not (path.parent / "complete.json").exists()
        ]
        assert len(paths) == 1
        path = paths[0]
        journal = CloudPublicationJournal(path, path.parent.name, path.parent.parent.name)
        attempts = [record for record in journal.records() if record.status == "attempting"]
        assert len(attempts) == 1
        assert attempts[0].intent.parent_id == parent
        assert attempts[0].intent.name == name

    def create_named_output_folder(self, name):
        return self.create_output_subfolder(self.output_parent_id, name)

    def create_output_subfolder(self, parent_id, name):
        self._assert_attempt(parent_id, name)
        self.mutations.append(("folder", name))
        if self.folder_error:
            raise TimeoutError("Sensitive synthetic details")
        item = f"folder-{len(self.folders)}"
        self.folders[item] = RemoteFolderIdentity(self.output_drive_id, item, parent_id, name)
        return item

    def verify_output_folder(self, folder_id):
        return self.folders[folder_id]

    def upload(self, local_path, folder_id, filename=None, *, expected_checksum=None):
        self._assert_attempt(folder_id, filename)
        self.mutations.append(("file", filename))
        if self.upload_error:
            raise TimeoutError("Sensitive synthetic details")
        data = local_path.read_bytes()
        digest = sha256(data).hexdigest()
        assert digest == expected_checksum
        return SimpleNamespace(
            source_type=SourceType.ONEDRIVE, drive_id=self.output_drive_id,
            remote_item_id=f"file-{len(self.mutations)}", etag="published-version",
            name=filename, sha256=digest, size_bytes=len(data),
        )


@unittest.skipUnless(os.name == "posix", "Persistent cloud publication requires POSIX")
class TestCloudPublicationExecution(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "workspace"
        self.root.mkdir(mode=0o700)
        self.config = SimpleNamespace(
            configuration_hash=lambda: "a" * 64,
            source=SimpleNamespace(type=SourceType.ONEDRIVE, extensions=(".xlsx",), recursive=False),
            destination=SimpleNamespace(
                type=SourceType.ONEDRIVE, timestamped_folder=True, overwrite=False,
                folder_prefix="TEST", filename_suffix="_values_only",
            ),
            processing=SimpleNamespace(max_workers=1, values_only=True),
            orchestration=SimpleNamespace(
                working_directory=self.root, failure_policy=SimpleNamespace(value="continue"),
                checkpoints=True, skip_duplicate_content=False,
            ),
            governance=SimpleNamespace(include_cell_values_in_logs=False),
            security=SimpleNamespace(
                max_file_size_mb=10, cleanup_temporary_files=True,
                retain_failed_files=False, redact_sensitive_logs=True,
            ),
            validation=SimpleNamespace(
                checksum=True, verify_source_unchanged=True, verify_upload=True,
                detect_data_loss=True, fail_on_validation_error=True,
            ),
        )
        self.sources = [self.make_source("s1", "private-a.xlsx"), self.make_source("s2", "private-b.xlsx")]
        self.connector = FakeConnector(self.root, self.sources)
        self.processor = FakeProcessor()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("exceltrust.orchestration.connector_runtime.ConnectorRuntime.validate_configuration"))
        stack.enter_context(patch("exceltrust.orchestration.cloud_execution.StorageCapacityManager", FakeCapacity))
        stack.enter_context(patch("exceltrust.orchestration.cloud_publication_execution.TemporaryWorkspace", FakeWorkspace))
        stack.enter_context(patch("exceltrust.orchestration.cloud_execution.TemporaryWorkspace", FakeWorkspace))
        stack.enter_context(patch.object(FakeWorkspace, "fail_cleanup", False))
        self.executor = self.new_executor()

    @staticmethod
    def make_source(item, name):
        return FileMetadata(
            name=name, extension=".xlsx", size_bytes=len(item.encode()),
            source_type=SourceType.ONEDRIVE, drive_id="source-drive",
            remote_item_id=item, etag="source-version",
        )

    def new_executor(self):
        return CloudPublicationExecutor(
            self.config, connector_factory=lambda config: self.connector, processor=self.processor,
        )

    def execute(self):
        return self.executor.run(confirm_publication=True)

    def test_explicit_confirmation_required(self):
        for value in (False, None, 1, "yes"):
            with self.subTest(value=value):
                with self.assertRaises(PipelineError):
                    self.executor.run(confirm_publication=value)
        self.assertEqual(self.connector.connect_count, 0)
        self.assertFalse((self.root / "cloud-publications").exists())

    def test_preview_remains_read_only(self):
        preview = CloudPreviewExecutor(
            self.config, connector_factory=lambda config: self.connector, processor=self.processor,
        )
        result = preview.run()
        self.assertEqual(result["validated_files"], 2)
        self.assertEqual(result["published_files"], 0)
        self.assertEqual(self.connector.mutations, [])
        self.assertFalse((self.root / "cloud-publications").exists())

    def test_validation_then_verified_publication_and_cleanup(self):
        result = self.execute()
        self.assertTrue(result["passed"])
        self.assertEqual(result["published_files"], 2)
        self.assertTrue(result["journal_completed"])
        self.assertEqual(self.connector.connect_count, 1)
        self.assertEqual(self.connector.close_count, 1)
        self.assertEqual(self.connector.mutations[1], ("folder", "values"))
        self.assertEqual(self.connector.mutations[2:], [
            ("file", "private-a_values_only.xlsx"), ("file", "private-b_values_only.xlsx"),
        ])
        self.assertEqual(self.processor.events, ["process", "verify", "process", "verify"])
        self.assertEqual(len(result["journal_records"]), 4)
        self.assertTrue(all(r["status"] == "verified" for r in result["journal_records"]))
        self.assertTrue(all(r["workspace_cleanup"] == "verified" for r in result["results"]))
        self.assertTrue(all(not path.exists() for path in self.connector.downloaded_paths))
        for private in ("private-a.xlsx", "private-a_values_only.xlsx", "source-drive", "source-version"):
            self.assertNotIn(private, str(result))

    def test_rejected_files_never_create_remote_folders(self):
        self.processor.reject = True
        result = self.execute()
        self.assertEqual(result["rejected_files"], 2)
        self.assertEqual(result["published_files"], 0)
        self.assertEqual(self.connector.mutations, [])
        self.assertTrue(result["journal_completed"])
        self.assertFalse(result["passed"])

    def test_processing_failure_continue_does_not_publish(self):
        self.processor.fail = True
        result = self.execute()
        self.assertEqual(result["failed_files"], 2)
        self.assertEqual(self.connector.mutations, [])
        self.assertTrue(result["journal_completed"])

    def test_stop_policy_preserved(self):
        self.processor.reject = True
        self.config.orchestration.failure_policy.value = "stop"
        result = self.execute()
        self.assertEqual(result["rejected_files"], 1)
        self.assertEqual(result["unprocessed_files"], 1)
        self.assertEqual(self.connector.mutations, [])

    def test_capacity_failure_blocks_download_and_publish(self):
        self.executor.capacity.fail = True
        result = self.execute()
        self.assertEqual(result["failed_files"], 2)
        self.assertEqual(self.connector.download_count, 0)
        self.assertEqual(self.connector.mutations, [])

    def test_changed_source_blocks_download(self):
        self.connector.source_ok = False
        result = self.execute()
        self.assertEqual(result["failed_files"], 2)
        self.assertEqual(self.connector.download_count, 0)
        self.assertEqual(self.connector.mutations, [])

    def test_name_collision_prevents_all_remote_mutations(self):
        self.sources[1].name = "PRIVATE-A.xlsx"
        with self.assertRaises(PipelineError):
            self.execute()
        self.assertEqual(self.connector.mutations, [])
        self.assertEqual(self.connector.download_count, 0)
        self.assertEqual(list(self.root.glob("cloud-publications/*/*/journal.sqlite")), [])

    def test_empty_discovery_no_remote_writes(self):
        self.sources.clear()
        result = self.execute()
        self.assertEqual(result["run_status"], "no_files")
        self.assertFalse(result["passed"])
        self.assertEqual(self.connector.mutations, [])

    def test_upload_uncertainty_stops_even_when_continue(self):
        self.connector.upload_error = True
        result = self.execute()
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["failed_files"], 1)
        self.assertEqual(result["unprocessed_files"], 1)
        self.assertEqual(result["unresolved_mutations"], 1)
        self.assertEqual(result["results"][0]["publication_state"], "uncertain")
        self.assertEqual(len(self.connector.mutations), 3)
        with self.assertRaises(CheckpointError):
            self.new_executor().run(confirm_publication=True)
        self.assertEqual(len(self.connector.mutations), 3)
        self.assertEqual(self.connector.connect_count, 1)

    def test_folder_uncertainty_stops_before_file_upload(self):
        self.connector.folder_error = True
        result = self.execute()
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["unprocessed_files"], 1)
        self.assertEqual(result["unresolved_mutations"], 1)
        self.assertEqual(len(self.connector.mutations), 1)
        self.assertEqual(result["results"][0]["publication_state"], "not_attempted")

    def test_cleanup_failure_preserves_verified_publication_and_stops(self):
        FakeWorkspace.fail_cleanup = True
        result = self.execute()
        self.assertEqual(result["published_files"], 1)
        self.assertEqual(result["cleanup_failures"], 1)
        self.assertEqual(result["unprocessed_files"], 1)
        self.assertFalse(result["passed"])
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["results"][0]["publication_state"], "verified")
        self.assertEqual(result["results"][0]["failure_stage"], "workspace_cleanup")

    def test_connector_close_failure_leaves_run_unsealed(self):
        self.connector.close_error = True
        with self.assertRaises(PipelineError):
            self.execute()
        self.assertEqual(len(self.connector.mutations), 4)
        with self.assertRaises(CheckpointError):
            self.new_executor().run(confirm_publication=True)

    def test_missing_required_validation_disables_publication(self):
        self.config.validation.verify_upload = False
        with self.assertRaises(PipelineError):
            self.execute()
        self.assertEqual(self.connector.connect_count, 0)

    def test_new_run_allowed_after_sealed_success(self):
        self.assertTrue(self.execute()["passed"])
        self.assertTrue(self.new_executor().run(confirm_publication=True)["passed"])
        self.assertEqual(len(self.connector.mutations), 8)

    def test_preflight_failure_does_not_allocate_run(self):
        with patch(
            "exceltrust.orchestration.connector_runtime.ConnectorRuntime.validate_configuration",
            side_effect=PipelineError("Synthetic preflight failure"),
        ):
            with self.assertRaises(PipelineError):
                self.execute()
        self.assertEqual(self.connector.connect_count, 0)
        self.assertEqual(list(self.root.glob("cloud-publications/*/*/journal.sqlite")), [])

    def test_journal_allocation_failure_prevents_mutations(self):
        with patch(
            "exceltrust.orchestration.cloud_run_store.CloudPublicationJournal",
            side_effect=CheckpointError("Synthetic journal failure"),
        ):
            with self.assertRaises(CheckpointError):
                self.execute()
        self.assertEqual(self.connector.mutations, [])
        self.assertEqual(self.connector.download_count, 0)

    def test_candidate_size_rejected_before_folder_creation(self):
        original = self.processor.process
        def oversized(*args, **kwargs):
            result = original(*args, **kwargs)
            result.destination_size_bytes = 11 * 1024 * 1024
            return result
        with patch.object(self.processor, "process", side_effect=oversized):
            result = self.execute()
        self.assertEqual(self.connector.mutations, [])
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["unprocessed_files"], 1)

    def test_publication_commit_failure_never_reports_success(self):
        original = CloudPublicationJournal.confirm
        def fail_file(journal, receipt):
            if receipt.etag is not None:
                raise CheckpointError("Synthetic confirmation failure")
            return original(journal, receipt)
        with patch.object(CloudPublicationJournal, "confirm", fail_file):
            result = self.execute()
        self.assertEqual(result["published_files"], 0)
        self.assertEqual(result["unresolved_mutations"], 1)
        self.assertTrue(result["reconciliation_required"])
        self.assertEqual(result["unprocessed_files"], 1)
