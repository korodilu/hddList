"""Dialoguri Qt: editare disc (nume/note/stergere/fuziune), cautare, backup."""

from __future__ import annotations

import csv
import os
import threading
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTableView,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .formatting import format_bytes, format_dt
from .models import DriveSummary, SearchHit
from .repository import SqliteDriveRepository

ACCENT = "#0F6CBD"
MUTED = "#616161"
FONT = "Segoe UI Variable"

DRIVE_ID_ROLE = int(Qt.UserRole) + 1
SORT_ROLE = int(Qt.UserRole) + 7
SEARCH_PAGE = 300


def _outline_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.PointingHandCursor)
    button.setStyleSheet(
        "QPushButton { background: white; color: #1B1B1B; border: 1px solid #D0D0D0; "
        "border-radius: 6px; padding: 6px 14px; font: 10pt 'Segoe UI Variable'; }"
        "QPushButton:hover { background: #F6F8FD; border-color: #0F6CBD; }"
        "QPushButton:disabled { color: #A2A9B3; background: #F1F2F4; }"
    )
    return button


def _primary_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.PointingHandCursor)
    button.setStyleSheet(
        f"QPushButton {{ background: {ACCENT}; color: white; border: none; "
        "border-radius: 6px; padding: 6px 18px; font: 10pt 'Segoe UI Variable'; }}"
        "QPushButton:hover { background: #115EA3; }"
        "QPushButton:disabled { background: #C3C9D4; }"
    )
    return button


def _danger_button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.PointingHandCursor)
    button.setStyleSheet(
        "QPushButton { background: white; color: #C42B1C; border: 1px solid #E3B4AF; "
        "border-radius: 6px; padding: 6px 14px; font: 10pt 'Segoe UI Variable'; }"
        "QPushButton:hover { background: #FDF3F2; border-color: #C42B1C; }"
    )
    return button


