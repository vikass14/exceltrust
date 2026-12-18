"""Offline contract tests for the cloud publisher abstraction."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import unittest

from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.exceptions import (
    PipelineError,
    RemoteFolderCreationUncertainError,
    RemotePublicationUncertainError,
    RemoteVerificationError,
    UploadError,
)
from exceltrust.orchestration.cloud_publisher import CloudPublisher


class FakeConnector:
    def __init__(self):
        self.folder = RemoteFolderIdentity("drive", "out", "parent", "run")
        self.source_ok = True
        self.events = []
        self.error = None
        self.result_changes = {}
        self.after_upload = lambda: None

    def verify_source(self, source):
        self.events.append("source")
        return self.source_ok

    def verify_output_folder(self, folder_id):
        self.events.append("folder")
        if folder_id != self.folder.item_id:
            raise PipelineError("Unknown fake destination")
        return self.folder

    def upload(self, local_path, folder_id, filename=None, *, expected_checksum=None):
        self.events.append("upload")
        self.upload_arguments = (local_path, folder_id, filename, expected_checksum)
        if self.error is not None:
            raise self.error
        data = local_path.read_bytes()
        result = {
            "source_type": "onedrive", "drive_id": self.folder.drive_id,
            "remote_item_id": "created-file", "etag": "version-2",
            "name": filename, "size_bytes": len(data), "sha256": sha256(data).hexdigest(),
        }
        result.update(self.result_changes)
        self.after_upload()
        return SimpleNamespace(**result)


class TestCloudPublisher(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name).resolve()
        self.snapshot = root / "snapshot.xlsx"
        self.candidate = root / "candidate.xlsx"
        self.snapshot.write_bytes(b"source data")
        self.candidate.write_bytes(b"output data")
        self.source = SimpleNamespace(
            source_type="onedrive", drive_id="drive", remote_item_id="source-item",
            etag="version-1", name="input.xlsx", sha256=sha256(b"source data").hexdigest(),
            size_bytes=len(b"source data"),
        )
        self.outcome = SimpleNamespace(
            source=self.snapshot, destination=self.candidate,
            source_checksum=self.source.sha256, source_size_bytes=self.source.size_bytes,
            destination_checksum=sha256(b"output data").hexdigest(),
            destination_size_bytes=len(b"output data"), can_publish=True,
        )
        self.connector = FakeConnector()
        self.publisher = CloudPublisher(self.connector)

    def prepare(self, name="published.xlsx", folder="out"):
        return self.publisher.prepare(self.source, self.outcome, folder, name)

    def assert_no_upload(self):
        self.assertNotIn("upload", self.connector.events)

    def test_prepare_is_read_only(self):
        plan = self.prepare()
        self.assertEqual(plan.filename, "published.xlsx")
        self.assertEqual(plan.sha256, self.outcome.destination_checksum)
        self.assertEqual(plan.folder, self.connector.folder)
        self.assert_no_upload()

    def test_successful_publication(self):
        plan = self.prepare()
        self.connector.events.clear()
        receipt = self.publisher.publish(plan, self.source)
        self.assertEqual(self.connector.events, ["folder", "source", "upload", "folder", "source"])
        self.assertEqual(
            self.connector.upload_arguments,
            (self.candidate, "out", "published.xlsx", self.outcome.destination_checksum),
        )
        self.assertEqual(receipt.remote_item_id, "created-file")
        self.assertEqual(receipt.etag, "version-2")
        self.assertEqual(receipt.sha256, plan.sha256)
        self.assertEqual(receipt.to_dict()["publication_state"], "verified")
        self.assertFalse(self.publisher.blocked)

    def test_receipt_reporting_excludes_remote_and_local_identifiers(self):
        receipt = self.publisher.publish(self.prepare(), self.source)
        self.assertEqual(set(receipt.to_dict()), {
            "publication_id", "publication_state", "source_checksum",
            "destination_checksum", "destination_size_bytes",
        })
        self.assertNotIn("created-file", repr(receipt))
        self.assertNotIn("published.xlsx", repr(receipt))
        self.assertNotIn("version-2", repr(receipt))

    def test_plan_repr_excludes_paths_and_identifiers(self):
        plan = self.prepare()
        for value in ("snapshot.xlsx", "candidate.xlsx", "source-item", "version-1", "published.xlsx"):
            self.assertNotIn(value, repr(plan))

    def test_rejected_workbook_never_contacts_connector(self):
        self.outcome.can_publish = False
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assertEqual(self.connector.events, [])

    def test_invalid_names(self):
        for name in ("", "../out.xlsx", "out.xlsm", "bad?file.xlsx", "CON.xlsx", "out.xlsx ", "out"):
            with self.subTest(name=name):
                with self.assertRaises(PipelineError):
                    self.prepare(name)
        self.assert_no_upload()

    def test_missing_source_evidence(self):
        for attr, value in (
            ("etag", None), ("drive_id", ""), ("remote_item_id", ""),
            ("sha256", "bad"), ("size_bytes", 0), ("size_bytes", True), ("source_type", "local"),
        ):
            with self.subTest(attr=attr, value=value):
                original = getattr(self.source, attr)
                setattr(self.source, attr, value)
                with self.assertRaises(PipelineError):
                    self.prepare()
                setattr(self.source, attr, original)
        self.assert_no_upload()

    def test_outcome_source_identity_mismatch(self):
        self.outcome.source_checksum = "0" * 64
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_wrong_candidate_size(self):
        self.outcome.destination_size_bytes += 1
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_same_size_candidate_mutation(self):
        self.candidate.write_bytes(b"altered!!!!")
        self.assertEqual(self.candidate.stat().st_size, self.outcome.destination_size_bytes)
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_unknown_folder(self):
        with self.assertRaises(PipelineError):
            self.prepare(folder="unowned")
        self.assert_no_upload()

    def test_unverified_cloud_source(self):
        self.connector.source_ok = False
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_source_changed_after_preparation(self):
        plan = self.prepare()
        self.source.etag = "other"
        with self.assertRaises(PipelineError):
            self.publisher.publish(plan, self.source)
        self.assert_no_upload()

    def test_source_snapshot_changed_after_preparation(self):
        plan = self.prepare()
        self.snapshot.write_bytes(b"other bytes")
        with self.assertRaises(PipelineError):
            self.publisher.publish(plan, self.source)
        self.assert_no_upload()

    def test_candidate_changed_after_preparation(self):
        plan = self.prepare()
        self.candidate.write_bytes(b"other bytes")
        with self.assertRaises(PipelineError):
            self.publisher.publish(plan, self.source)
        self.assert_no_upload()

    def test_missing_candidate(self):
        plan = self.prepare()
        self.candidate.unlink()
        with self.assertRaises(PipelineError):
            self.publisher.publish(plan, self.source)
        self.assert_no_upload()

    def test_candidate_symlink(self):
        self.candidate.unlink()
        try:
            self.candidate.symlink_to(self.snapshot)
        except (OSError, NotImplementedError):
            self.skipTest("Symbolic links unavailable")
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_candidate_hardlink(self):
        other = self.candidate.with_name("duplicate.xlsx")
        try:
            os.link(self.candidate, other)
        except (OSError, NotImplementedError):
            self.skipTest("Hard links unavailable")
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_symlink_directory_rejected(self):
        link = self.candidate.parent / "directory-link"
        try:
            link.symlink_to(self.candidate.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symbolic links unavailable")
        self.outcome.destination = link / self.candidate.name
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_candidate_and_source_cannot_be_same_file(self):
        self.outcome.destination = self.snapshot
        self.outcome.destination_checksum = self.outcome.source_checksum
        self.outcome.destination_size_bytes = self.outcome.source_size_bytes
        with self.assertRaises(PipelineError):
            self.prepare()
        self.assert_no_upload()

    def test_destination_changed_after_preparation(self):
        plan = self.prepare()
        self.connector.folder = replace(self.connector.folder, parent_id="moved")
        with self.assertRaises(PipelineError):
            self.publisher.publish(plan, self.source)
        self.assert_no_upload()

    def test_duplicate_case_insensitive_target(self):
        self.prepare()
        with self.assertRaises(PipelineError):
            self.prepare("PUBLISHED.xlsx")
        self.assert_no_upload()

    def test_forged_plan_rejected(self):
        plan = self.prepare()
        with self.assertRaises(PipelineError):
            self.publisher.publish(replace(plan, filename="other.xlsx"), self.source)
        self.assert_no_upload()

    def test_cross_publisher_plan_rejected(self):
        plan = self.prepare()
        other = CloudPublisher(self.connector)
        with self.assertRaises(PipelineError):
            other.publish(plan, self.source)
        self.assert_no_upload()

    def test_repeated_success_is_refused(self):
        plan = self.prepare()
        self.publisher.publish(plan, self.source)
        with self.assertRaises(PipelineError):
            self.publisher.publish(plan, self.source)
        self.assertEqual(self.connector.events.count("upload"), 1)

    def test_independent_target_can_publish_after_success(self):
        first = self.prepare()
        second = self.prepare("second.xlsx")
        self.publisher.publish(first, self.source)
        self.connector.result_changes["remote_item_id"] = "created-file-2"
        self.publisher.publish(second, self.source)
        self.assertEqual(self.connector.events.count("upload"), 2)

    def test_unknown_upload_outcome_blocks_all_future_work(self):
        first = self.prepare()
        second = self.prepare("second.xlsx")
        self.connector.error = TimeoutError("private-synthetic-token")
        with self.assertRaises(RemotePublicationUncertainError) as caught:
            self.publisher.publish(first, self.source)
        self.assertNotIn("private-synthetic-token", str(caught.exception))
        self.assertTrue(self.publisher.blocked)
        with self.assertRaises(RemotePublicationUncertainError):
            self.publisher.publish(second, self.source)
        with self.assertRaises(RemotePublicationUncertainError):
            self.prepare("third.xlsx")
        self.assertEqual(self.connector.events.count("upload"), 1)

    def test_connector_upload_error_is_conservatively_uncertain(self):
        self.connector.error = UploadError("opaque connector failure")
        with self.assertRaises(RemotePublicationUncertainError):
            self.publisher.publish(self.prepare(), self.source)
        self.assertTrue(self.publisher.blocked)

    def test_connector_verification_error_preserved(self):
        self.connector.error = RemoteVerificationError("private detail")
        with self.assertRaises(RemoteVerificationError) as caught:
            self.publisher.publish(self.prepare(), self.source)
        self.assertNotIn("private detail", str(caught.exception))
        self.assertTrue(self.publisher.blocked)

    def test_folder_uncertainty_preserved(self):
        self.connector.error = RemoteFolderCreationUncertainError("private detail")
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.publisher.publish(self.prepare(), self.source)
        self.assertTrue(self.publisher.blocked)

    def test_interrupted_upload_blocks_future_mutations(self):
        self.connector.error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.publisher.publish(self.prepare(), self.source)
        self.assertTrue(self.publisher.blocked)

    def test_inconsistent_returned_metadata_blocks_all_future_work(self):
        for key, value in (
            ("source_type", "local"),
            ("drive_id", "wrong-drive"),
            ("remote_item_id", ""),
            ("remote_item_id", "source-item"),
            ("remote_item_id", "out"),
            ("etag", None),
            ("name", "unexpected.xlsx"),
            ("size_bytes", 999),
            ("size_bytes", True),
            ("sha256", "0" * 64),
        ):
            with self.subTest(key=key, value=value):
                connector = FakeConnector()
                connector.result_changes[key] = value
                publisher = CloudPublisher(connector)
                plan = publisher.prepare(self.source, self.outcome, "out", "output.xlsx")
                with self.assertRaises(RemoteVerificationError):
                    publisher.publish(plan, self.source)
                self.assertTrue(publisher.blocked)
                self.assertEqual(connector.events.count("upload"), 1)

    def test_source_changes_during_upload(self):
        plan = self.prepare()
        self.connector.after_upload = lambda: setattr(self.source, "etag", "changed")
        with self.assertRaises(RemoteVerificationError):
            self.publisher.publish(plan, self.source)
        self.assertTrue(self.publisher.blocked)

    def test_destination_changes_during_upload(self):
        plan = self.prepare()
        self.connector.after_upload = lambda: setattr(
            self.connector, "folder", replace(plan.folder, parent_id="moved"),
        )
        with self.assertRaises(RemoteVerificationError):
            self.publisher.publish(plan, self.source)
        self.assertTrue(self.publisher.blocked)

    def test_candidate_changes_during_upload(self):
        plan = self.prepare()
        self.connector.after_upload = lambda: self.candidate.write_bytes(b"other bytes")
        with self.assertRaises(RemoteVerificationError):
            self.publisher.publish(plan, self.source)
        self.assertTrue(self.publisher.blocked)


if __name__ == "__main__":
    unittest.main()
