"""Offline integration of folder creation, publication, and recovery evidence."""

from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.connectors.remote_verification import RemoteVerificationEvidence
from exceltrust.exceptions import (
    CheckpointError, PipelineError, RemoteFolderCreationUncertainError,
    RemotePublicationUncertainError, RemoteVerificationError,
)
from exceltrust.orchestration.cloud_folder_publication import CloudFolderPublisher
from exceltrust.orchestration.cloud_journal import CloudPublicationJournal
from exceltrust.orchestration.cloud_publisher import CloudPublisher
from exceltrust.orchestration.cloud_recovery import CloudRecoveryInspector


class FakeConnector:
    output_drive_id = "drive"
    output_parent_id = "anchor"

    def __init__(self, journal):
        self.journal = journal
        self.folders = {}
        self.mutations = []
        self.error = None
        self.after_upload = lambda: None

    def _assert_attempt(self, parent, name):
        attempts = [r for r in self.journal.records() if r.status == "attempting"]
        assert len(attempts) == 1
        assert attempts[0].intent.parent_id == parent
        assert attempts[0].intent.name == name
        self.mutations.append(name)
        if self.error is not None:
            raise self.error

    def create_named_output_folder(self, name):
        return self.create_output_subfolder(self.output_parent_id, name)

    def create_output_subfolder(self, parent_id, name):
        self._assert_attempt(parent_id, name)
        item_id = f"folder-{len(self.folders)}"
        self.folders[item_id] = RemoteFolderIdentity("drive", item_id, parent_id, name)
        return item_id

    def verify_output_folder(self, folder_id):
        return self.folders[folder_id]

    def verify_source(self, source):
        return True

    def upload(self, local_path, folder_id, filename=None, *, expected_checksum=None):
        self._assert_attempt(folder_id, filename)
        data = local_path.read_bytes()
        self.after_upload()
        return SimpleNamespace(
            source_type="onedrive", drive_id="drive", remote_item_id=f"file-{len(self.mutations)}",
            etag="version-2", name=filename, sha256=sha256(data).hexdigest(), size_bytes=len(data),
        )


