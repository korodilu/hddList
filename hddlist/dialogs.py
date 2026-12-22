"""Dialoguri Qt: editare nume/note disc și căutare în structurile salvate."""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTableView,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from .formatting import format_bytes
from .models import DriveSummary, SearchHit
from .repository import SqliteDriveRepository

ACCENT = "#0F6CBD"
MUTED = "#616161"
FONT = "Segoe UI Variable"

DRIVE_ID_ROLE = int(Qt.UserRole) + 1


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


class DriveEditDialog(QDialog):
    """Editare nume personalizat + note pentru un disc."""

    def __init__(self, summary: DriveSummary, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Editează discul")
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        letter = summary.drive_letter.rstrip("\\")
        title = QLabel(f"{letter} — {summary.volume_label or 'Fără etichetă'}")
        title.setStyleSheet(f"font: bold 12pt '{FONT}'; color: #1B1B1B;")
        layout.addWidget(title)
        subtitle = QLabel(summary.model or "")
        subtitle.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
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

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = _outline_button("Anulează")
        cancel.clicked.connect(self.reject)
        save = _primary_button("Salvează")
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        layout.addLayout(buttons)

    def values(self) -> tuple[str, str]:
        return self.name_edit.text(), self.notes_edit.toPlainText()


class SearchDialog(QDialog):
    """Căutare în toate structurile salvate + detectare duplicate între discuri."""

    results_ready = Signal(list)
    duplicates_ready = Signal(list)
    drive_activated = Signal(str)

    def __init__(self, repository: SqliteDriveRepository, parent=None):
        super().__init__(parent)
        self.repository = repository
        self.setWindowTitle("Căutare în istoricul salvat")
        self.resize(980, 640)
        self._current_drive_id: Optional[str] = None
        self._drive_labels: dict[str, str] = {}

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
        layout.addLayout(bar)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, stretch=1)

        # tab rezultate
        self.results_model = QStandardItemModel()
        self.results_model.setHorizontalHeaderLabels(
            ["Nume", "Disc", "Cale completă", "Tip", "Dimensiune"]
        )
        self.results_view = QTableView()
        self.results_view.setModel(self.results_model)
        self.results_view.setEditTriggers(QTableView.NoEditTriggers)
        self.results_view.setSelectionBehavior(QTableView.SelectRows)
        self.results_view.doubleClicked.connect(self._on_result_activated)
        self.results_view.verticalHeader().setVisible(False)
        header = self.results_view.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Fixed)
        header.setSectionResizeMode(4, QHeaderView.Fixed)
        for column, width in ((1, 210), (3, 80), (4, 100)):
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
            "Același nume de fișier găsit pe cel puțin 2 discuri. "
            "Double-click pe o ocurrență pentru a deschide discul."
        )
        duplicates_hint.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        duplicates_hint.setWordWrap(True)
        self.duplicates_button = _outline_button("Detectează duplicate")
        self.duplicates_button.clicked.connect(self.start_duplicates)
        duplicates_bar.addWidget(duplicates_hint, stretch=1)
        duplicates_bar.addWidget(self.duplicates_button)
        duplicates_page = QWidget()
        duplicates_layout = QVBoxLayout(duplicates_page)
        duplicates_layout.setContentsMargins(0, 6, 0, 0)
        duplicates_layout.addLayout(duplicates_bar)
        duplicates_layout.addWidget(self.duplicates_view)
        self.tabs.addTab(duplicates_page, "Duplicate")

        self.status = QLabel("Introdu un termen și apasă Caută (sau Enter).")
        self.status.setStyleSheet(f"color: {MUTED}; font: 9pt '{FONT}';")
        layout.addWidget(self.status)

        self.results_ready.connect(self._fill_results)
        self.duplicates_ready.connect(self._fill_duplicates)
        self._refresh_drive_labels()

    # -- helpers ------------------------------------------------------------

    def _refresh_drive_labels(self) -> None:
        self._drive_labels = {}
        for summary in self.repository.get_drives():
            letter = summary.drive_letter.rstrip("\\")
            self._drive_labels[summary.id] = f"{summary.display_name} ({letter})"

    def set_current_drive(self, drive_id: Optional[str]) -> None:
        self._current_drive_id = drive_id

    def _drive_label(self, drive_id: str) -> str:
        return self._drive_labels.get(drive_id, drive_id)

    # -- căutare ------------------------------------------------------------

    def start_search(self) -> None:
        term = self.term_edit.text().strip()
        if not term:
            self.status.setText("Introdu un termen de căutare.")
            return
        drive_id = self._current_drive_id if self.scope_check.isChecked() else None
        self.search_button.setEnabled(False)
        self.status.setText(f"Se caută „{term}”…")
        self.tabs.setCurrentIndex(0)

        def worker():
            try:
                hits = self.repository.search_nodes(term, drive_id=drive_id)
            except Exception as error:  # noqa: BLE001
                hits = []
                self.results_ready.emit(["__error__", str(error)])
                return
            self.results_ready.emit(hits)

        threading.Thread(target=worker, daemon=True).start()

    def _fill_results(self, hits: list) -> None:
        self.search_button.setEnabled(True)
        self.results_model.removeRows(0, self.results_model.rowCount())
        if hits and hits[0] == "__error__":
            self.status.setText(f"Eroare la căutare: {hits[1]}")
            return
        for hit in hits:  # type: SearchHit
            name_item = QStandardItem(hit.name)
            name_item.setData(hit.drive_id, DRIVE_ID_ROLE)
            path_item = QStandardItem(hit.path)
            path_item.setToolTip(hit.path)  # calea completa la hover
            row = [
                name_item,
                QStandardItem(self._drive_label(hit.drive_id)),
                path_item,
                QStandardItem("Folder" if hit.is_directory else "Fișier"),
                QStandardItem("" if hit.is_directory else format_bytes(hit.size_bytes)),
            ]
            self.results_model.appendRow(row)
        self.status.setText(f"{len(hits)} rezultate pentru „{self.term_edit.text().strip()}”. "
                            "Double-click pe un rând pentru a deschide discul.")

    def _on_result_activated(self, index) -> None:
        item = self.results_model.item(index.row(), 0)
        if item is not None:
            drive_id = item.data(DRIVE_ID_ROLE)
            if drive_id:
                self.drive_activated.emit(drive_id)

    # -- duplicate ------------------------------------------------------------

    def start_duplicates(self) -> None:
        self.duplicates_button.setEnabled(False)
        self.status.setText("Se caută duplicate între discuri… (poate dura câteva secunde)")
        self.tabs.setCurrentIndex(1)

        def worker():
            try:
                hits = self.repository.find_duplicates()
            except Exception as error:  # noqa: BLE001
                self.duplicates_ready.emit(["__error__", str(error)])
                return
            self.duplicates_ready.emit(hits)

        threading.Thread(target=worker, daemon=True).start()

    def _fill_duplicates(self, hits: list) -> None:
        self.duplicates_button.setEnabled(True)
        self.duplicates_model.removeRows(0, self.duplicates_model.rowCount())
        if hits and hits[0] == "__error__":
            self.status.setText(f"Eroare la detectarea duplicatelor: {hits[1]}")
            return
        groups: dict[str, list[SearchHit]] = {}
        for hit in hits:  # type: SearchHit
            groups.setdefault(hit.name.casefold(), []).append(hit)
        for key in sorted(groups, key=lambda k: -len(groups[k])):
            group = groups[key]
            drive_count = len({hit.drive_id for hit in group})
            top = QStandardItem(
                f"{group[0].name}  —  {len(group)} ocurrențe pe {drive_count} discuri"
            )
            top.setData(None, DRIVE_ID_ROLE)
            for hit in group:
                child = QStandardItem(
                    f"{self._drive_label(hit.drive_id)} — {hit.path} "
                    f"({format_bytes(hit.size_bytes)})"
                )
                child.setData(hit.drive_id, DRIVE_ID_ROLE)
                top.appendRow(child)
            self.duplicates_model.appendRow(top)
        self.status.setText(
            f"{len(groups)} nume de fișiere duplicate între discuri. "
            "Double-click pe o ocurrență pentru a deschide discul."
        )

    def _on_duplicate_activated(self, index) -> None:
        item = self.duplicates_model.itemFromIndex(index)
        if item is not None:
            drive_id = item.data(DRIVE_ID_ROLE)
            if drive_id:
                self.drive_activated.emit(drive_id)
