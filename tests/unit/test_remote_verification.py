"""Independent remote verification tests using only synthetic bytes and mocks."""

from dataclasses import replace
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from exceltrust.connectors.remote_folders import RemoteFolderIdentity
from exceltrust.connectors.remote_verification import (
    RemoteFileExpectation,
    RemotePublicationVerifier,
    check_verification_capacity,
)
from exceltrust.exceptions import RemoteVerificationError


CONTENT = b"synthetic workbook"


class TestRemoteVerification(unittest.TestCase):

    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.folder = RemoteFolderIdentity("drive", "folder", "parent", "run")
        self.expected = RemoteFileExpectation(
            self.folder, "file-id", "result.xlsx", "etag",
            len(CONTENT), hashlib.sha256(CONTENT).hexdigest(),
        )
        self.meta = {
            "id": "file-id",
            "name": "result.xlsx",
            "eTag": "etag",
            "size": len(CONTENT),
            "file": {},
            "parentReference": {"driveId": "drive", "id": "folder"},
        }
        self.order = []
        self.download_path = None

        def read(drive, item_id):
            self.order.append("metadata")
            self.assertEqual((drive, item_id), ("drive", "file-id"))
            return self.meta.copy()

        def download(path):
            self.order.append("download")
            self.download_path = path
            path.write_bytes(CONTENT)

        def folder(folder_id):
            self.order.append("folder")
            self.assertEqual(folder_id, "folder")
            return self.folder

        self.read = Mock(side_effect=read)
        self.download = Mock(side_effect=download)
        self.verify_folder = Mock(side_effect=folder)
        self.verifier = RemotePublicationVerifier(
            read_item=self.read,
            download=self.download,
            verify_folder=self.verify_folder,
            max_bytes=1024,
            reserve_bytes=0,
            temporary_root=self.root,
        )

    def test_verified_evidence_and_cleanup(self):
        evidence = self.verifier.verify(self.expected)
        self.assertEqual(self.order, ["folder", "metadata", "download", "metadata", "folder"])
        self.assertEqual(evidence.sha256, self.expected.sha256)
        self.assertTrue(evidence.cleanup_verified)
        self.assertEqual(evidence.size_bytes, len(CONTENT))
        self.assertEqual(self.download_path.name, "readback.bin")
        self.assertFalse(self.download_path.parent.exists())

    def test_serialization_redacts_identifiers(self):
        evidence = self.verifier.verify(self.expected)
        self.assertEqual(set(evidence.to_dict()), {
            "remote_verification", "destination_checksum",
            "destination_size_bytes", "verification_cleanup",
        })
        self.assertNotIn("file-id", repr(evidence))
        self.assertNotIn("result.xlsx", repr(evidence))
        self.assertNotIn("etag", repr(evidence))

    def test_invalid_expected_fields(self):
        for changes in (
            {"item_id": ""}, {"item_id": ".."}, {"item_id": "folder"},
            {"item_id": "parent"}, {"item_id": "bad/id"}, {"item_id": "a%2f"},
            {"filename": "../bad.xlsx"}, {"filename": "a\\b.xlsx"},
            {"etag": ""}, {"etag": None}, {"size_bytes": 0}, {"size_bytes": True},
            {"size_bytes": 1025}, {"sha256": "bad"},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(RemoteVerificationError):
                    self.verifier.verify(replace(self.expected, **changes))
        self.read.assert_not_called()
        self.download.assert_not_called()

    def test_invalid_folder_identity(self):
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(replace(self.expected, folder=replace(self.folder, drive_id="..")))
        self.download.assert_not_called()

    def test_folder_not_verified_before_download(self):
        self.verify_folder.side_effect = None
        self.verify_folder.return_value = replace(self.folder, parent_id="moved")
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.read.assert_not_called()
        self.download.assert_not_called()

    def test_folder_changed_after_download(self):
        self.verify_folder.side_effect = [self.folder, replace(self.folder, parent_id="moved")]
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.download.assert_called_once()
        self.assertFalse(self.download_path.parent.exists())

    def test_metadata_mismatch_blocks_readback(self):
        for mutation in (
            {"id": "wrong"}, {"name": "wrong.xlsx"}, {"eTag": "changed"},
            {"size": 0}, {"size": True}, {"size": float(len(CONTENT))},
            {"file": None}, {"folder": {}}, {"deleted": {}},
            {"remoteItem": {}}, {"package": {}}, {"root": {}},
            {"parentReference": None},
            {"parentReference": {"driveId": "wrong", "id": "folder"}},
            {"parentReference": {"driveId": "drive", "id": "wrong"}},
        ):
            with self.subTest(mutation=mutation):
                self.read.side_effect = None
                self.read.return_value = self.meta | mutation
                with self.assertRaises(RemoteVerificationError):
                    self.verifier.verify(self.expected)
        self.download.assert_not_called()

    def test_metadata_changed_after_download(self):
        self.read.side_effect = [self.meta, self.meta | {"eTag": "changed"}]
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.download.assert_called_once()
        self.assertFalse(self.download_path.parent.exists())

    def test_metadata_missing(self):
        self.read.side_effect = None
        self.read.return_value = None
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.download.assert_not_called()

    def test_read_failure_redacted(self):
        self.read.side_effect = TimeoutError("private-synthetic-token")
        with self.assertRaises(RemoteVerificationError) as caught:
            self.verifier.verify(self.expected)
        self.assertNotIn("private-synthetic-token", str(caught.exception))
        self.download.assert_not_called()

    def test_corrupt_same_size_readback(self):
        self.download.side_effect = lambda path: path.write_bytes(b"x" * len(CONTENT))
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_size_readback(self):
        self.download.side_effect = lambda path: path.write_bytes(CONTENT + b"x")
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.assertFalse(list(self.root.iterdir()))

    def test_missing_readback(self):
        self.download.side_effect = lambda path: None
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.assertFalse(list(self.root.iterdir()))

    def test_readback_symlink_rejected(self):
        external = self.root / "external"
        external.write_bytes(CONTENT)
        try:
            probe = self.root / "probe"
            probe.symlink_to(external)
            probe.unlink()
        except (OSError, NotImplementedError):
            self.skipTest("Symbolic links unavailable")
        self.download.side_effect = lambda path: path.symlink_to(external)
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.assertEqual(external.read_bytes(), CONTENT)
        self.assertEqual(list(self.root.iterdir()), [external])

    def test_readback_hardlink_rejected(self):
        external = self.root / "external"
        external.write_bytes(CONTENT)
        try:
            probe = self.root / "probe"
            os.link(external, probe)
            probe.unlink()
        except (OSError, NotImplementedError):
            self.skipTest("Hard links unavailable")
        self.download.side_effect = lambda path: os.link(external, path)
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.assertEqual(external.read_bytes(), CONTENT)
        self.assertEqual(list(self.root.iterdir()), [external])

    def test_download_failure_cleans_partial_readback(self):
        def download(path):
            path.write_bytes(b"partial")
            raise TimeoutError("private-synthetic-token")
        self.download.side_effect = download
        with self.assertRaises(RemoteVerificationError) as caught:
            self.verifier.verify(self.expected)
        self.assertNotIn("private-synthetic-token", str(caught.exception))
        self.assertFalse(list(self.root.iterdir()))

    def test_interrupt_cleans_verification_workspace(self):
        def download(path):
            path.write_bytes(b"partial")
            raise KeyboardInterrupt()
        self.download.side_effect = download
        with self.assertRaises(KeyboardInterrupt):
            self.verifier.verify(self.expected)
        self.assertFalse(list(self.root.iterdir()))

    def test_pre_upload_capacity_is_read_only(self):
        with patch("exceltrust.connectors.remote_verification.shutil.disk_usage",
                   return_value=SimpleNamespace(free=len(CONTENT))):
            self.verifier.ensure_capacity(len(CONTENT))
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.order, [])

    def test_pre_upload_capacity_shortage(self):
        with patch("exceltrust.connectors.remote_verification.shutil.disk_usage",
                   return_value=SimpleNamespace(free=0)):
            with self.assertRaises(RemoteVerificationError):
                self.verifier.ensure_capacity(len(CONTENT))
        self.assert_no_remote_actions()

    def assert_no_remote_actions(self):
        self.assertEqual(self.order, [])

    def test_capacity_rechecked_before_readback(self):
        with patch("exceltrust.connectors.remote_verification.shutil.disk_usage",
                   return_value=SimpleNamespace(free=0)):
            with self.assertRaises(RemoteVerificationError):
                self.verifier.verify(self.expected)
        self.download.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_capacity_reserve(self):
        with patch("exceltrust.connectors.remote_verification.shutil.disk_usage",
                   return_value=SimpleNamespace(free=len(CONTENT) + 1)):
            with self.assertRaises(RemoteVerificationError):
                check_verification_capacity(
                    len(CONTENT), max_bytes=1024, reserve_bytes=2, temporary_root=self.root,
                )

    def test_capacity_error_redacted(self):
        with patch("exceltrust.connectors.remote_verification.shutil.disk_usage",
                   side_effect=OSError("private path")):
            with self.assertRaises(RemoteVerificationError) as caught:
                self.verifier.ensure_capacity(len(CONTENT))
        self.assertNotIn("private path", str(caught.exception))

    def test_private_workspace_mode(self):
        if os.name != "posix":
            self.skipTest("POSIX ownership and mode check")
        def download(path):
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            path.write_bytes(CONTENT)
        self.download.side_effect = download
        self.verifier.verify(self.expected)

    def test_workspace_mode_change_detected(self):
        if os.name != "posix":
            self.skipTest("POSIX ownership and mode check")
        def download(path):
            path.write_bytes(CONTENT)
            path.parent.chmod(0o755)
        self.download.side_effect = download
        with self.assertRaises(RemoteVerificationError):
            self.verifier.verify(self.expected)
        self.assertFalse(list(self.root.iterdir()))

    def test_cleanup_failure_does_not_return_receipt(self):
        class FailedCleanup(TemporaryDirectory):
            def __exit__(self, *args):
                super().__exit__(*args)
                raise PermissionError("private path")
        with patch("exceltrust.connectors.remote_verification.TemporaryDirectory", FailedCleanup):
            with self.assertRaises(RemoteVerificationError) as caught:
                self.verifier.verify(self.expected)
        self.assertNotIn("private path", str(caught.exception))

    def test_invalid_storage_policy(self):
        for size, reserve in ((0, 0), (True, 0), (10, -1), (10, True)):
            with self.subTest(size=size, reserve=reserve):
                with self.assertRaises(ValueError):
                    RemotePublicationVerifier(
                        read_item=self.read, download=self.download, verify_folder=self.verify_folder,
                        max_bytes=size, reserve_bytes=reserve,
                    )


if __name__ == "__main__":
    unittest.main()