@unittest.skipUnless(os.name == "posix", "Private journal requires POSIX")
class TestCloudDurablePublication(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.path = self.directory / "journal.sqlite"
        self.journal = CloudPublicationJournal(self.path, "run", "a" * 64, create=True)
        self.connector = FakeConnector(self.journal)
        self.folders = CloudFolderPublisher(self.connector, self.journal)
        self.publisher = CloudPublisher(self.connector, journal=self.journal)
        snapshot = self.directory / "source.xlsx"
        candidate = self.directory / "candidate.xlsx"
        snapshot.write_bytes(b"source data")
        candidate.write_bytes(b"output data")
        self.source = SimpleNamespace(
            source_type="onedrive", drive_id="drive", remote_item_id="source-item",
            etag="version-1", name="source.xlsx", sha256=sha256(b"source data").hexdigest(),
            size_bytes=len(b"source data"),
        )
        self.outcome = SimpleNamespace(
            source=snapshot, destination=candidate, source_checksum=self.source.sha256,
            source_size_bytes=self.source.size_bytes, destination_checksum=sha256(b"output data").hexdigest(),
            destination_size_bytes=len(b"output data"), can_publish=True,
        )

    def reopen(self):
        return CloudPublicationJournal(self.path, "run", "a" * 64)

    def plan(self):
        root = self.folders.create_root("TEST")
        return self.publisher.prepare(self.source, self.outcome, root.item_id, "output.xlsx")

    def decisions(self, **kwargs):
        return CloudRecoveryInspector(self.reopen()).assess(**kwargs)

    def test_folder_and_child_claims_precede_writes(self):
        root = self.folders.create_root("TEST")
        child = self.folders.create_subfolder(root, "values")
        self.assertEqual(child.parent_id, root.item_id)
        self.assertEqual([r.status for r in self.reopen().records()], ["verified", "verified"])

    def test_folder_claim_failure_prevents_post(self):
        with patch.object(self.journal, "begin", side_effect=CheckpointError("simulated")):
            with self.assertRaises(CheckpointError):
                self.folders.create_root("TEST")
        self.assertEqual(self.connector.mutations, [])
        self.assertEqual(self.reopen().records()[0].status, "prepared")

    def test_folder_timeout_blocks_new_session_writes(self):
        self.connector.error = TimeoutError("private")
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.folders.create_root("TEST")
        fresh = FakeConnector(self.reopen())
        with self.assertRaises(CheckpointError):
            CloudFolderPublisher(fresh, fresh.journal).create_root("TEST")
        self.assertEqual(fresh.mutations, [])
        self.assertEqual(self.reopen().records()[0].status, "uncertain")

    def test_folder_verification_failure_is_uncertain(self):
        with patch.object(self.connector, "verify_output_folder", side_effect=RuntimeError):
            with self.assertRaises(RemoteFolderCreationUncertainError):
                self.folders.create_root("TEST")
        self.assertEqual(self.reopen().records()[0].status, "uncertain")

    def test_prepare_records_no_file_mutation(self):
        plan = self.plan()
        self.assertEqual(len(self.connector.mutations), 1)
        self.assertEqual(self.reopen().records()[-1].status, "prepared")
        self.assertEqual(self.reopen().records()[-1].intent.operation_id, plan.publication_id)
        self.assertEqual(self.decisions()[-1].action, "not_attempted")

    def test_success_requires_durable_verified_receipt(self):
        plan = self.plan()
        receipt = self.publisher.publish(plan, self.source)
        record = self.reopen().records()[-1]
        self.assertEqual(record.status, "verified")
        self.assertEqual(record.receipt.item_id, receipt.remote_item_id)
        self.assertEqual(record.receipt.sha256, plan.sha256)
        self.assertEqual(len(self.connector.mutations), 2)

    def test_file_claim_failure_prevents_upload(self):
        plan = self.plan()
        with patch.object(self.journal, "begin", side_effect=CheckpointError("simulated")):
            with self.assertRaises(CheckpointError):
                self.publisher.publish(plan, self.source)
        self.assertEqual(len(self.connector.mutations), 1)
        self.assertTrue(self.publisher.blocked)
        self.assertEqual(self.reopen().records()[-1].status, "prepared")

    def test_upload_timeout_persists_uncertainty(self):
        plan = self.plan()
        self.connector.error = TimeoutError("private")
        with self.assertRaises(RemotePublicationUncertainError):
            self.publisher.publish(plan, self.source)
        self.assertEqual(self.reopen().records()[-1].status, "uncertain")
        other = CloudPublisher(self.connector, journal=self.reopen())
        with self.assertRaises(PipelineError):
            other.prepare(self.source, self.outcome, plan.folder.item_id, "different.xlsx")
        self.assertEqual(len(self.connector.mutations), 2)

    def test_upload_confirm_failure_does_not_report_success(self):
        plan = self.plan()
        with patch.object(self.journal, "confirm", side_effect=CheckpointError("simulated")):
            with self.assertRaises(RemoteVerificationError):
                self.publisher.publish(plan, self.source)
        self.assertEqual(self.reopen().records()[-1].status, "uncertain")
        self.assertEqual(len(self.connector.mutations), 2)

    def test_interrupt_is_durable(self):
        plan = self.plan()
        self.connector.error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.publisher.publish(plan, self.source)
        self.assertEqual(self.reopen().records()[-1].status, "uncertain")

    def test_recovery_requires_independent_probes(self):
        self.publisher.publish(self.plan(), self.source)
        original = self.reopen().records()
        self.assertEqual([d.action for d in self.decisions()], ["manual_review", "manual_review"])
        verified = self.decisions(
            verify_folder=lambda expected: self.connector.verify_output_folder(expected.item_id),
            verify_file=lambda expected: RemoteVerificationEvidence(
                expected, expected.sha256, expected.size_bytes, True,
            ),
            verify_source=lambda source: True,
        )
        self.assertEqual([d.action for d in verified], ["skip", "skip"])
        self.assertEqual(self.reopen().records(), original)
        self.assertEqual(len(self.connector.mutations), 2)

    def test_recovery_rejects_changed_evidence(self):
        self.publisher.publish(self.plan(), self.source)
        for probe in (
            lambda expected: RemoteVerificationEvidence(expected, "0" * 64, expected.size_bytes, True),
            lambda expected: RemoteVerificationEvidence(expected, expected.sha256, expected.size_bytes, False),
            lambda expected: RemoteVerificationEvidence(replace(expected, etag="changed"), expected.sha256, expected.size_bytes, True),
        ):
            with self.subTest(probe=probe):
                results = self.decisions(verify_file=probe, verify_source=lambda source: True)
                self.assertEqual(results[-1].action, "manual_review")

    def test_recovery_refuses_changed_source(self):
        self.publisher.publish(self.plan(), self.source)
        checks = iter([True, False])
        result = self.decisions(
            verify_file=lambda expected: RemoteVerificationEvidence(expected, expected.sha256, expected.size_bytes, True),
            verify_source=lambda source: next(checks),
        )
        self.assertEqual(result[-1].action, "manual_review")

    def test_recovery_never_retries_attempting_or_uncertain(self):
        plan = self.plan()
        self.connector.error = TimeoutError()
        with self.assertRaises(RemotePublicationUncertainError):
            self.publisher.publish(plan, self.source)
        with patch.object(self.connector, "verify_output_folder", wraps=self.connector.verify_output_folder) as verify:
            decisions = self.decisions(verify_folder=lambda folder: verify(folder.item_id))
            self.assertEqual(decisions[-1].action, "manual_review")
            self.assertEqual(verify.call_count, 1)
        self.assertEqual(len(self.connector.mutations), 2)
