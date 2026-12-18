"""Remote folder creation tests: all Graph interactions are simulated."""

from __future__ import annotations

import copy
import unittest
from unittest.mock import MagicMock

from exceltrust.connectors.remote_folders import (
    RemoteFolderManager,
    plan_output_folder_name,
    validate_folder_name,
)
from exceltrust.exceptions import (
    ConnectorError,
    RemoteFolderCreationUncertainError,
    RemoteIdentityError,
)

DRIVE = "drive-A"
ANCHOR = "anchor"
SOURCE = "source"


def item(item_id, name, parent=ANCHOR, drive=DRIVE):
    return {
        "id": item_id, "name": name, "folder": {},
        "parentReference": {"id": parent, "driveId": drive},
    }


class FakeGraph:
    """Small in-memory model of Graph folder create and get operations."""

    def __init__(self):
        self.items = {ANCHOR: item(ANCHOR, "anchor", "drive-root")}
        self.posts = []
        self.reads = []
        self.next_id = 1
        self.post_transform = lambda value: value
        self.stored_transform = lambda value: value
        self.post_error = None
        self.after_create = lambda: None

    def get_json(self, endpoint):
        self.reads.append(endpoint)
        return copy.deepcopy(self.items[endpoint.rsplit("/", 1)[-1]])

    def request(self, method, endpoint, **kwargs):
        self.posts.append((method, endpoint, kwargs))
        if method != "POST":
            raise AssertionError("Unexpected mutation")
        parent = endpoint.split("/")[-2]
        name = kwargs["json"]["name"]
        folder_id = f"folder-{self.next_id}"
        self.next_id += 1
        response_item = item(folder_id, name, parent)
        self.items[folder_id] = self.stored_transform(copy.deepcopy(response_item))
        self.after_create()
        if self.post_error:
            raise self.post_error
        ctx = MagicMock()
        ctx.__enter__.return_value.json.return_value = self.post_transform(response_item)
        return ctx


