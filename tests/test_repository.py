"""Teste pentru repository-ul SQLite (schema, istoric, paginare, staging)."""

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hddlist.models import DetectedDrive, ScannedNode
from hddlist.repository import SCHEMA_VERSION, SqliteDriveRepository
from hddlist.ticks import datetime_to_ticks


def make_drive(**overrides):
    values = dict(
        id="volume:ABC123",
        drive_letter="F:\\",
        volume_label="SSHD 1TB",
        model="Innostor Ext. HDD USB Device",
        serial_number="0000020170808",
        file_system="NTFS",
        total_bytes=1_000_202_039_296,
        used_bytes=619_305_152_512,
    )
    values.update(overrides)
    return DetectedDrive(**values)



def query(db_path, sql, params=()):
    """Interogare scurta cu inchidere determinista a conexiunii."""
    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def execute(db_path, sql, params=()):
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(sql, params)
        connection.commit()
    finally:
        connection.close()


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "hddlist.db")
        self.repository = SqliteDriveRepository(self.db_path)
        self.repository.initialize()

    def tearDown(self):
        self.tmp.cleanup()

    # -- detecție / istoric ------------------------------------------------

    def test_initialize_creates_schema(self):
        rows = query(self.db_path, "SELECT name FROM sqlite_master WHERE type='table'")
        tables = {row[0] for row in rows}
        self.assertIn("drives", tables)
        self.assertIn("drive_history", tables)
        self.assertIn("file_nodes", tables)
        self.assertIn("file_nodes_staging", tables)

    def test_save_and_read_drive(self):
        seen = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
        self.repository.save_detection(make_drive(), seen_at=seen)
        drives = self.repository.get_drives()
        self.assertEqual(len(drives), 1)
        summary = drives[0]
        self.assertEqual(summary.id, "volume:ABC123")
        self.assertEqual(summary.volume_label, "SSHD 1TB")
        self.assertEqual(summary.drive_letter, "F:\\")
        self.assertEqual(summary.total_bytes, 1_000_202_039_296)
        self.assertEqual(summary.used_bytes, 619_305_152_512)
        self.assertEqual(summary.first_seen, seen)
        self.assertEqual(summary.last_seen, seen)
        self.assertIsNone(summary.last_scan)

    def test_upsert_keeps_identity_and_appends_history(self):
        first = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
        second = first + timedelta(days=3)
        self.repository.save_detection(make_drive(), seen_at=first)
        # aceeași unitate, literă schimbată
        self.repository.save_detection(
            make_drive(drive_letter="H:\\", volume_label="SSHD 1TB"),
            seen_at=second,
        )
        drives = self.repository.get_drives()
        self.assertEqual(len(drives), 1)
        self.assertEqual(drives[0].drive_letter, "H:\\")
        self.assertEqual(drives[0].first_seen, first)  # identitate păstrată
        self.assertEqual(drives[0].last_seen, second)
        history = self.repository.get_history("volume:ABC123")
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0].seen_at, second)  # cel mai recent primul
        self.assertEqual(history[0].drive_letter, "H:\\")

    def test_history_respects_limit(self):
        base = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
        for index in range(5):
            self.repository.save_detection(
                make_drive(), seen_at=base + timedelta(hours=index)
            )
        self.assertEqual(len(self.repository.get_history("volume:ABC123", limit=3)), 3)

    # -- structură ---------------------------------------------------------

    def _complete_scan(self, nodes, scanned_at=None):
        session = self.repository.begin_structure_scan("volume:ABC123")
        for node in nodes:
            session.add_node(node)
        session.complete(scanned_at)
        session.close()

    def test_structure_scan_complete_replaces_tree(self):
        self.repository.save_detection(make_drive())
        self._complete_scan(
            [
                ScannedNode(0, None, "F:\\", True, None),
                ScannedNode(1, 0, "Docs", True, None),
                ScannedNode(2, 1, "raport.pdf", False, 1234),
            ]
        )
        summary = self.repository.get_drives()[0]
        self.assertIsNotNone(summary.last_scan)

        root_page = self.repository.get_structure_page("volume:ABC123", 0)
        self.assertEqual([node.name for node in root_page.nodes], ["Docs"])
        self.assertTrue(root_page.nodes[0].has_children)
        self.assertFalse(root_page.has_more)

        docs_page = self.repository.get_structure_page("volume:ABC123", 1)
        self.assertEqual(len(docs_page.nodes), 1)
        self.assertEqual(docs_page.nodes[0].size_bytes, 1234)
        self.assertFalse(docs_page.nodes[0].is_directory)

        directories, files = self.repository.get_structure_summary("volume:ABC123")
        self.assertEqual((directories, files), (2, 1))

    def test_aborted_scan_preserves_previous_tree(self):
        self.repository.save_detection(make_drive())
        self._complete_scan([ScannedNode(0, None, "F:\\", True, None)])

        session = self.repository.begin_structure_scan("volume:ABC123")
        session.add_node(ScannedNode(0, None, "F:\\", True, None))
        session.add_node(ScannedNode(1, 0, "nou", True, None))
        session.close()  # abandon, fără complete()

        # Arborele vechi rămâne, staging-ul este gol.
        page = self.repository.get_structure_page("volume:ABC123", 0)
        self.assertEqual([node.name for node in page.nodes], [])
        staging = query(
            self.db_path, "SELECT COUNT(*) FROM file_nodes_staging"
        )[0][0]
        self.assertEqual(staging, 0)
        # last_scan nu a fost modificat
        self.assertIsNotNone(self.repository.get_drives()[0].last_scan)

    def test_paging_reports_has_more(self):
        self.repository.save_detection(make_drive())
        nodes = [ScannedNode(0, None, "F:\\", True, None)]
        for index in range(1, 8):
            nodes.append(ScannedNode(index, 0, f"fisier{index}", False, index))
        self._complete_scan(nodes)

        page = self.repository.get_structure_page("volume:ABC123", 0, limit=5)
        self.assertEqual(len(page.nodes), 5)
        self.assertTrue(page.has_more)

        next_page = self.repository.get_structure_page(
            "volume:ABC123", 0, limit=5, offset=5
        )
        self.assertEqual(len(next_page.nodes), 2)
        self.assertFalse(next_page.has_more)

    # -- migrare / backup ---------------------------------------------------

    def test_backup_created_when_migrating_old_database(self):
        # Simulăm o bază C# existentă: schema prezentă, user_version=0, cu date.
        self.repository.save_detection(make_drive())
        execute(self.db_path, "PRAGMA user_version=0")
        old_drive_row = query(
            self.db_path,
            "SELECT total_bytes FROM drives WHERE id='volume:ABC123'",
        )
        self.assertIsNotNone(old_drive_row)

        repository2 = SqliteDriveRepository(self.db_path)
        repository2.initialize()

        backups = list(Path(self.tmp.name).glob("hddlist.backup-*.db"))
        self.assertEqual(len(backups), 1, "trebuie creat exact un backup")
        version = query(self.db_path, "PRAGMA user_version")[0][0]
        total = query(
            self.db_path,
            "SELECT total_bytes FROM drives WHERE id='volume:ABC123'",
        )[0][0]
        self.assertEqual(version, SCHEMA_VERSION)
        self.assertEqual(total, 1_000_202_039_296)
        # backup-ul conține datele vechi
        backup_total = query(
            str(backups[0]),
            "SELECT total_bytes FROM drives WHERE id='volume:ABC123'",
        )[0][0]
        self.assertEqual(backup_total, 1_000_202_039_296)

    def test_no_backup_on_fresh_database(self):
        repository2 = SqliteDriveRepository(
            os.path.join(self.tmp.name, "nou.db")
        )
        repository2.initialize()
        backups = list(Path(self.tmp.name).glob("nou.backup-*.db"))
        self.assertEqual(backups, [])

    def test_ticks_stored_in_net_format(self):
        seen = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
        self.repository.save_detection(make_drive(), seen_at=seen)
        stored = query(self.db_path, "SELECT first_seen_ticks FROM drives")[0][0]
        self.assertEqual(stored, datetime_to_ticks(seen))


if __name__ == "__main__":
    unittest.main()
