"""Teste pentru meta utilizator (nume/note), migrare v2, căutare și duplicate."""

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from hddlist.models import DetectedDrive, ScannedNode
from hddlist.repository import SCHEMA_VERSION, SqliteDriveRepository


def make_drive(drive_id="volume:ABC123", letter="F:\\", label="SSHD 1TB", **kw):
    values = dict(
        id=drive_id,
        drive_letter=letter,
        volume_label=label,
        model="Innostor Ext. HDD USB Device",
        serial_number="0000020170808",
        file_system="NTFS",
        total_bytes=1_000_202_039_296,
        used_bytes=619_305_152_512,
    )
    values.update(kw)
    return DetectedDrive(**values)


def query(db_path, sql, params=()):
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


class MetaAndMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "hddlist.db")
        self.repository = SqliteDriveRepository(self.db_path)
        self.repository.initialize()

    def tearDown(self):
        self.tmp.cleanup()

    def test_schema_version_is_two(self):
        self.assertEqual(SCHEMA_VERSION, 2)
        version = query(self.db_path, "PRAGMA user_version")[0][0]
        self.assertEqual(version, 2)

    def test_update_drive_meta_persists(self):
        self.repository.save_detection(make_drive())
        self.repository.update_drive_meta(
            "volume:ABC123", "Backup facultate", "Disc cu proiectele din anii 1-4"
        )
        summary = self.repository.get_drives()[0]
        self.assertEqual(summary.custom_name, "Backup facultate")
        self.assertEqual(summary.notes, "Disc cu proiectele din anii 1-4")
        self.assertEqual(summary.display_name, "Backup facultate")

    def test_display_name_falls_back_to_volume_label(self):
        self.repository.save_detection(make_drive())
        summary = self.repository.get_drives()[0]
        self.assertEqual(summary.custom_name, "")
        self.assertEqual(summary.display_name, "SSHD 1TB")

    def test_detection_does_not_overwrite_meta(self):
        self.repository.save_detection(make_drive())
        self.repository.update_drive_meta("volume:ABC123", "Nume custom", "nota")
        # o nouă detectare (cu etichetă schimbată de WMI) nu șterge meta
        self.repository.save_detection(make_drive(label="ETICHETA_NOUA"))
        summary = self.repository.get_drives()[0]
        self.assertEqual(summary.custom_name, "Nume custom")
        self.assertEqual(summary.notes, "nota")
        self.assertEqual(summary.volume_label, "ETICHETA_NOUA")

    def test_migration_from_v1_creates_backup_and_adds_columns(self):
        # simulăm o bază v1 (fără coloanele noi), cu date
        self.repository.save_detection(make_drive())
        execute(self.db_path, "PRAGMA user_version=1")
        # eliminăm coloanele noi ca să simulăm schema veche
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute("ALTER TABLE drives DROP COLUMN custom_name")
            connection.execute("ALTER TABLE drives DROP COLUMN notes")
            connection.commit()
        finally:
            connection.close()

        repository2 = SqliteDriveRepository(self.db_path)
        repository2.initialize()

        backups = list(Path(self.tmp.name).glob("hddlist.backup-*.db"))
        self.assertEqual(len(backups), 1, "migrarea trebuie să creeze backup")
        columns = {row[1] for row in query(self.db_path, "PRAGMA table_info(drives)")}
        self.assertIn("custom_name", columns)
        self.assertIn("notes", columns)
        # datele vechi supraviețuiesc
        self.assertEqual(len(repository2.get_drives()), 1)
        self.assertEqual(query(self.db_path, "PRAGMA user_version")[0][0], 2)

    def test_migration_is_idempotent(self):
        self.repository.initialize()
        self.repository.initialize()  # a doua rulare nu trebuie să eșueze
        backups = list(Path(self.tmp.name).glob("hddlist.backup-*.db"))
        self.assertEqual(backups, [])  # niciun backup la versiune curentă


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "hddlist.db")
        self.repository = SqliteDriveRepository(self.db_path)
        self.repository.initialize()
        self._seed_two_drives()

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_drive(self, drive_id, letter, nodes):
        self.repository.save_detection(make_drive(drive_id=drive_id, letter=letter))
        session = self.repository.begin_structure_scan(drive_id)
        for node in nodes:
            session.add_node(node)
        session.complete(datetime(2026, 1, 1, tzinfo=timezone.utc))
        session.close()

    def _seed_two_drives(self):
        # Discul A: F:\Docs\raport.pdf, F:\Docs\sub\note.txt, F:\poza.jpg
        self._seed_drive("volume:AAA", "F:\\", [
            ScannedNode(0, None, "F:\\", True, None),
            ScannedNode(1, 0, "Docs", True, None),
            ScannedNode(2, 1, "raport.pdf", False, 1234),
            ScannedNode(3, 1, "sub", True, None),
            ScannedNode(4, 3, "note.txt", False, 55),
            ScannedNode(5, 0, "poza.jpg", False, 999),
        ])
        # Discul B: E:\Backup\raport.pdf (duplicat pe alt disc), E:\Backup\poza.jpg
        self._seed_drive("volume:BBB", "E:\\", [
            ScannedNode(0, None, "E:\\", True, None),
            ScannedNode(1, 0, "Backup", True, None),
            ScannedNode(2, 1, "raport.pdf", False, 1234),
            ScannedNode(3, 1, "poza.jpg", False, 888),
        ])

    def test_search_finds_file_across_drives(self):
        hits = self.repository.search_nodes("raport")
        self.assertEqual(len(hits), 2)
        drive_ids = {hit.drive_id for hit in hits}
        self.assertEqual(drive_ids, {"volume:AAA", "volume:BBB"})

    def test_search_builds_full_path(self):
        hits = self.repository.search_nodes("note.txt")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].path, "F:\\Docs\\sub\\note.txt")

    def test_search_root_path_no_double_backslash(self):
        hits = self.repository.search_nodes("poza.jpg")
        paths = {hit.path for hit in hits}
        self.assertIn("F:\\poza.jpg", paths)
        self.assertIn("E:\\Backup\\poza.jpg", paths)
        for path in paths:
            self.assertNotIn("\\\\", path.replace("F:\\", "").replace("E:\\", ""))

    def test_search_scoped_to_single_drive(self):
        hits = self.repository.search_nodes("raport", drive_id="volume:BBB")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].drive_id, "volume:BBB")

    def test_search_case_insensitive(self):
        hits = self.repository.search_nodes("RAPORT")
        self.assertEqual(len(hits), 2)

    def test_search_empty_term_returns_nothing(self):
        self.assertEqual(self.repository.search_nodes(""), [])
        self.assertEqual(self.repository.search_nodes("   "), [])

    def test_search_no_match(self):
        self.assertEqual(self.repository.search_nodes("inexistent"), [])

    def test_find_duplicates_groups_across_drives(self):
        hits = self.repository.find_duplicates()
        names = {hit.name for hit in hits}
        # raport.pdf e pe ambele discuri; note.txt doar pe unul -> exclus
        self.assertIn("raport.pdf", names)
        self.assertIn("poza.jpg", names)
        self.assertNotIn("note.txt", names)
        raport = [hit for hit in hits if hit.name == "raport.pdf"]
        self.assertEqual(len(raport), 2)
        self.assertEqual({hit.drive_id for hit in raport}, {"volume:AAA", "volume:BBB"})

    def test_find_duplicates_empty_when_no_cross_drive_matches(self):
        repository = SqliteDriveRepository(os.path.join(self.tmp.name, "solo.db"))
        repository.initialize()
        repository.save_detection(make_drive())
        session = repository.begin_structure_scan("volume:ABC123")
        session.add_node(ScannedNode(0, None, "F:\\", True, None))
        session.add_node(ScannedNode(1, 0, "unic.txt", False, 1))
        session.complete(datetime(2026, 1, 1, tzinfo=timezone.utc))
        session.close()
        self.assertEqual(repository.find_duplicates(), [])


if __name__ == "__main__":
    unittest.main()
