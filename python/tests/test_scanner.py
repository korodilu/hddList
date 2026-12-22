"""Teste pentru scannerul de structură — director real + fake-uri pentru reparse/erori."""

import os
import tempfile
import unittest
from unittest import mock

from hddlist import scanner as scanner_module
from hddlist.models import ScanCancelled, ScannedNode
from hddlist.scanner import scan

FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class FakeSession:
    """Session fake: colectează nodurile, fără SQLite."""

    def __init__(self):
        self.nodes = []
        self.completed = False
        self.closed = False

    def add_node(self, node):
        self.nodes.append(node)

    def complete(self, scanned_at=None):
        self.completed = True

    def close(self):
        self.closed = True


class FakeEntry:
    """Echivalent DirEntry, cu atribute controlabile."""

    def __init__(self, name, path, is_dir=False, size=0, reparse=False,
                 stat_error=None, is_dir_error=None):
        self.name = name
        self.path = path
        self._is_dir = is_dir
        self._size = size
        self._reparse = reparse
        self._stat_error = stat_error
        self._is_dir_error = is_dir_error

    def is_dir(self, follow_symlinks=False):
        if self._is_dir_error:
            raise OSError(self._is_dir_error)
        return self._is_dir

    def stat(self, follow_symlinks=False):
        if self._stat_error:
            raise OSError(self._stat_error)
        attributes = FILE_ATTRIBUTE_REPARSE_POINT if self._reparse else 0x80
        result = os.stat_result(
            (0, 0, 0, 0, 0, 0, self._size, 0, 0, 0),
            {"st_file_attributes": attributes},
        )
        return result


class FakeScandir:
    def __init__(self, mapping):
        self._mapping = mapping

    def __call__(self, path):
        self.last_path = path
        entries = self._mapping.get(path, [])
        return _FakeIterator(entries)


class _FakeIterator:
    def __init__(self, entries):
        self._entries = list(entries)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._entries)


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, relative, content=b"x"):
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def test_scans_real_tree(self):
        self._write("docs/raport.pdf", b"12345")
        self._write("docs/sub/note.txt")
        self._write("readme.md")

        session = FakeSession()
        result = scan(self.root, session)

        self.assertEqual(result.directory_count, 3)  # root + docs + sub
        self.assertEqual(result.file_count, 3)
        self.assertEqual(result.error_count, 0)
        self.assertEqual(session.nodes[0].key, 0)
        self.assertIsNone(session.nodes[0].parent_key)
        self.assertTrue(session.nodes[0].is_directory)
        names = {node.name for node in session.nodes}
        self.assertIn("raport.pdf", names)
        sizes = {node.name: node.size_bytes for node in session.nodes if not node.is_directory}
        self.assertEqual(sizes["raport.pdf"], 5)

    def test_missing_root_raises(self):
        with self.assertRaises(FileNotFoundError):
            scan(os.path.join(self.root, "inexistent"), FakeSession())

    def test_reparse_points_skipped(self):
        entries = {
            self.root: [
                FakeEntry("normal.txt", os.path.join(self.root, "normal.txt"), size=10),
                FakeEntry("junction", os.path.join(self.root, "junction"),
                          is_dir=True, reparse=True),
            ],
        }
        with mock.patch.object(scanner_module.os, "scandir", FakeScandir(entries)):
            session = FakeSession()
            result = scan(self.root, session)
        names = [node.name for node in session.nodes]
        self.assertIn("normal.txt", names)
        self.assertNotIn("junction", names)  # reparse point ocolit
        self.assertEqual(result.file_count, 1)
        self.assertEqual(result.directory_count, 1)

    def test_inaccessible_entries_counted_as_errors(self):
        entries = {
            self.root: [
                FakeEntry("ok.txt", os.path.join(self.root, "ok.txt"), size=1),
                FakeEntry("blocat.txt", os.path.join(self.root, "blocat.txt"),
                          stat_error="access denied"),
            ],
        }
        with mock.patch.object(scanner_module.os, "scandir", FakeScandir(entries)):
            session = FakeSession()
            result = scan(self.root, session)
        self.assertEqual(result.error_count, 1)
        self.assertEqual(len(result.errors), 1)
        self.assertIn("blocat.txt", result.errors[0])
        self.assertEqual(result.file_count, 1)

    def test_errors_capped_at_fifty(self):
        entries = {
            self.root: [
                FakeEntry(f"blocat{i}", os.path.join(self.root, f"blocat{i}"),
                          stat_error="access denied")
                for i in range(120)
            ],
        }
        with mock.patch.object(scanner_module.os, "scandir", FakeScandir(entries)):
            result = scan(self.root, FakeSession())
        self.assertEqual(result.error_count, 120)
        self.assertEqual(len(result.errors), 50)

    def test_cancellation_raises_and_session_not_completed(self):
        self._write("a.txt")

        calls = {"count": 0}

        def should_cancel():
            calls["count"] += 1
            return calls["count"] >= 3

        session = FakeSession()
        with self.assertRaises(ScanCancelled):
            scan(self.root, session, should_cancel=should_cancel)
        self.assertFalse(session.completed)

    def test_progress_reporting(self):
        self._write("a.txt")
        progress_events = []
        scan(self.root, FakeSession(), progress=progress_events.append)
        self.assertTrue(progress_events)
        last = progress_events[-1]
        self.assertEqual(last.file_count, 1)


if __name__ == "__main__":
    unittest.main()
