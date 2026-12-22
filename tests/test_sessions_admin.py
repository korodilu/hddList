"""Teste pentru istoricul pe sesiuni, administrare discuri, backup si schema v3."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hddlist.models import DetectedDrive, ScannedNode
from hddlist.repository import SCHEMA_VERSION, SqliteDriveRepository
from hddlist.ticks import datetime_to_ticks


def make_drive(drive_id="volume:ABC123", letter="F:\\", **kw):
    values = dict(
        id=drive_id,
        drive_letter=letter,
        volume_label="SSHD 1TB",
        model="Innostor Ext. HDD USB Device",
        serial_number="0000020170808",
        file_system="NTFS",
        total_bytes=1_000_202_039_296,
        used_bytes=619_305_152_512,
        physical_id="disk:0000020170808",
    )
    values.update(kw)
    return DetectedDrive(**values)


def query(db_path, sql, params=()):
    import sqlite3

    connection = sqlite3.connect(db_path)
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


class SessionHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "hddlist.db")
        self.repo = SqliteDriveRepository(self.db_path)
        self.repo.initialize()
        self.t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def history_count(self, drive_id="volume:ABC123"):
        return query(
            self.db_path, "SELECT COUNT(*) FROM drive_history WHERE drive_id = ?", (drive_id,)
        )[0][0]

    def test_first_detection_creates_session(self):
        self.repo.save_detection(make_drive(), seen_at=self.t0)
        self.assertEqual(self.history_count(), 1)

    def test_redetection_within_gap_does_not_duplicate(self):
        self.repo.save_detection(make_drive(), seen_at=self.t0)
        # re-detectari repetate in acelasi interval (ex. evenimente USB, restart app)
        for minutes in (1, 5, 10, 29):
            self.repo.save_detection(
                make_drive(), seen_at=self.t0 + timedelta(minutes=minutes)
            )
        self.assertEqual(self.history_count(), 1, "o singura sesiune in intervalul de gap")

    def test_new_session_after_gap(self):
        self.repo.save_detection(make_drive(), seen_at=self.t0)
        self.repo.save_detection(make_drive(), seen_at=self.t0 + timedelta(minutes=31))
        self.assertEqual(self.history_count(), 2)

    def test_reconnect_creates_new_session_even_within_gap(self):
        self.repo.save_detection(make_drive(), seen_at=self.t0)
        # discul e scos: detectia curenta nu il mai include
        self.repo.mark_disconnected_except([])
        summary = self.repo.get_drives()[0]
        self.assertFalse(summary.connected)
        # reapare dupa 5 minute -> sesiune noua
        self.repo.save_detection(make_drive(), seen_at=self.t0 + timedelta(minutes=5))
        self.assertEqual(self.history_count(), 2)
        self.assertTrue(self.repo.get_drives()[0].connected)

    def test_mark_disconnected_except_keeps_detected(self):
        self.repo.save_detection(make_drive("volume:A", "F:\\"), seen_at=self.t0)
        self.repo.save_detection(make_drive("volume:B", "E:\\"), seen_at=self.t0)
        self.repo.mark_disconnected_except(["volume:A"])
        states = {s.id: s.connected for s in self.repo.get_drives()}
        self.assertTrue(states["volume:A"])
        self.assertFalse(states["volume:B"])

    def test_letter_change_creates_new_session(self):
        self.repo.save_detection(make_drive(letter="F:\\"), seen_at=self.t0)
        self.repo.save_detection(
            make_drive(letter="H:\\"), seen_at=self.t0 + timedelta(minutes=2)
        )
        self.assertEqual(self.history_count(), 2)


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "hddlist.db")
        self.repo = SqliteDriveRepository(self.db_path)
        self.repo.initialize()
        self.t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self, drive_id, letter, nodes, seen=None):
        self.repo.save_detection(
            make_drive(drive_id=drive_id, letter=letter), seen_at=seen or self.t0
        )
        session = self.repo.begin_structure_scan(drive_id)
        for node in nodes:
            session.add_node(node)
        session.complete(self.t0)
        session.close()

    def test_delete_drive_cascades(self):
        self._seed("volume:A", "F:\\", [
            ScannedNode(0, None, "F:\\", True, None),
            ScannedNode(1, 0, "fisier.txt", False, 10),
        ])
        self.repo.delete_drive("volume:A")
        self.assertEqual(self.repo.get_drives(), [])
        self.assertEqual(query(self.db_path, "SELECT COUNT(*) FROM drive_history")[0][0], 0)
        self.assertEqual(query(self.db_path, "SELECT COUNT(*) FROM file_nodes")[0][0], 0)

    def test_merge_history_moves_entries_and_removes_source(self):
        self._seed("volume:OLD", "G:\\", [ScannedNode(0, None, "G:\\", True, None)],
                   seen=self.t0 - timedelta(days=100))
        self._seed("volume:NEW", "F:\\", [ScannedNode(0, None, "F:\\", True, None)],
                   seen=self.t0)
        moved = self.repo.merge_history("volume:OLD", "volume:NEW")
        self.assertEqual(moved, 1)
        ids = [s.id for s in self.repo.get_drives()]
        self.assertEqual(ids, ["volume:NEW"])
        history = self.repo.get_history("volume:NEW")
        self.assertEqual(len(history), 2)  # cea veche + cea noua
        newest_first = history[0]
        self.assertEqual(newest_first.seen_at, self.t0)
        # first_seen preia cel mai vechi moment
        summary = self.repo.get_drives()[0]
        self.assertEqual(summary.first_seen, self.t0 - timedelta(days=100))

    def test_merge_history_rejects_same_id(self):
        with self.assertRaises(ValueError):
            self.repo.merge_history("volume:A", "volume:A")

    def test_count_and_pagination(self):
        nodes = [ScannedNode(0, None, "F:\\", True, None)]
        for index in range(1, 11):
            nodes.append(ScannedNode(index, 0, f"fisier{index}.txt", False, index))
        self._seed("volume:A", "F:\\", nodes)
        self.assertEqual(self.repo.count_nodes("fisier"), 10)
        page1 = self.repo.search_nodes("fisier", limit=4, offset=0)
        page2 = self.repo.search_nodes("fisier", limit=4, offset=4)
        page3 = self.repo.search_nodes("fisier", limit=4, offset=8)
        self.assertEqual((len(page1), len(page2), len(page3)), (4, 4, 2))
        names = [hit.name for hit in page1 + page2 + page3]
        self.assertEqual(len(set(names)), 10, "fara suprapuneri intre pagini")

    def test_search_uses_current_letter(self):
        self._seed("volume:A", "F:\\", [
            ScannedNode(0, None, "F:\\", True, None),
            ScannedNode(1, 0, "Docs", True, None),
            ScannedNode(2, 1, "raport.pdf", False, 5),
        ])
        # discul primeste alta litera intre timp (in DB)
        import sqlite3

        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                "UPDATE drives SET drive_letter = 'K:\\\\' WHERE id = 'volume:A'"
            )
            connection.commit()
        finally:
            connection.close()
        hits = self.repo.search_nodes("raport")
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].path.startswith("K:\\"), hits[0].path)

    def test_physical_id_backfilled_on_migration(self):
        # simuleaza o baza v2 fara physical_id
        self.repo.save_detection(make_drive(), seen_at=self.t0)
        import sqlite3

        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute("ALTER TABLE drives DROP COLUMN physical_id")
            connection.execute("ALTER TABLE drives DROP COLUMN connected")
            connection.execute("PRAGMA user_version=2")
            connection.commit()
        finally:
            connection.close()
        repo2 = SqliteDriveRepository(self.db_path)
        repo2.initialize()
        summary = repo2.get_drives()[0]
        self.assertEqual(summary.physical_id, "disk:0000020170808")
        self.assertEqual(query(self.db_path, "PRAGMA user_version")[0][0], SCHEMA_VERSION)


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "hddlist.db")
        self.repo = SqliteDriveRepository(self.db_path)
        self.repo.initialize()
        self.repo.save_detection(make_drive(), seen_at=datetime(2026, 1, 1, tzinfo=timezone.utc))

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_and_list_backups(self):
        path = self.repo.create_backup()
        self.assertTrue(os.path.exists(path))
        backups = self.repo.list_backups()
        self.assertIn(path, backups)

    def test_restore_backup(self):
        backup = self.repo.create_backup()
        # modificam baza: stergem discul
        self.repo.delete_drive("volume:ABC123")
        self.assertEqual(self.repo.get_drives(), [])
        # restauram
        self.repo.restore_backup(backup)
        self.assertEqual(len(self.repo.get_drives()), 1)
        # restaurarea a creat si un backup de siguranta al bazei modificate
        self.assertGreaterEqual(len(self.repo.list_backups()), 2)

    def test_restore_missing_backup_raises(self):
        with self.assertRaises(FileNotFoundError):
            self.repo.restore_backup(os.path.join(self.tmp.name, "inexistent.db"))


if __name__ == "__main__":
    unittest.main()
