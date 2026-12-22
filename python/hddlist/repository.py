"""Repository SQLite — schema identica cu versiunea C# (HddList.Core).

Baza de date este aceeasi ca la versiunea C#: %LOCALAPPDATA%\\HddList\\hddlist.db,
astfel istoricul si structurile scanate anterior sunt pastrate. Toate datele
temporale sunt stocate ca tick-uri .NET, ca in versiunea C#.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Optional

from .models import (
    DetectedDrive,
    DriveHistoryEntry,
    DriveSummary,
    FileNode,
    ScannedNode,
    StructurePage,
)
from .ticks import datetime_to_ticks, ticks_to_datetime, utcnow_ticks

SCHEMA_VERSION = 1
SCAN_BATCH_SIZE = 500

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS drives (
    id TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    serial_number TEXT NOT NULL,
    drive_letter TEXT NOT NULL,
    volume_label TEXT NOT NULL,
    file_system TEXT NOT NULL,
    total_bytes INTEGER NOT NULL,
    used_bytes INTEGER NOT NULL,
    first_seen_ticks INTEGER NOT NULL,
    last_seen_ticks INTEGER NOT NULL,
    last_scan_ticks INTEGER NULL
);

CREATE TABLE IF NOT EXISTS drive_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    seen_at_ticks INTEGER NOT NULL,
    drive_letter TEXT NOT NULL,
    volume_label TEXT NOT NULL,
    total_bytes INTEGER NOT NULL,
    used_bytes INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_drive_history_drive
    ON drive_history(drive_id, seen_at_ticks DESC);

CREATE TABLE IF NOT EXISTS file_nodes (
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    node_key INTEGER NOT NULL,
    parent_key INTEGER NULL,
    name TEXT NOT NULL,
    is_directory INTEGER NOT NULL,
    size_bytes INTEGER NULL,
    PRIMARY KEY (drive_id, node_key)
);

CREATE INDEX IF NOT EXISTS ix_file_nodes_parent
    ON file_nodes(drive_id, parent_key);

CREATE TABLE IF NOT EXISTS file_nodes_staging (
    drive_id TEXT NOT NULL REFERENCES drives(id) ON DELETE CASCADE,
    node_key INTEGER NOT NULL,
    parent_key INTEGER NULL,
    name TEXT NOT NULL,
    is_directory INTEGER NOT NULL,
    size_bytes INTEGER NULL,
    PRIMARY KEY (drive_id, node_key)
);
"""


def default_database_path() -> str:
    local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app_data, "HddList", "hddlist.db")


class StructureScanSession:
    """Sesiune de scanare: scrie intr-o zona temporara (staging).

    Arborele anterior este inlocuit doar la complete(). O sesiune abandonata
    (close() fara complete) pastreaza structura veche neschimbata.
    """

    def __init__(self, connection: sqlite3.Connection, drive_id: str):
        self._connection = connection
        self._drive_id = drive_id
        self._pending = 0
        self._completed = False
        self._closed = False
        connection.execute(
            "DELETE FROM file_nodes_staging WHERE drive_id = ?", (drive_id,)
        )
        connection.commit()

    def add_node(self, node: ScannedNode) -> None:
        if self._closed or self._completed:
            raise RuntimeError("Sesiunea de scanare este inchisa.")
        self._connection.execute(
            "INSERT INTO file_nodes_staging "
            "(drive_id, node_key, parent_key, name, is_directory, size_bytes) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                self._drive_id,
                node.key,
                node.parent_key,
                node.name,
                1 if node.is_directory else 0,
                node.size_bytes,
            ),
        )
        self._pending += 1
        if self._pending >= SCAN_BATCH_SIZE:
            self._connection.commit()
            self._pending = 0

    def complete(self, scanned_at: Optional[datetime] = None) -> None:
        """Commit atomic: inlocuieste arborele vechi cu cel nou, actualizeaza last_scan."""
        if self._closed or self._completed:
            raise RuntimeError("Sesiunea de scanare este inchisa.")
        scanned_ticks = datetime_to_ticks(scanned_at or datetime.now(timezone.utc))
        self._connection.commit()
        self._connection.execute("BEGIN")
        try:
            self._connection.execute(
                "DELETE FROM file_nodes WHERE drive_id = ?", (self._drive_id,)
            )
            self._connection.execute(
                "INSERT INTO file_nodes "
                "(drive_id, node_key, parent_key, name, is_directory, size_bytes) "
                "SELECT drive_id, node_key, parent_key, name, is_directory, size_bytes "
                "FROM file_nodes_staging WHERE drive_id = ?",
                (self._drive_id,),
            )
            self._connection.execute(
                "DELETE FROM file_nodes_staging WHERE drive_id = ?", (self._drive_id,)
            )
            self._connection.execute(
                "UPDATE drives SET last_scan_ticks = ? WHERE id = ?",
                (scanned_ticks, self._drive_id),
            )
            self._connection.commit()
        except BaseException:
            self._connection.rollback()
            raise
        self._completed = True

    def close(self) -> None:
        """Inchide sesiunea. Daca nu s-a apelat complete(), arborele vechi ramane intact."""
        if self._closed:
            return
        try:
            if not self._completed:
                self._connection.rollback()
                self._connection.execute(
                    "DELETE FROM file_nodes_staging WHERE drive_id = ?", (self._drive_id,)
                )
                self._connection.commit()
        finally:
            self._connection.close()
            self._closed = True


