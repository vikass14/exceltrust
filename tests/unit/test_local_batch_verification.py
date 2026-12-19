"""Bounded pinned completion record reads, separate from workbook operations."""
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless

from exceltrust.exceptions import PipelineError, RetentionError
from exceltrust.orchestration.local_batch_verification import read_pinned_manifest


class TestPinnedManifest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "BatchManifest.json"

    def write(self, raw):
        self.path.write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_exact_pinned_bytes(self):
        digest = self.write(b'{"status":"complete"}')
        before = self.path.stat().st_mtime_ns
        value, signature = read_pinned_manifest(self.path, digest)
        self.assertEqual(value, {"status": "complete"})
        self.assertEqual(signature[4], self.path.stat().st_size)
        self.assertEqual(self.path.stat().st_mtime_ns, before)

    def test_invalid_pin(self):
        self.write(b'{}')
        for digest in (None, "", "0" * 64, "A"*64, "not-a-hash"):
            with self.subTest(digest=digest), self.assertRaises(PipelineError):
                read_pinned_manifest(self.path, digest)

    def test_duplicate_nonfinite_and_nonobject_refused(self):
        for raw in (b'{"x":1,"x":2}', b'{"x":NaN}', b'[]', b'{"x":Infinity}', b'\xff'):
            with self.subTest(raw=raw), self.assertRaises(PipelineError):
                read_pinned_manifest(self.path, self.write(raw))

    def test_file_size_and_name_constraints(self):
        digest = self.write(b'{"x":1}')
        with self.assertRaises(PipelineError):
            read_pinned_manifest(self.path, digest, max_bytes=4)
        other = self.root / "other.json"
        self.path.rename(other)
        with self.assertRaises(PipelineError):
            read_pinned_manifest(other, digest)

    @skipUnless(os.name == "posix", "POSIX symlink and hardlink support")
    def test_linked_manifest_refused(self):
        digest = self.write(b'{}')
        original = self.root / "original.json"
        self.path.rename(original)
        self.path.symlink_to(original)
        with self.assertRaises((PipelineError, RetentionError)):
            read_pinned_manifest(self.path, digest)
        self.path.unlink()
        os.link(original, self.path)
        with self.assertRaises(PipelineError):
            read_pinned_manifest(self.path, digest)
