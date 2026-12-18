"""Integration at the shared Graph connector boundary, without live credentials."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from exceltrust.connectors.graph_drive import GraphDriveConnector
from exceltrust.exceptions import (
    ConnectorError,
    RemoteFolderCreationUncertainError,
    RemoteIdentityError,
    UploadError,
)


class TestConnector(GraphDriveConnector):
    __test__ = False

    def connect(self):
        self.output_drive_id = "drive"
        self.output_parent_id = "anchor"
        self._connected = True


def folder(item_id, name, parent_id):
    return {
        "id": item_id,
        "name": name,
        "folder": {},
        "parentReference": {"id": parent_id, "driveId": "drive"},
    }


class TestGraphFolderIntegration(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.items = {"anchor": folder("anchor", "anchor", "root")}
        self.client.get_json.side_effect = lambda endpoint: self.items[endpoint.rsplit("/", 1)[-1]]
        self.count = 0

        def post(method, endpoint, **kwargs):
            self.assertEqual(method, "POST")
            self.assertTrue(endpoint.endswith("/children"))
            name = kwargs["json"]["name"]
            parent = endpoint.split("/")[-2]
            self.count += 1
            folder_id = f"created-{self.count}"
            self.items[folder_id] = folder(folder_id, name, parent)
            response = MagicMock()
            response.__enter__.return_value.json.return_value = self.items[folder_id].copy()
            return response

        self.client.request.side_effect = post
        source = SimpleNamespace(drive_id="drive", folder_item_id="source")
        self.connector = TestConnector(
            source, SimpleNamespace(), self.client,
            SimpleNamespace(max_file_size_mb=10),
        )
        self.connector.connect()

    def test_public_methods_create_verified_hierarchy(self):
        root = self.connector.create_output_folder("RUN")
        child = self.connector.create_output_subfolder(root, "published")
        self.assertEqual(self.connector.verify_output_folder(child).parent_id, root)
        self.assertEqual(self.client.request.call_count, 2)

    def test_unknown_parent_cannot_create_subfolder(self):
        with self.assertRaises(RemoteIdentityError):
            self.connector.create_output_subfolder("unregistered", "published")
        self.client.request.assert_not_called()

    def test_moved_folder_refuses_upload_before_session_creation(self):
        root = self.connector.create_output_folder("RUN")
        self.items[root]["parentReference"]["id"] = "wrong-parent"
        self.client.request.reset_mock()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "output.xlsx"
            path.write_bytes(b"synthetic test bytes")
            with self.assertRaises(UploadError):
                self.connector.upload(path, root)
        self.client.request.assert_not_called()

    def test_uncertain_folder_creation_blocks_existing_destination_upload(self):
        root = self.connector.create_output_folder("RUN")
        self.client.request.side_effect = TimeoutError("mock failure")
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.connector.create_output_folder("OTHER")
        self.client.request.reset_mock()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "output.xlsx"
            path.write_bytes(b"synthetic test bytes")
            with self.assertRaises(RemoteFolderCreationUncertainError):
                self.connector.upload(path, root)
        self.client.request.assert_not_called()

    def test_close_invalidates_registry(self):
        root = self.connector.create_output_folder()
        self.connector.close()
        self.client.close.assert_called_once()
        with self.assertRaises(ConnectorError):
            self.connector.verify_output_folder(root)
        self.connector.connect()
        with self.assertRaises(RemoteIdentityError):
            self.connector.verify_output_folder(root)

    def test_changed_destination_binding_rejected(self):
        self.connector.create_output_folder()
        self.connector.output_parent_id = "different"
        with self.assertRaises(ConnectorError):
            self.connector.create_output_folder()
        self.assertEqual(self.client.request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