class DriveEditDialog(QDialog):
    """Editare nume/note + administrare: stergere din inventar, fuziune istoric.

    Dialogul primeste repository-ul si executa singur actiunile aprobate de
    utilizator; la inchidere `changed` indica daca lista trebuie reimprospatata.
    """

    def __init__(self, summary: DriveSummary, repository: SqliteDriveRepository,
                 parent=None):
        super().__init__(parent)
        self.summary = summary
        self.repository = repository
        self.changed = False
        self.action = ""
        self.merge_moved = 0

        self.setWindowTitle("Editează discul")
        self.setMinimumWidth(520)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        letter = summary.drive_letter.rstrip("\\")
        title = QLabel(f"{letter} — {summary.display_name or 'Fără etichetă'}")
        title.setStyleSheet(f"font: bold 12pt '{FONT}'; color: #1B1B1B;")
        layout.addWidget(title)
        subtitle = QLabel(
            f"{summary.model or '—'}  ·  Disc fizic: {summary.physical_label}"
        )
        subtitle.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        layout.addWidget(QLabel("Nume personalizat (afișat în aplicație):"))
        self.name_edit = QLineEdit(summary.custom_name)
        self.name_edit.setPlaceholderText(summary.volume_label or "ex. Backup facultate")
        layout.addWidget(self.name_edit)

        layout.addWidget(QLabel("Note:"))
        self.notes_edit = QPlainTextEdit(summary.notes)
        self.notes_edit.setPlaceholderText("ex. conține proiectele din anii 1-4, de verificat…")
        self.notes_edit.setMinimumHeight(110)
        layout.addWidget(self.notes_edit)

        hint = QLabel("Numele și notele sunt ale tale: detectarea Windows nu le suprascrie.")
        hint.setStyleSheet(f"color: {MUTED}; font: 8pt '{FONT}';")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        admin = QHBoxLayout()
        self.delete_button = _danger_button("Șterge discul…")
        self.delete_button.clicked.connect(self._on_delete)
        admin.addWidget(self.delete_button)
        self.merge_button = _outline_button("Continuă istoricul de pe alt disc…")
        self.merge_button.clicked.connect(self._on_merge)
        admin.addWidget(self.merge_button)
        admin.addStretch(1)
        layout.addLayout(admin)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = _outline_button("Anulează")
        cancel.clicked.connect(self.reject)
        save = _primary_button("Salvează")
        save.clicked.connect(self._on_save)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def values(self) -> tuple[str, str]:
        return self.name_edit.text(), self.notes_edit.toPlainText()

    def _on_save(self) -> None:
        custom_name, notes = self.values()
        self.repository.update_drive_meta(self.summary.id, custom_name, notes)
        self.changed = True
        self.action = "saved"
        self.accept()

    def _on_delete(self) -> None:
        name = self.summary.display_name or self.summary.drive_letter
        answer = QMessageBox.warning(
            self,
            "Șterge discul din inventar",
            f"Sigur ștergi „{name}” din inventar?\n\n"
            "Se șterg definitiv: discul, istoricul conectărilor și structura de "
            "fișiere salvată. Această acțiune nu poate fi anulată\n"
            "(un backup automat se creează totuși înainte, din Backup / Despre).",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.repository.create_backup()  # siguranta inainte de stergere
        self.repository.delete_drive(self.summary.id)
        self.changed = True
        self.action = "deleted"
        self.accept()

    def _on_merge(self) -> None:
        others = [
            drive for drive in self.repository.get_drives()
            if drive.id != self.summary.id
        ]
        if not others:
            QMessageBox.information(
                self,
                "Continuă istoricul",
                "Nu există alt disc în inventar de la care să muți istoricul.",
            )
            return
        labels = {
            f"{d.display_name} ({d.drive_letter.rstrip(chr(92))}) — {d.id}": d
            for d in others
        }
        choice, ok = QInputDialog.getItem(
            self,
            "Continuă istoricul",
            "Alege discul SURSĂ (cel vechi, de ex. dinainte de reformatare).\n"
            "Istoricul lui se mută pe discul curent, iar sursa se șterge\n"
            "din inventar (structura de fișiere a sursei NU se mută):",
            list(labels),
            0,
            False,
        )
        if not ok:
            return
        source: DriveSummary = labels[choice]
        answer = QMessageBox.warning(
            self,
            "Confirmă mutarea istoricului",
            f"Muți istoricul de pe „{source.display_name}” ({source.id})\n"
            f"pe „{self.summary.display_name}” ({self.summary.id})?\n\n"
            "Discul sursă va fi șters din inventar.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.repository.create_backup()
        self.merge_moved = self.repository.merge_history(source.id, self.summary.id)
        self.changed = True
        self.action = "merged"
        self.accept()


class SearchDialog(QDialog):
    """Căutare paginată în structurile salvate + duplicate între discuri."""

    results_ready = Signal(object)
    duplicates_ready = Signal(object)
    drive_activated = Signal(str)

    def __init__(self, repository: SqliteDriveRepository, parent=None):
        super().__init__(parent)
        self.repository = repository
        self.setWindowTitle("Căutare în istoricul salvat")
        self.resize(1060, 680)
        self._current_drive_id: Optional[str] = None
        self._drive_labels: dict[str, str] = {}
        self._drive_scans: dict[str, Optional[object]] = {}
        self._total = 0
        self._loaded = 0
        self._search_running = False

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        # bara de căutare
        bar = QHBoxLayout()
        self.term_edit = QLineEdit()
        self.term_edit.setPlaceholderText("nume fișier sau folder (ex. raport, poza.jpg)…")
        self.term_edit.returnPressed.connect(self.start_search)
        bar.addWidget(self.term_edit, stretch=1)
        self.search_button = _primary_button("Caută")
        self.search_button.clicked.connect(self.start_search)
        bar.addWidget(self.search_button)
        self.scope_check = QCheckBox("Doar discul selectat")
        bar.addWidget(self.scope_check)
        self.type_combo = QComboBox()
        self.type_combo.addItem("Toate", None)
        self.type_combo.addItem("Doar fișiere", False)
        self.type_combo.addItem("Doar foldere", True)
        self.type_combo.currentIndexChanged.connect(self._on_filter_changed)
        bar.addWidget(self.type_combo)
        layout.addLayout(bar)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, stretch=1)

        # tab rezultate
        self.results_model = QStandardItemModel()
        self.results_model.setHorizontalHeaderLabels(
            ["Nume", "Disc", "Cale completă", "Tip", "Dimensiune", "Ultima scanare"]
        )
        self.results_model.setSortRole(SORT_ROLE)
        self.results_view = QTableView()
        self.results_view.setModel(self.results_model)
        self.results_view.setEditTriggers(QTableView.NoEditTriggers)
        self.results_view.setSelectionBehavior(QTableView.SelectRows)
        self.results_view.setSortingEnabled(True)
        self.results_view.doubleClicked.connect(self._on_result_activated)
        self.results_view.verticalHeader().setVisible(False)
        header = self.results_view.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        header.setSectionResizeMode(4, QHeaderView.Fixed)
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        for column, width in ((1, 200), (3, 80), (4, 100), (5, 150)):
            self.results_view.setColumnWidth(column, width)
        self.tabs.addTab(self.results_view, "Rezultate")

        # tab duplicate
        self.duplicates_model = QStandardItemModel()
        self.duplicates_model.setHorizontalHeaderLabels(["Fișiere duplicate între discuri"])
        self.duplicates_view = QTreeView()
        self.duplicates_view.setModel(self.duplicates_model)
        self.duplicates_view.setEditTriggers(QTreeView.NoEditTriggers)
        self.duplicates_view.setHeaderHidden(True)
        self.duplicates_view.doubleClicked.connect(self._on_duplicate_activated)
        duplicates_bar = QHBoxLayout()
        duplicates_hint = QLabel(
            "Același nume de fișier ȘI aceeași dimensiune, pe cel puțin 2 discuri. "
            "Se caută în structurile salvate — discurile NU trebuie să fie conectate. "
            "Double-click pe o ocurrență pentru a deschide discul."
        )
        duplicates_hint.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        duplicates_hint.setWordWrap(True)
        self.duplicates_button = _outline_button("Detectează duplicate")
        self.duplicates_button.clicked.connect(self.start_duplicates)
        self.duplicates_progress = QProgressBar()
        self.duplicates_progress.setRange(0, 0)  # nedeterminat
        self.duplicates_progress.setFixedWidth(160)
        self.duplicates_progress.setVisible(False)
        duplicates_bar.addWidget(duplicates_hint, stretch=1)
        duplicates_bar.addWidget(self.duplicates_progress)
        duplicates_bar.addWidget(self.duplicates_button)
        duplicates_page = QWidget()
        duplicates_layout = QVBoxLayout(duplicates_page)
        duplicates_layout.setContentsMargins(0, 6, 0, 0)
        duplicates_layout.addLayout(duplicates_bar)
        duplicates_layout.addWidget(self.duplicates_view)
        self.tabs.addTab(duplicates_page, "Duplicate")

        # bara de jos: status + actiuni pe rezultate
        bottom = QHBoxLayout()
        self.status = QLabel("Introdu un termen și apasă Caută (sau Enter).")
        self.status.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        bottom.addWidget(self.status, stretch=1)
        self.more_button = _outline_button("Încarcă mai multe")
        self.more_button.clicked.connect(self.load_more)
        self.more_button.setEnabled(False)
        bottom.addWidget(self.more_button)
        self.export_button = _outline_button("Exportă CSV…")
        self.export_button.clicked.connect(self.export_csv)
        self.export_button.setEnabled(False)
        bottom.addWidget(self.export_button)
        layout.addLayout(bottom)

        self.results_ready.connect(self._fill_results)
        self.duplicates_ready.connect(self._fill_duplicates)
        self._refresh_drive_labels()

    # -- helpers ------------------------------------------------------------

    def _refresh_drive_labels(self) -> None:
        self._drive_labels = {}
        self._drive_scans = {}
        for summary in self.repository.get_drives():
            letter = summary.drive_letter.rstrip("\\")
            self._drive_labels[summary.id] = f"{summary.display_name} ({letter})"
            self._drive_scans[summary.id] = summary.last_scan

    def set_current_drive(self, drive_id: Optional[str]) -> None:
        self._current_drive_id = drive_id

    def _drive_label(self, drive_id: str) -> str:
        return self._drive_labels.get(drive_id, drive_id)

    def _type_filter(self) -> Optional[bool]:
        return self.type_combo.currentData()

    def _scope_drive(self) -> Optional[str]:
        return self._current_drive_id if self.scope_check.isChecked() else None

    def _on_filter_changed(self) -> None:
        if self.term_edit.text().strip() and self._loaded:
            self.start_search()

    # -- căutare paginată ----------------------------------------------------

    def start_search(self) -> None:
        term = self.term_edit.text().strip()
        if not term:
            self.status.setText("Introdu un termen de căutare.")
            return
        if self._search_running:
            return
        self._search_running = True
        self.search_button.setEnabled(False)
        self.more_button.setEnabled(False)
        self.status.setText(f"Se caută „{term}”…")
        self.tabs.setCurrentIndex(0)
        drive_id = self._scope_drive()
        type_filter = self._type_filter()
        self._refresh_drive_labels()

        def worker():
            try:
                total = self.repository.count_nodes(term, drive_id, type_filter)
                hits = self.repository.search_nodes(
                    term, drive_id=drive_id, limit=SEARCH_PAGE, offset=0,
                    is_directory=type_filter,
                )
                self.results_ready.emit(
                    {"hits": hits, "total": total, "append": False, "error": ""}
                )
            except Exception as error:  # noqa: BLE001
                self.results_ready.emit(
                    {"hits": [], "total": 0, "append": False, "error": str(error)}
                )

        threading.Thread(target=worker, daemon=True).start()

    def load_more(self) -> None:
        term = self.term_edit.text().strip()
        if not term or self._search_running or self._loaded >= self._total:
            return
        self._search_running = True
        self.more_button.setEnabled(False)
        self.status.setText("Se încarcă mai multe rezultate…")
        drive_id = self._scope_drive()
        type_filter = self._type_filter()
        offset = self._loaded

        def worker():
            try:
                hits = self.repository.search_nodes(
                    term, drive_id=drive_id, limit=SEARCH_PAGE, offset=offset,
                    is_directory=type_filter,
                )
                self.results_ready.emit(
                    {"hits": hits, "total": self._total, "append": True, "error": ""}
                )
            except Exception as error:  # noqa: BLE001
                self.results_ready.emit(
                    {"hits": [], "total": self._total, "append": True,
                     "error": str(error)}
                )

        threading.Thread(target=worker, daemon=True).start()

    def _fill_results(self, payload: dict) -> None:
        self._search_running = False
        self.search_button.setEnabled(True)
        if payload["error"]:
            self.status.setText(f"Eroare la căutare: {payload['error']}")
            return
        if not payload["append"]:
            self.results_model.removeRows(0, self.results_model.rowCount())
            self._total = payload["total"]
            self._loaded = 0
        for hit in payload["hits"]:  # type: SearchHit
            self.results_model.appendRow(self._make_hit_row(hit))
            self._loaded += 1
        self._update_search_status()

    def _make_hit_row(self, hit: SearchHit) -> list[QStandardItem]:
        last_scan = self._drive_scans.get(hit.drive_id)
        scan_text = format_dt(last_scan) if last_scan else "niciodată"
        scan_key = last_scan.timestamp() if last_scan else 0.0
        size_key = hit.size_bytes if hit.size_bytes is not None else -1

        name_item = QStandardItem(hit.name)
        name_item.setData(hit.drive_id, DRIVE_ID_ROLE)
        name_item.setData(hit.name.casefold(), SORT_ROLE)
        drive_item = QStandardItem(self._drive_label(hit.drive_id))
        drive_item.setData(drive_item.text().casefold(), SORT_ROLE)
        path_item = QStandardItem(hit.path)
        path_item.setToolTip(hit.path)
        path_item.setData(hit.path.casefold(), SORT_ROLE)
        type_text = "Folder" if hit.is_directory else "Fișier"
        type_item = QStandardItem(type_text)
        type_item.setData(type_text, SORT_ROLE)
        size_text = ("" if hit.is_directory or hit.size_bytes is None
                     else format_bytes(hit.size_bytes))
        size_item = QStandardItem(size_text)
        size_item.setData(size_key, SORT_ROLE)
        scan_item = QStandardItem(scan_text)
        scan_item.setData(scan_key, SORT_ROLE)
        return [name_item, drive_item, path_item, type_item, size_item, scan_item]

    def _update_search_status(self) -> None:
        term = self.term_edit.text().strip()
        self.status.setText(
            f"Se afișează {self._loaded} din {self._total} rezultate pentru „{term}”. "
            "Double-click pe un rând pentru a deschide discul. "
            "Sortarea se aplică rândurilor încărcate."
        )
        self.more_button.setEnabled(self._loaded < self._total)
        self.more_button.setText(
            f"Încarcă mai multe ({self._total - self._loaded} rămase)"
            if self._loaded < self._total
            else "Încarcă mai multe"
        )
        self.export_button.setEnabled(self._loaded > 0)

    def export_csv(self) -> None:
        if not self._loaded:
            return
        term = self.term_edit.text().strip() or "cautare"
        suggested = f"hddlist-cautare-{term}.csv"
        path, _ = QFileDialog.getSaveFileName(
            self, "Exportă rezultatele în CSV", suggested, "Fișiere CSV (*.csv)"
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(
                    ["Nume", "Disc", "Cale completă", "Tip", "Dimensiune (bytes)",
                     "Ultima scanare"]
                )
                for row in range(self.results_model.rowCount()):
                    writer.writerow([
                        self.results_model.item(row, 0).text(),
                        self.results_model.item(row, 1).text(),
                        self.results_model.item(row, 2).text(),
                        self.results_model.item(row, 3).text(),
                        self.results_model.item(row, 4).data(SORT_ROLE),
                        self.results_model.item(row, 5).text(),
                    ])
        except OSError as error:
            self.status.setText(f"Export eșuat: {error}")
            return
        self.status.setText(f"Exportate {self._loaded} rânduri în {path}")

    def _on_result_activated(self, index) -> None:
        item = self.results_model.item(index.row(), 0)
        if item is not None:
            drive_id = item.data(DRIVE_ID_ROLE)
            if drive_id:
                self.drive_activated.emit(drive_id)

    # -- duplicate ------------------------------------------------------------

    def start_duplicates(self) -> None:
        self.duplicates_button.setEnabled(False)
        self.duplicates_progress.setVisible(True)
        self.status.setText("Se caută duplicate între discuri… (poate dura câteva secunde)")
        self.tabs.setCurrentIndex(1)

        def worker():
            try:
                hits = self.repository.find_duplicates()
                self.duplicates_ready.emit({"hits": hits, "error": ""})
            except Exception as error:  # noqa: BLE001
                self.duplicates_ready.emit({"hits": [], "error": str(error)})

        threading.Thread(target=worker, daemon=True).start()

    def _fill_duplicates(self, payload: dict) -> None:
        self.duplicates_button.setEnabled(True)
        self.duplicates_progress.setVisible(False)
        self.duplicates_model.removeRows(0, self.duplicates_model.rowCount())
        if payload["error"]:
            self.status.setText(f"Eroare la detectarea duplicatelor: {payload['error']}")
            return
        hits: list[SearchHit] = payload["hits"]
        groups: dict[tuple[str, Optional[int]], list[SearchHit]] = {}
        for hit in hits:
            groups.setdefault((hit.name.casefold(), hit.size_bytes), []).append(hit)
        for key in sorted(groups, key=lambda k: -len(groups[k])):
            group = groups[key]
            drive_count = len({hit.drive_id for hit in group})
            size_text = format_bytes(group[0].size_bytes) if group[0].size_bytes else "?"
            top = QStandardItem(
                f"{group[0].name}  —  {len(group)} ocurrențe pe {drive_count} discuri"
                f"  ·  {size_text} fiecare"
            )
            top.setData(None, DRIVE_ID_ROLE)
            for hit in group:
                child = QStandardItem(
                    f"{self._drive_label(hit.drive_id)} — {hit.path}"
                )
                child.setData(hit.drive_id, DRIVE_ID_ROLE)
                top.appendRow(child)
            self.duplicates_model.appendRow(top)
        self.status.setText(
            f"{len(groups)} grupuri de fișiere duplicate între discuri "
            f"(același nume și dimensiune). Double-click pe o ocurrență "
            "pentru a deschide discul."
        )

    def _on_duplicate_activated(self, index) -> None:
        item = self.duplicates_model.itemFromIndex(index)
        if item is not None:
            drive_id = item.data(DRIVE_ID_ROLE)
            if drive_id:
                self.drive_activated.emit(drive_id)


class BackupDialog(QDialog):
    """Backup/restaurare a bazei SQLite + informații despre aplicație."""

    restored = Signal()

    def __init__(self, repository: SqliteDriveRepository, db_path: str, parent=None):
        super().__init__(parent)
        from hddlist import __version__

        self.repository = repository
        self.db_path = db_path
        self.setWindowTitle("Backup / Despre hddList")
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        about = QLabel(
            f"hddList {__version__} — inventar discuri USB (Python + PySide6 + SQLite)"
        )
        about.setStyleSheet(f"font: bold 11pt '{FONT}'; color: #1B1B1B;")
        layout.addWidget(about)

        path_label = QLabel(f"Baza de date: {db_path}")
        path_label.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        path_label.setWordWrap(True)
        layout.addWidget(path_label)

        layout.addWidget(QLabel("Backup-uri existente (cele mai noi primele):"))
        self.backups_list = QListWidget()
        self.backups_list.setMinimumHeight(160)
        layout.addWidget(self.backups_list)

        buttons = QHBoxLayout()
        self.create_button = _primary_button("Creează backup acum")
        self.create_button.clicked.connect(self._on_create)
        buttons.addWidget(self.create_button)
        self.restore_button = _outline_button("Restaurează selectatul…")
        self.restore_button.clicked.connect(self._on_restore)
        buttons.addWidget(self.restore_button)
        self.open_folder_button = _outline_button("Deschide folderul…")
        self.open_folder_button.clicked.connect(self._on_open_folder)
        buttons.addWidget(self.open_folder_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.status = QLabel("")
        self.status.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        close = _outline_button("Închide")
        close.clicked.connect(self.accept)
        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_row.addWidget(close)
        layout.addLayout(close_row)

        self._refresh_list()

    def _refresh_list(self) -> None:
        self.backups_list.clear()
        for path in self.repository.list_backups():
            item = QListWidgetItem(os.path.basename(path))
            item.setData(Qt.UserRole, path)
            item.setToolTip(path)
            self.backups_list.addItem(item)
        self.restore_button.setEnabled(self.backups_list.count() > 0)

    def _on_create(self) -> None:
        try:
            path = self.repository.create_backup()
        except Exception as error:  # noqa: BLE001
            self.status.setText(f"Backup eșuat: {error}")
            return
        self._refresh_list()
        self.status.setText(f"Backup creat: {os.path.basename(path)}")

    def _on_restore(self) -> None:
        item = self.backups_list.currentItem()
        if item is None:
            self.status.setText("Selectează mai întâi un backup din listă.")
            return
        path = item.data(Qt.UserRole)
        answer = QMessageBox.warning(
            self,
            "Restaurează backup",
            f"Baza curentă va fi înlocuită cu:\n{os.path.basename(path)}\n\n"
            "Înainte se creează automat un backup de siguranță al bazei curente.\n"
            "Asigură-te că nu rulează nicio scanare. Continuă?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.repository.restore_backup(path)
        except Exception as error:  # noqa: BLE001
            self.status.setText(f"Restaurare eșuată: {error}")
            return
        self._refresh_list()
        self.status.setText("Backup restaurat. Lista de discuri a fost reîncărcată.")
        self.restored.emit()

    def _on_open_folder(self) -> None:
        folder = os.path.dirname(self.db_path)
        if os.name == "nt":
            os.startfile(folder)  # noqa: S606  (deschide Explorer pe folderul utilizatorului)
        else:
            self.status.setText(folder)