class SqliteDriveRepository:
    """Repository cu aceeasi schema si aceleasi semantici ca implementarea C#."""

    def __init__(self, database_path: str):
        if not database_path or not database_path.strip():
            raise ValueError("Calea bazei de date este vida.")
        self._path = os.path.abspath(database_path)
        os.makedirs(os.path.dirname(self._path), exist_ok=True)

    @property
    def path(self) -> str:
        return self._path

    # -- initializare / migrare -------------------------------------------

    def initialize(self) -> None:
        """Creeaza schema. Face backup inainte de orice migrare de schema."""
        existing = os.path.exists(self._path) and os.path.getsize(self._path) > 0
        with self._connect() as connection:
            current_version = connection.execute("PRAGMA user_version").fetchone()[0]
            if existing and current_version < SCHEMA_VERSION:
                self._backup_database()
            connection.executescript(_SCHEMA_SQL)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _backup_database(self) -> None:
        """Copie de siguranta inainte de migrarea schemei."""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = re.sub(r"\.db$", "", self._path) + f".backup-{stamp}.db"
        if os.path.exists(self._path):
            shutil.copy2(self._path, backup_path)

    @contextmanager
    def _connect(self):
        """Conexiune care se commită la final și se închide deterministic."""
        connection = sqlite3.connect(self._path, timeout=10.0)
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    # -- citire ------------------------------------------------------------

    def get_drives(self) -> list[DriveSummary]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, model, serial_number, drive_letter, volume_label, file_system, "
                "total_bytes, used_bytes, first_seen_ticks, last_seen_ticks, last_scan_ticks "
                "FROM drives ORDER BY last_seen_ticks DESC, model, id"
            ).fetchall()
        return [
            DriveSummary(
                id=row[0],
                model=row[1],
                serial_number=row[2],
                drive_letter=row[3],
                volume_label=row[4],
                file_system=row[5],
                total_bytes=row[6],
                used_bytes=row[7],
                first_seen=ticks_to_datetime(row[8]),
                last_seen=ticks_to_datetime(row[9]),
                last_scan=ticks_to_datetime(row[10]) if row[10] is not None else None,
            )
            for row in rows
        ]

    def get_history(self, drive_id: str, limit: int = 50) -> list[DriveHistoryEntry]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT drive_id, seen_at_ticks, drive_letter, volume_label, "
                "total_bytes, used_bytes FROM drive_history "
                "WHERE drive_id = ? ORDER BY seen_at_ticks DESC, id DESC LIMIT ?",
                (drive_id, limit),
            ).fetchall()
        return [
            DriveHistoryEntry(
                drive_id=row[0],
                seen_at=ticks_to_datetime(row[1]),
                drive_letter=row[2],
                volume_label=row[3],
                total_bytes=row[4],
                used_bytes=row[5],
            )
            for row in rows
        ]

    def get_structure_page(
        self,
        drive_id: str,
        parent_key: Optional[int],
        limit: int = 500,
        offset: int = 0,
    ) -> StructurePage:
        """O pagina de maxim `limit` elemente, impreuna cu semnalul has_more."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT n.node_key, n.parent_key, n.name, n.is_directory, n.size_bytes, "
                "CASE WHEN EXISTS ("
                "    SELECT 1 FROM file_nodes child"
                "    WHERE child.drive_id = n.drive_id AND child.parent_key = n.node_key"
                ") THEN 1 ELSE 0 END "
                "FROM file_nodes n WHERE n.drive_id = ? AND n.parent_key IS ? "
                "ORDER BY n.is_directory DESC, n.name COLLATE NOCASE, n.node_key "
                "LIMIT ? OFFSET ?",
                (drive_id, parent_key, limit + 1, offset),
            ).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        return StructurePage(
            nodes=[
                FileNode(
                    node_key=row[0],
                    parent_key=row[1],
                    name=row[2],
                    is_directory=bool(row[3]),
                    size_bytes=row[4],
                    has_children=bool(row[5]),
                )
                for row in rows
            ],
            has_more=has_more,
        )

    def get_node(self, drive_id: str, node_key: int) -> Optional[FileNode]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT n.node_key, n.parent_key, n.name, n.is_directory, n.size_bytes, "
                "CASE WHEN EXISTS ("
                "    SELECT 1 FROM file_nodes child"
                "    WHERE child.drive_id = n.drive_id AND child.parent_key = n.node_key"
                ") THEN 1 ELSE 0 END "
                "FROM file_nodes n WHERE n.drive_id = ? AND n.node_key = ?",
                (drive_id, node_key),
            ).fetchone()
        if row is None:
            return None
        return FileNode(
            node_key=row[0],
            parent_key=row[1],
            name=row[2],
            is_directory=bool(row[3]),
            size_bytes=row[4],
            has_children=bool(row[5]),
        )

    def get_structure_summary(self, drive_id: str) -> tuple[int, int]:
        """(numar directoare, numar fisiere) pentru arborele salvat."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(is_directory), 0), COUNT(*) - COALESCE(SUM(is_directory), 0) "
                "FROM file_nodes WHERE drive_id = ?",
                (drive_id,),
            ).fetchone()
        return (row[0], row[1])

    # -- scriere -----------------------------------------------------------

    def save_detection(self, drive: DetectedDrive, seen_at: Optional[datetime] = None) -> None:
        """Insereaza/actualizeaza diskul si adauga o intrare in istoric."""
        seen_ticks = datetime_to_ticks(seen_at or datetime.now(timezone.utc))
        with self._connect() as connection:
            connection.execute("BEGIN")
            try:
                connection.execute(
                    "INSERT INTO drives ("
                    " id, model, serial_number, drive_letter, volume_label, file_system, "
                    " total_bytes, used_bytes, first_seen_ticks, last_seen_ticks) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    " model = excluded.model,"
                    " serial_number = excluded.serial_number,"
                    " drive_letter = excluded.drive_letter,"
                    " volume_label = excluded.volume_label,"
                    " file_system = excluded.file_system,"
                    " total_bytes = excluded.total_bytes,"
                    " used_bytes = excluded.used_bytes,"
                    " last_seen_ticks = excluded.last_seen_ticks",
                    (
                        drive.id,
                        drive.model,
                        drive.serial_number,
                        drive.drive_letter,
                        drive.volume_label,
                        drive.file_system,
                        drive.total_bytes,
                        drive.used_bytes,
                        seen_ticks,
                        seen_ticks,
                    ),
                )
                connection.execute(
                    "INSERT INTO drive_history ("
                    " drive_id, seen_at_ticks, drive_letter, volume_label, "
                    " total_bytes, used_bytes) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        drive.id,
                        seen_ticks,
                        drive.drive_letter,
                        drive.volume_label,
                        drive.total_bytes,
                        drive.used_bytes,
                    ),
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def begin_structure_scan(self, drive_id: str) -> StructureScanSession:
        connection = sqlite3.connect(self._path, timeout=10.0)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        return StructureScanSession(connection, drive_id)
