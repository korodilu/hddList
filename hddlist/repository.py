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
    SearchHit,
    StructurePage,
)
from .ticks import datetime_to_ticks, ticks_to_datetime, utcnow_ticks

SCHEMA_VERSION = 3
SESSION_GAP_TICKS = 30 * 60 * 10_000_000  # 30 minute, in tick-uri .NET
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
    last_scan_ticks INTEGER NULL,
    custom_name TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    connected INTEGER NOT NULL DEFAULT 0,
    physical_id TEXT NOT NULL DEFAULT ''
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
            if current_version < 2:
                self._migrate_to_v2(connection)
            if current_version < 3:
                self._migrate_to_v3(connection)
            connection.commit()  # migrarile pot deschide tranzactii (UPDATE backfill)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @staticmethod
    def _migrate_to_v2(connection: sqlite3.Connection) -> None:
        """v1 -> v2: coloane custom_name / notes pe drives (datele utilizatorului)."""
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(drives)").fetchall()
        }
        if "custom_name" not in columns:
            connection.execute(
                "ALTER TABLE drives ADD COLUMN custom_name TEXT NOT NULL DEFAULT ''"
            )
        if "notes" not in columns:
            connection.execute(
                "ALTER TABLE drives ADD COLUMN notes TEXT NOT NULL DEFAULT ''"
            )

    @staticmethod
    def _migrate_to_v3(connection: sqlite3.Connection) -> None:
        """v2 -> v3: connected (stare conexiune) + physical_id (disc fizic)."""
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(drives)").fetchall()
        }
        if "connected" not in columns:
            connection.execute(
                "ALTER TABLE drives ADD COLUMN connected INTEGER NOT NULL DEFAULT 0"
            )
        if "physical_id" not in columns:
            connection.execute(
                "ALTER TABLE drives ADD COLUMN physical_id TEXT NOT NULL DEFAULT ''"
            )
        # backfill: identitatea fizica din serialul de disc / model
        connection.execute(
            "UPDATE drives SET physical_id = "
            " CASE WHEN serial_number <> '' THEN 'disk:' || serial_number "
            "      WHEN model <> '' THEN 'model:' || model "
            "      ELSE 'letter:' || drive_letter END "
            " WHERE physical_id = ''"
        )

    def _backup_database(self) -> str:
        """Copie de siguranta consistenta (API SQLite, include datele din WAL).

        Intoarce calea backup-ului (sau "" daca nu exista DB).
        """
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = re.sub(r"\.db$", "", self._path) + f".backup-{stamp}.db"
        if os.path.exists(self._path):
            source = sqlite3.connect(self._path, timeout=10.0)
            try:
                destination = sqlite3.connect(backup_path)
                try:
                    source.backup(destination)
                finally:
                    destination.close()
            finally:
                source.close()
            return backup_path
        return ""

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
                "total_bytes, used_bytes, first_seen_ticks, last_seen_ticks, last_scan_ticks, "
                "custom_name, notes, physical_id, connected "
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
                custom_name=row[11] or "",
                notes=row[12] or "",
                physical_id=row[13] or "",
                connected=bool(row[14]),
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
        """Insereaza/actualizeaza discul; istoricul primeste o intrare doar
        la inceput de sesiune de conectare (vezi SESSION_GAP_TICKS)."""
        seen_ticks = datetime_to_ticks(seen_at or datetime.now(timezone.utc))
        with self._connect() as connection:
            connection.execute("BEGIN")
            try:
                row = connection.execute(
                    "SELECT connected FROM drives WHERE id = ?", (drive.id,)
                ).fetchone()
                was_connected = bool(row[0]) if row else False

                connection.execute(
                    "INSERT INTO drives ("
                    " id, model, serial_number, drive_letter, volume_label, file_system, "
                    " total_bytes, used_bytes, first_seen_ticks, last_seen_ticks, "
                    " physical_id, connected) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1) "
                    "ON CONFLICT(id) DO UPDATE SET "
                    " model = excluded.model,"
                    " serial_number = excluded.serial_number,"
                    " drive_letter = excluded.drive_letter,"
                    " volume_label = excluded.volume_label,"
                    " file_system = excluded.file_system,"
                    " total_bytes = excluded.total_bytes,"
                    " used_bytes = excluded.used_bytes,"
                    " last_seen_ticks = excluded.last_seen_ticks,"
                    " physical_id = excluded.physical_id,"
                    " connected = 1",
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
                        drive.physical_id,
                    ),
                )

                last = connection.execute(
                    "SELECT seen_at_ticks, drive_letter FROM drive_history "
                    "WHERE drive_id = ? ORDER BY seen_at_ticks DESC, id DESC LIMIT 1",
                    (drive.id,),
                ).fetchone()
                new_session = (
                    last is None
                    or not was_connected
                    or seen_ticks - last[0] > SESSION_GAP_TICKS
                    or last[1] != drive.drive_letter
                )
                if new_session:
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

    def mark_disconnected_except(self, detected_ids: list[str]) -> None:
        """Marcheaza ca deconectate toate discurile care nu sunt in detectia curenta.

        Se apeleaza INAINTE de save_detection, ca save_detection sa poata
        distinge o reconectare (sesiune noua) de o simpla re-detectare.
        """
        with self._connect() as connection:
            if detected_ids:
                placeholders = ",".join("?" for _ in detected_ids)
                connection.execute(
                    f"UPDATE drives SET connected = 0 WHERE id NOT IN ({placeholders})",
                    detected_ids,
                )
            else:
                connection.execute("UPDATE drives SET connected = 0")

    # -- meta utilizator (nume personalizat / note) -------------------------

    def update_drive_meta(self, drive_id: str, custom_name: str, notes: str) -> None:
        """Salvează numele personalizat și notele; detectarea WMI nu le atinge."""
        with self._connect() as connection:
            connection.execute(
                "UPDATE drives SET custom_name = ?, notes = ? WHERE id = ?",
                (custom_name.strip(), notes, drive_id),
            )

    # -- căutare în structurile salvate --------------------------------------

    def search_nodes(
        self,
        term: str,
        drive_id: Optional[str] = None,
        limit: int = 300,
        offset: int = 0,
        is_directory: Optional[bool] = None,
    ) -> list[SearchHit]:
        """Caută după nume (LIKE, case-insensitive ASCII) în toate structurile.

        Calea completă e reconstruită urcând lanțul parent_key (cu cache pe disc).
        `is_directory` filtrează pe tip: True = doar foldere, False = doar fișiere.
        """
        term = term.strip()
        if not term:
            return []
        pattern = f"%{term}%"
        sql = (
            "SELECT drive_id, node_key, parent_key, name, is_directory, size_bytes "
            "FROM file_nodes WHERE name LIKE ? "
        )
        params: list = [pattern]
        if drive_id:
            sql += "AND drive_id = ? "
            params.append(drive_id)
        if is_directory is not None:
            sql += "AND is_directory = ? "
            params.append(1 if is_directory else 0)
        sql += "ORDER BY drive_id, name LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._connect() as connection:
            rows = connection.execute(sql, params).fetchall()
        letters = self._current_letters()
        return [
            SearchHit(
                drive_id=row[0],
                node_key=row[1],
                parent_key=row[2],
                name=row[3],
                is_directory=bool(row[4]),
                size_bytes=row[5],
                path=self._with_current_letter(
                    letters, row[0], self.build_path(row[0], row[1], row[2], row[3])
                ),
            )
            for row in rows
        ]

    def count_nodes(
        self,
        term: str,
        drive_id: Optional[str] = None,
        is_directory: Optional[bool] = None,
    ) -> int:
        """Numarul total de potriviri (pentru incarca mai multe)."""
        term = term.strip()
        if not term:
            return 0
        sql = "SELECT COUNT(*) FROM file_nodes WHERE name LIKE ? "
        params: list = [f"%{term}%"]
        if drive_id:
            sql += "AND drive_id = ? "
            params.append(drive_id)
        if is_directory is not None:
            sql += "AND is_directory = ? "
            params.append(1 if is_directory else 0)
        with self._connect() as connection:
            return connection.execute(sql, params).fetchone()[0]

    def _current_letters(self) -> dict[str, str]:
        with self._connect() as connection:
            rows = connection.execute("SELECT id, drive_letter FROM drives").fetchall()
        return {row[0]: row[1].rstrip(chr(92)) for row in rows}

    @staticmethod
    def _with_current_letter(letters: dict[str, str], drive_id: str, path: str) -> str:
        """Inlocuieste litera radacinii din cale cu litera curenta a discului."""
        letter = letters.get(drive_id)
        sep = chr(92)
        if not letter or not path:
            return path
        root_end = path.find(sep)
        if root_end <= 0:
            return path
        return letter + path[root_end:]

    def build_path(
        self,
        drive_id: str,
        node_key: int,
        parent_key: Optional[int],
        name: str,
    ) -> str:
        """Reconstruiește calea completă urcând prin parent_key (cu cache)."""
        cache: dict[int, tuple[Optional[int], str]] = {}
        parts = [name]
        current_parent = parent_key
        with self._connect() as connection:
            while current_parent is not None:
                if current_parent not in cache:
                    row = connection.execute(
                        "SELECT parent_key, name FROM file_nodes "
                        "WHERE drive_id = ? AND node_key = ?",
                        (drive_id, current_parent),
                    ).fetchone()
                    cache[current_parent] = (row[0], row[1]) if row else (None, "")
                parent, parent_name = cache[current_parent]
                if parent_name:
                    parts.append(parent_name)
                current_parent = parent
        parts.reverse()
        # radaina e de forma "F:\" — nu dublăm separatorul
        path = parts[0]
        for part in parts[1:]:
            path = path.rstrip("\\") + "\\" + part
        return path

    def find_duplicates(self, limit_groups: int = 100, limit_rows: int = 3000) -> list[SearchHit]:
        """Fișiere cu același nume ȘI dimensiune pe cel puțin 2 discuri.

        Întoarce ocurrențele grupate în Python după nume normalizat.
        """
        sql = (
            "SELECT drive_id, node_key, parent_key, name, is_directory, size_bytes "
            "FROM file_nodes WHERE is_directory = 0 AND "
            " (LOWER(name), COALESCE(size_bytes, -1)) IN ("
            "  SELECT LOWER(name), COALESCE(size_bytes, -1) FROM file_nodes "
            "  WHERE is_directory = 0 "
            "  GROUP BY LOWER(name), COALESCE(size_bytes, -1) "
            "  HAVING COUNT(DISTINCT drive_id) >= 2"
            ") ORDER BY LOWER(name), drive_id, name LIMIT ?"
        )
        with self._connect() as connection:
            rows = connection.execute(sql, (limit_rows,)).fetchall()
        letters = self._current_letters()
        hits = [
            SearchHit(
                drive_id=row[0],
                node_key=row[1],
                parent_key=row[2],
                name=row[3],
                is_directory=False,
                size_bytes=row[5],
                path=self._with_current_letter(
                    letters, row[0], self.build_path(row[0], row[1], row[2], row[3])
                ),
            )
            for row in rows
        ]
        # grupam dupa (nume, dimensiune); pastram primele `limit_groups` grupuri
        groups: dict[tuple[str, Optional[int]], list[SearchHit]] = {}
        for hit in hits:
            groups.setdefault((hit.name.casefold(), hit.size_bytes), []).append(hit)
        ordered = sorted(groups.values(), key=len, reverse=True)[:limit_groups]
        return [hit for group in ordered for hit in group]

    # -- administrare discuri -------------------------------------------------

    def delete_drive(self, drive_id: str) -> None:
        """Sterge discul din inventar; istoricul si nodurile se sterg in cascada."""
        with self._connect() as connection:
            connection.execute("DELETE FROM drives WHERE id = ?", (drive_id,))

    def merge_history(self, source_id: str, target_id: str) -> int:
        """Continua istoricul discului sursa pe discul tinta (ex. dupa reformatare).

        Muta intrarile de istoric, pastreaza cel mai vechi first_seen si sterge
        discul sursa (structura lui de fisiere nu se muta — discul a fost formatat).
        Intoarce numarul de intrari mutate.
        """
        if source_id == target_id:
            raise ValueError("Sursa si tinta trebuie sa fie discuri diferite.")
        with self._connect() as connection:
            connection.execute("BEGIN")
            try:
                moved = connection.execute(
                    "UPDATE drive_history SET drive_id = ? WHERE drive_id = ?",
                    (target_id, source_id),
                ).rowcount
                connection.execute(
                    "UPDATE drives SET first_seen_ticks = MIN(first_seen_ticks, "
                    " (SELECT COALESCE(MIN(first_seen_ticks), first_seen_ticks) "
                    "  FROM drives WHERE id = ?)) WHERE id = ?",
                    (source_id, target_id),
                )
                connection.execute("DELETE FROM drives WHERE id = ?", (source_id,))
                connection.commit()
                return moved
            except BaseException:
                connection.rollback()
                raise

    # -- backup / restaurare ---------------------------------------------------

    def create_backup(self) -> str:
        """Creeaza un backup timestamped si intoarce calea lui."""
        return self._backup_database()

    def list_backups(self) -> list[str]:
        """Lista backup-urilor existente, cele mai noi primele."""
        import glob

        pattern = re.sub(r"\.db$", "", self._path) + ".backup-*.db"
        return sorted(glob.glob(pattern), reverse=True)

    def restore_backup(self, backup_path: str) -> None:
        """Restaureaza un backup peste baza curenta (cu backup de siguranta).

        Apelantul trebuie sa se asigure ca nu ruleaza nicio scanare.
        """
        if not os.path.exists(backup_path):
            raise FileNotFoundError(backup_path)
        self._backup_database()  # siguranta: backup al bazei curente inainte
        # bazele WAL au fisiere sidecar: le neutralizam inainte de copiere
        connection = sqlite3.connect(self._path, timeout=10.0)
        try:
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        finally:
            connection.close()
        shutil.copy2(backup_path, self._path)
        for suffix in ("-wal", "-shm"):
            sidecar = self._path + suffix
            if os.path.exists(sidecar):
                os.remove(sidecar)

    def begin_structure_scan(self, drive_id: str) -> StructureScanSession:
        connection = sqlite3.connect(self._path, timeout=10.0)
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        return StructureScanSession(connection, drive_id)