class TestRemoteFolders(unittest.TestCase):
    def setUp(self):
        self.graph = FakeGraph()
        self.manager = RemoteFolderManager(self.graph, DRIVE, ANCHOR, DRIVE, SOURCE)

    def test_name_planning_is_unique_and_offline(self):
        a = plan_output_folder_name("RUN")
        b = plan_output_folder_name("RUN")
        self.assertRegex(a, r"^RUN_\d{8}_\d{6}_\d{6}_[0-9a-f]{8}$")
        self.assertNotEqual(a, b)
        self.assertFalse(self.graph.posts)

    def test_create_root(self):
        record = self.manager.create_root("run")
        method, endpoint, kwargs = self.graph.posts[0]
        self.assertEqual((method, endpoint), ("POST", "/drives/drive-A/items/anchor/children"))
        self.assertEqual(kwargs["expected_status"], (201,))
        self.assertEqual(kwargs["json"], {
            "name": "run", "folder": {}, "@microsoft.graph.conflictBehavior": "fail",
        })
        self.assertEqual(self.manager.verify(record.item_id), record)

    def test_subfolder_and_nested_ancestry(self):
        root = self.manager.create_root("run")
        child = self.manager.create_subfolder(root.item_id, "published")
        grandchild = self.manager.create_subfolder(child.item_id, "reports")
        self.graph.reads.clear()
        self.assertEqual(self.manager.require_destination(grandchild.item_id), grandchild)
        self.assertEqual([r.rsplit("/", 1)[-1] for r in self.graph.reads],
                         [grandchild.item_id, child.item_id, root.item_id, ANCHOR])

    def test_invalid_names(self):
        for name in ("", ".", "..", " a", "a ", "a.", "a/b", "a\\b", "a\x00b",
                     "a\x7fb", "CON", "NUL.txt", "_vti_test", ".lock", "~$a",
                     "forms", "a%b", "a#b", "a?b", "a" * 256, "😀" * 128):
            with self.subTest(name=name):
                with self.assertRaises(ConnectorError):
                    self.manager.create_root(name)
        self.assertEqual(self.graph.posts, [])
        self.assertFalse(self.manager.creation_uncertain)

    def test_valid_folder_names(self):
        for name in ("run", "Values only", "résultats", "2027_01"):
            self.assertEqual(validate_folder_name(name), name)

    def test_unknown_parent_rejected(self):
        with self.assertRaises(RemoteIdentityError):
            self.manager.create_subfolder("unowned", "published")
        self.assertFalse(self.graph.posts)

    def test_anchor_not_allowed_as_managed_parent(self):
        with self.assertRaises(RemoteIdentityError):
            self.manager.create_subfolder(ANCHOR, "published")
        self.assertFalse(self.graph.posts)

    def test_unregistered_upload_destination(self):
        with self.assertRaises(RemoteIdentityError):
            self.manager.require_destination("unknown")

    def test_duplicate_name_no_second_post(self):
        self.manager.create_root("run")
        with self.assertRaises(ConnectorError):
            self.manager.create_root("RUN")
        self.assertEqual(len(self.graph.posts), 1)

    def test_different_parents_allow_same_name(self):
        one = self.manager.create_root("run-a")
        two = self.manager.create_root("run-b")
        self.manager.create_subfolder(one.item_id, "published")
        self.manager.create_subfolder(two.item_id, "published")
        self.assertEqual(len(self.graph.posts), 4)

    def test_invalid_anchor(self):
        for mutation in (
            {"id": "other"},
            {"folder": None},
            {"remoteItem": {}},
            {"deleted": {}},
            {"file": {}},
            {"parentReference": {"driveId": "other"}},
        ):
            with self.subTest(mutation=mutation):
                self.graph.items[ANCHOR] = item(ANCHOR, "anchor", "drive-root") | mutation
                with self.assertRaises(RemoteIdentityError):
                    self.manager.create_root("run")
        self.assertFalse(self.graph.posts)

    def test_graph_drive_root_anchor(self):
        self.graph.items[ANCHOR] = {"id": ANCHOR, "folder": {}, "root": {}}
        self.manager.create_root("run")

    def test_missing_anchor(self):
        del self.graph.items[ANCHOR]
        with self.assertRaises(RemoteIdentityError):
            self.manager.create_root("run")
        self.assertFalse(self.manager.creation_uncertain)

    def test_created_response_mismatches(self):
        for mutation in (
            {"id": SOURCE}, {"id": ANCHOR}, {"id": ".."}, {"id": ""},
            {"id": None}, {"id": "a/b"}, {"name": "renamed"},
            {"folder": None}, {"remoteItem": {}}, {"file": {}}, {"deleted": {}},
            {"parentReference": {"id": "wrong", "driveId": DRIVE}},
            {"parentReference": {"id": ANCHOR, "driveId": "wrong"}},
            {"root": {}},
        ):
            with self.subTest(mutation=mutation):
                self.setUp()
                self.graph.post_transform = lambda value: value | mutation
                with self.assertRaises(RemoteFolderCreationUncertainError):
                    self.manager.create_root("run")
                self.assertTrue(self.manager.creation_uncertain)
                with self.assertRaises(RemoteIdentityError):
                    self.manager.verify("folder-1")

    def test_missing_creation_parent_allowed_with_authoritative_get(self):
        def omit_parent(value):
            value.pop("parentReference")
            return value
        self.graph.post_transform = omit_parent
        self.assertEqual(self.manager.create_root("run").parent_id, ANCHOR)

    def test_malformed_creation_json(self):
        self.graph.post_transform = lambda value: None
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.create_root("run")
        self.assertTrue(self.manager.creation_uncertain)

    def test_authoritative_get_mismatches(self):
        for mutation in (
            {"id": "wrong"}, {"name": "renamed"}, {"folder": None},
            {"remoteItem": {}}, {"file": {}}, {"deleted": {}},
            {"parentReference": None},
            {"parentReference": {"driveId": "wrong", "id": ANCHOR}},
            {"parentReference": {"driveId": DRIVE, "id": "wrong"}},
        ):
            with self.subTest(mutation=mutation):
                self.setUp()
                self.graph.stored_transform = lambda value: value | mutation
                with self.assertRaises(RemoteFolderCreationUncertainError):
                    self.manager.create_root("run")
                self.assertTrue(self.manager.creation_uncertain)

    def test_created_item_missing(self):
        self.graph.after_create = lambda: self.graph.items.pop("folder-1")
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.create_root("run")

    def test_ambiguous_post_blocks_future_mutations(self):
        first = self.manager.create_root("first")
        self.graph.post_error = TimeoutError("sensitive response")
        with self.assertRaises(RemoteFolderCreationUncertainError) as captured:
            self.manager.create_root("second")
        self.assertNotIn("sensitive", str(captured.exception))
        self.assertTrue(self.manager.creation_uncertain)
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.create_root("third")
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.require_destination(first.item_id)
        self.assertEqual(len(self.graph.posts), 2)
        self.assertIn("folder-2", self.graph.items)
        self.assertEqual(self.manager.verify(first.item_id), first)

    def test_conflict_is_conservatively_uncertain(self):
        self.graph.post_error = ConnectorError("Microsoft Graph returned HTTP 409.")
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.create_root("run")
        self.assertEqual(len(self.graph.posts), 1)

    def test_interrupt_blocks_mutation(self):
        self.graph.post_error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.manager.create_root("run")
        self.assertTrue(self.manager.creation_uncertain)

    def test_renamed_ancestor_blocks_subfolder_and_publication(self):
        root = self.manager.create_root("run")
        child = self.manager.create_subfolder(root.item_id, "published")
        self.graph.items[root.item_id]["name"] = "moved"
        with self.assertRaises(RemoteIdentityError):
            self.manager.require_destination(child.item_id)
        with self.assertRaises(RemoteIdentityError):
            self.manager.create_subfolder(child.item_id, "nested")
        self.assertEqual(len(self.graph.posts), 2)

    def test_moved_folder_blocks_publication(self):
        folder = self.manager.create_root("run")
        self.graph.items[folder.item_id]["parentReference"]["id"] = "other"
        with self.assertRaises(RemoteIdentityError):
            self.manager.require_destination(folder.item_id)

    def test_reused_identity_rejected(self):
        first = self.manager.create_root("first")
        self.graph.post_transform = lambda value: value | {"id": first.item_id}
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.create_root("second")

    def test_new_session_does_not_adopt_previous_folders(self):
        first = self.manager.create_root("first")
        new = RemoteFolderManager(self.graph, DRIVE, ANCHOR, DRIVE, SOURCE)
        with self.assertRaises(RemoteIdentityError):
            new.require_destination(first.item_id)

    def test_anchor_changes_after_creation(self):
        self.graph.after_create = lambda: self.graph.items[ANCHOR].update({"remoteItem": {}})
        with self.assertRaises(RemoteFolderCreationUncertainError):
            self.manager.create_root("run")

    def test_invalid_configured_ids(self):
        for drive in ("", ".", "..", "a/b", "a%2fb", "a\nb"):
            with self.subTest(drive=drive):
                with self.assertRaises(ConnectorError):
                    RemoteFolderManager(self.graph, drive, ANCHOR, DRIVE, SOURCE)


if __name__ == "__main__":
    unittest.main()
