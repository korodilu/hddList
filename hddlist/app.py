"""Interfata Qt (PySide6) pentru HddList — stil nativ Windows 11 (Fluent).

Layout identic cu versiunea C#/Tkinter:
- stanga: butoane „Detecteaza" / „Actualizeaza structura", carduri de discuri
  cu colturi rotunjite (titlu, model, liber/total, bara verde, stare);
- dreapta: titlu + model, detalii, bara „Ocupat" cu procent, sumar
  Total/Liber/Ocupat, „Structura fisiere" (arbore lazy, pagini de 500),
  „Istoricul conectarilor" (tabel cu scrollbar nativ);
- bara de stare jos.

Nucleul logic (repository, detector, scanner, devnotify) este importat din
pachetul comun python/hddlist — nu exista cod duplicat.

Threading: lucrul greu (detectie CIM, scanare) ruleaza in threaduri Python;
comunicarea cu UI-ul se face prin semnale Qt (queued, thread-safe).
Evenimentele device (WM_DEVICECHANGE) sunt drenate din coada interna cu un
QTimer de 250 ms — verificarea unei coade in-process este neglijabila.
"""

from __future__ import annotations

import os
import queue
import sys
import threading
from datetime import datetime, timezone
from typing import Optional

from PySide6.QtCore import QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTreeView,
    QTableView,
    QVBoxLayout,
    QWidget,
)

# nucleul comun (adaugat la sys.path de lansator / __main__)
from hddlist import scanner as scanner_module
from hddlist.detector import UsbDriveDetector
from hddlist.devnotify import DeviceNotifier
from hddlist.dialogs import DriveEditDialog, SearchDialog
from hddlist.formatting import format_bytes, format_dt, rel_time as _rel_time
from hddlist.models import DetectedDrive, DriveSummary, ScanCancelled
from hddlist.repository import SqliteDriveRepository, default_database_path
from hddlist.scanner import lower_thread_priority

PAGE_SIZE = 500

# paleta (Windows 11 Fluent)
ACCENT = "#0F6CBD"
ACCENT_HOVER = "#115EA3"
GREEN = "#107C10"
BG = "#F3F3F3"
CARD_BG = "#FFFFFF"
CARD_BORDER = "#E0E0E0"
CARD_SELECTED_BG = "#EFF6FC"
CARD_HOVER_BORDER = "#B4D6FA"
TEXT = "#1B1B1B"
MUTED = "#616161"
TRACK = "#E6E6E6"

FONT_FAMILY = "Segoe UI Variable"

NODE_KEY_ROLE = int(Qt.UserRole) + 1
MORE_ROLE = int(Qt.UserRole) + 2
MARKER_ROLE = int(Qt.UserRole) + 3


def _label(text: str, size: int = 10, bold: bool = False, color: str = TEXT) -> QLabel:
    lab = QLabel(text)
    font = QFont(FONT_FAMILY, size)
    font.setBold(bold)
    lab.setFont(font)
    lab.setStyleSheet(f"color: {color}; background: transparent; border: none;")
    return lab


class Bridge(QObject):
    """Semnale Qt emise din threadurile de lucru (queued catre UI)."""

    detection_done = Signal(list)
    detection_error = Signal(str)
    scan_progress = Signal(str, int, int)
    scan_done = Signal(str, object)
    scan_cancelled = Signal(str)
    scan_error = Signal(str, str)


class DriveCard(QFrame):
    """Card de disc in sidebar: colturi rotunjite, hover, selectie, tastatura."""

    clicked = Signal(str)
    navigate = Signal(int)  # -1 = cardul anterior, +1 = urmatorul

    def __init__(self, summary: DriveSummary, connected: bool, parent=None):
        super().__init__(parent)
        self.drive_id = summary.id
        self._selected = False
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("driveCard")
        self.setFocusPolicy(Qt.StrongFocus)

        letter = summary.drive_letter.rstrip("\\")
        free = summary.total_bytes - summary.used_bytes
        percent_used = (
            summary.used_bytes / summary.total_bytes * 100
            if summary.total_bytes
            else 0
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(4)

        top = QHBoxLayout()
        title = _label(f"{letter} — {summary.display_name or 'Fără etichetă'}", 11, bold=True)
        title.setWordWrap(True)  # numele lungi nu largesc cardul peste sidebar
        title.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        top.addWidget(title)
        badge = _label(
            "Conectat" if connected else "Deconectat",
            9, bold=True, color=GREEN if connected else MUTED,
        )
        top.addWidget(badge, alignment=Qt.AlignRight)
        layout.addLayout(top)

        layout.addWidget(_label(summary.model or "—", 9, color=MUTED))
        layout.addWidget(
            _label(
                f"Liber: {format_bytes(free)} din {format_bytes(summary.total_bytes)}",
                9, color=MUTED,
            )
        )

        bar = QProgressBar()
        bar.setRange(0, 100)
        bar.setValue(int(percent_used))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(
            "QProgressBar { border: none; background: #E6E6E6; border-radius: 3px; }"
            "QProgressBar::chunk { background: #107C10; border-radius: 3px; }"
        )
        layout.addWidget(bar)

        self._apply_style()

    def _apply_style(self) -> None:
        if self._selected:
            border, bg = f"2px solid {ACCENT}", CARD_SELECTED_BG
        else:
            border, bg = f"1px solid {CARD_BORDER}", CARD_BG
        self.setStyleSheet(
            f"QFrame#driveCard {{ background: {bg}; border: {border}; "
            "border-radius: 10px; }}"
        )

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._apply_style()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.setFocus()
            self.clicked.emit(self.drive_id)
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit(self.drive_id)
        elif key in (Qt.Key_Up, Qt.Key_Down):
            self.navigate.emit(-1 if key == Qt.Key_Up else 1)
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        if not self._selected:
            self.setStyleSheet(
                f"QFrame#driveCard {{ background: {CARD_BG}; "
                f"border: 1px solid {ACCENT}; border-radius: 10px; }}"
            )
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        if not self._selected:
            self._apply_style()
        super().focusOutEvent(event)

    def enterEvent(self, event) -> None:
        if not self._selected:
            self.setStyleSheet(
                f"QFrame#driveCard {{ background: {CARD_BG}; "
                f"border: 1px solid {CARD_HOVER_BORDER}; border-radius: 10px; }}"
            )
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self._selected:
            self._apply_style()
        super().leaveEvent(event)


class HddListQtApp(QMainWindow):
    def __init__(self, database_path: Optional[str] = None):
        super().__init__()
        self.setWindowTitle("hddList — diskuri USB")

        self._connected: dict[str, DetectedDrive] = {}
        self._current_drive_id: Optional[str] = None
        self._cards: dict[str, DriveCard] = {}
        self._card_order: list[str] = []
        self._search_dialog: Optional[SearchDialog] = None
        self._detect_running = False
        self._detect_queued = False
        self._closing = False

        self._settings = QSettings("HddList", "HddList")
        geometry = self._settings.value("window/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        else:
            self.resize(1320, 860)
        self.setMinimumSize(1180, 720)

        self._db_path = database_path or default_database_path()
        self.repository = SqliteDriveRepository(self._db_path)
        self.repository.initialize()
        self.detector = UsbDriveDetector()
        self.notifier = DeviceNotifier()

        self.bridge = Bridge()
        self._scan_queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._scan_cancel_events: dict[str, threading.Event] = {}
        self._pending_scan_ids: set[str] = set()

        self._build_ui()
        self._connect_bridge()

        self.notifier.start()
        threading.Thread(
            target=self._scan_worker, name="HddListQtScanner", daemon=True
        ).start()

        self._device_timer = QTimer(self)
        self._device_timer.timeout.connect(self._drain_device_events)
        self._device_timer.start(250)

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(2500)
        self._debounce_timer.timeout.connect(self.refresh_drives)

        QTimer.singleShot(100, self.refresh_drives)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        central.setStyleSheet(f"background: {BG};")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(16, 12, 16, 8)
        root.setSpacing(16)

        self._build_sidebar(root)
        self._build_main_pane(root)

        self.statusBar().setStyleSheet(f"background: {CARD_BG}; color: {MUTED};")
        self.statusBar().showMessage("Se pornește detectarea…")
        self._status_indicator = _label("", 9, color=MUTED)
        self.statusBar().addPermanentWidget(self._status_indicator)

    def _update_status_indicator(self) -> None:
        """Indicator permanent: discuri conectate + scanari in curs."""
        connected = len(self._connected)
        scanning = len(self._scan_cancel_events) + len(self._pending_scan_ids)
        parts = [
            f"{connected} discuri conectate" if connected else "niciun disc conectat"
        ]
        if scanning:
            parts.append(f"se scanează {scanning}…")
        color = GREEN if connected else MUTED
        self._status_indicator.setText("   ·   ".join(parts))
        self._status_indicator.setStyleSheet(
            f"color: {color}; background: transparent; border: none; "
            f"font: bold 9pt '{FONT_FAMILY}';"
        )

    def _build_sidebar(self, root: QHBoxLayout) -> None:
        sidebar = QFrame()
        sidebar.setFixedWidth(300)
        sidebar.setStyleSheet(f"background: #E9EBEE; border: none;")
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(14, 14, 14, 10)
        side_layout.setSpacing(6)

        self.detect_button = QPushButton("Detectează")
        self.detect_button.setCursor(Qt.PointingHandCursor)
        self.detect_button.setStyleSheet(
            f"QPushButton {{ background: {ACCENT}; color: white; border: none; "
            "border-radius: 6px; padding: 8px; font: 10pt 'Segoe UI Variable'; }}"
            f"QPushButton:hover {{ background: {ACCENT_HOVER}; }}"
            "QPushButton:disabled { background: #C3C9D4; }"
        )
        self.detect_button.clicked.connect(self.refresh_drives)
        side_layout.addWidget(self.detect_button)

        self.scan_button = QPushButton("Actualizează structura")
        self.scan_button.setCursor(Qt.PointingHandCursor)
        self.scan_button.setStyleSheet(
            "QPushButton { background: white; color: #1B1B1B; border: 1px solid #D0D0D0; "
            "border-radius: 6px; padding: 8px; font: 10pt 'Segoe UI Variable'; }"
            "QPushButton:hover { background: #F6F8FD; border-color: #0F6CBD; }"
            "QPushButton:disabled { color: #A2A9B3; background: #F1F2F4; }"
        )
        self.scan_button.clicked.connect(self.scan_selected)
        self.scan_button.setEnabled(False)
        side_layout.addWidget(self.scan_button)

        self.search_button = QPushButton("Căutare…")
        self.search_button.setCursor(Qt.PointingHandCursor)
        self.search_button.setStyleSheet(
            "QPushButton { background: white; color: #1B1B1B; border: 1px solid #D0D0D0; "
            "border-radius: 6px; padding: 8px; font: 10pt 'Segoe UI Variable'; }"
            "QPushButton:hover { background: #F6F8FD; border-color: #0F6CBD; }"
        )
        self.search_button.clicked.connect(self._open_search)
        side_layout.addWidget(self.search_button)

        self.backup_button = QPushButton("Backup / Despre…")
        self.backup_button.setCursor(Qt.PointingHandCursor)
        self.backup_button.setStyleSheet(
            "QPushButton { background: white; color: #1B1B1B; border: 1px solid #D0D0D0; "
            "border-radius: 6px; padding: 8px; font: 10pt 'Segoe UI Variable'; }"
            "QPushButton:hover { background: #F6F8FD; border-color: #0F6CBD; }"
        )
        self.backup_button.clicked.connect(self._open_backup_dialog)
        side_layout.addWidget(self.backup_button)

        heading = _label("DISCURI USB CUNOSCUTE", 9, bold=True, color=MUTED)
        side_layout.addSpacing(10)
        side_layout.addWidget(heading)

        self.cards_scroll = QScrollArea()
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.cards_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.cards_container = QWidget()
        self.cards_container.setStyleSheet("background: transparent;")
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 4, 0, 4)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch(1)
        self.cards_scroll.setWidget(self.cards_container)
        side_layout.addWidget(self.cards_scroll, stretch=1)

        root.addWidget(sidebar)

    def _build_main_pane(self, root: QHBoxLayout) -> None:
        pane = QFrame()
        pane.setStyleSheet(
            f"background: {CARD_BG}; border: 1px solid {CARD_BORDER}; border-radius: 8px;"
        )
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(6)

        # antet
        title_row = QHBoxLayout()
        self.detail_title = _label("Selectează un disc", 18, bold=True)
        title_row.addWidget(self.detail_title, stretch=1)
        self.edit_button = QPushButton("Editează nume / note…")
        self.edit_button.setCursor(Qt.PointingHandCursor)
        self.edit_button.setStyleSheet(
            "QPushButton { background: white; border: 1px solid #D0D0D0; border-radius: 6px; "
            "padding: 5px 12px; font: 9pt 'Segoe UI Variable'; }"
            "QPushButton:hover { background: #F6F8FD; border-color: #0F6CBD; }"
            "QPushButton:disabled { color: #A2A9B3; background: #F1F2F4; }"
        )
        self.edit_button.clicked.connect(self._open_edit_dialog)
        self.edit_button.setEnabled(False)
        title_row.addWidget(self.edit_button)
        layout.addLayout(title_row)
        self.detail_subtitle = _label("", 10, color=MUTED)
        layout.addWidget(self.detail_subtitle)
        layout.addSpacing(10)

        # detalii (2 coloane x 4 randuri)
        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(6)
        labels = (
            "Literă", "Etichetă",
            "Fișier sistem", "Serial disk",
            "Disc fizic", "Prima detectare",
            "Ultima detectare", "Ultima scanare",
        )
        self.detail_values: list[QLabel] = []
        for index, text in enumerate(labels):
            row, column = divmod(index, 2)
            cell = QHBoxLayout()
            cell.addWidget(_label(f"{text}: ", 10, bold=True))
            value = _label("—", 10)
            cell.addWidget(value)
            cell.addStretch(1)
            grid.addLayout(cell, row, column)
            self.detail_values.append(value)
        layout.addLayout(grid)
        layout.addSpacing(8)

        # bara Ocupat
        bar_row = QHBoxLayout()
        bar_row.addWidget(_label("Ocupat", 10, bold=True))
        self.occupancy_bar = QProgressBar()
        self.occupancy_bar.setRange(0, 100)
        self.occupancy_bar.setValue(0)
        self.occupancy_bar.setTextVisible(False)
        self.occupancy_bar.setFixedHeight(14)
        self.occupancy_bar.setStyleSheet(
            "QProgressBar { border: none; background: #E6E6E6; border-radius: 7px; }"
            "QProgressBar::chunk { background: #107C10; border-radius: 7px; }"
        )
        bar_row.addWidget(self.occupancy_bar, stretch=1)
        self.occupancy_percent = _label("—", 10, bold=True)
        bar_row.addWidget(self.occupancy_percent)
        layout.addLayout(bar_row)

        # sumar
        summary_row = QHBoxLayout()
        self.summary_total = self._summary_pair(summary_row, "Total")
        self.summary_free = self._summary_pair(summary_row, "Liber")
        self.summary_used = self._summary_pair(summary_row, "Ocupat")
        summary_row.addStretch(1)
        layout.addLayout(summary_row)

        self.notes_label = _label("", 9, color=MUTED)
        self.notes_label.setWordWrap(True)
        self.notes_label.setVisible(False)
        layout.addWidget(self.notes_label)

        layout.addWidget(self._separator())

        # structura
        struct_header = QHBoxLayout()
        struct_header.addWidget(_label("Structură fișiere", 11, bold=True))
        struct_header.addStretch(1)
        self.rescan_button = QPushButton("Actualizează structura")
        self.rescan_button.setCursor(Qt.PointingHandCursor)
        self.rescan_button.setStyleSheet(
            "QPushButton { background: white; border: 1px solid #D0D0D0; border-radius: 6px; "
            "padding: 5px 12px; font: 9pt 'Segoe UI Variable'; }"
            "QPushButton:hover { background: #F6F8FD; border-color: #0F6CBD; }"
            "QPushButton:disabled { color: #A2A9B3; background: #F1F2F4; }"
        )
        self.rescan_button.clicked.connect(self.scan_selected)
        self.rescan_button.setEnabled(False)
        struct_header.addWidget(self.rescan_button)
        layout.addLayout(struct_header)

        self.structure_info = _label(
            "Extinde directoarele pentru încărcare la cerere, în pagini de 500 de elemente.",
            9, color=MUTED,
        )
        layout.addWidget(self.structure_info)

        self.structure_model = QStandardItemModel()
        self.structure_model.setHorizontalHeaderLabels(["Nume", "Tip", "Dimensiune"])
        self.structure_view = QTreeView()
        self.structure_view.setModel(self.structure_model)
        self.structure_view.setUniformRowHeights(True)
        self.structure_view.setAlternatingRowColors(False)
        self.structure_view.setStyleSheet(
            "QTreeView { border: 1px solid #E0E0E0; border-radius: 6px; background: white; }"
            "QTreeView::item { padding: 4px; }"
            "QHeaderView::section { background: #F3F3F3; border: none; padding: 6px; "
            "font: bold 9pt 'Segoe UI Variable'; color: #616161; }"
        )
        header = self.structure_view.header()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.structure_view.expanded.connect(self._on_tree_expanded)
        self.structure_view.clicked.connect(self._on_tree_clicked)
        layout.addWidget(self.structure_view, stretch=3)

        layout.addWidget(self._separator())

        # istoric
        hist_header = QHBoxLayout()
        hist_header.addWidget(_label("Istoricul conectărilor", 11, bold=True))
        hist_header.addStretch(1)
        self.history_info = _label("", 9, color=MUTED)
        hist_header.addWidget(self.history_info)
        layout.addLayout(hist_header)

        self.history_model = QStandardItemModel()
        self.history_model.setHorizontalHeaderLabels(
            ["Data", "Literă", "Etichetă", "Total", "Liber"]
        )
        self.history_view = QTableView()
        self.history_view.setModel(self.history_model)
        self.history_view.setStyleSheet(
            "QTableView { border: 1px solid #E0E0E0; border-radius: 6px; background: white; }"
            "QHeaderView::section { background: #F3F3F3; border: none; padding: 6px; "
            "font: bold 9pt 'Segoe UI Variable'; color: #616161; }"
        )
        self.history_view.verticalHeader().setVisible(False)
        hheader = self.history_view.horizontalHeader()
        # latimi fixe deterministe (ResizeToContents eliptizeaza textul)
        hheader.setSectionResizeMode(0, QHeaderView.Fixed)
        hheader.setSectionResizeMode(1, QHeaderView.Fixed)
        hheader.setSectionResizeMode(2, QHeaderView.Stretch)
        hheader.setSectionResizeMode(3, QHeaderView.Fixed)
        hheader.setSectionResizeMode(4, QHeaderView.Fixed)
        for column, width in ((0, 165), (1, 70), (3, 115), (4, 115)):
            self.history_view.setColumnWidth(column, width)
        layout.addWidget(self.history_view, stretch=2)

        root.addWidget(pane, stretch=1)

    @staticmethod
    def _separator() -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setStyleSheet(f"background: {CARD_BORDER}; border: none; max-height: 1px;")
        line.setFixedHeight(1)
        return line

    @staticmethod
    def _summary_pair(row: QHBoxLayout, label: str) -> QLabel:
        row.addWidget(_label(f"{label}: ", 10, bold=True))
        value = _label("—", 10)
        row.addWidget(value)
        row.addSpacing(28)
        return value

    def _connect_bridge(self) -> None:
        self.bridge.detection_done.connect(self._apply_detection)
        self.bridge.detection_error.connect(self._on_detection_error)
        self.bridge.scan_progress.connect(self._on_scan_progress)
        self.bridge.scan_done.connect(self._on_scan_done)
        self.bridge.scan_cancelled.connect(self._on_scan_cancelled)
        self.bridge.scan_error.connect(self._on_scan_error)

    # ------------------------------------------------------------------
    # Carduri
    # ------------------------------------------------------------------
    def _render_drive_cards(self) -> None:
        while self.cards_layout.count() > 1:  # pastreaza stretch-ul final
            item = self.cards_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._cards.clear()
        self._card_order: list[str] = []

        summaries = self.repository.get_drives()
        if not summaries:
            empty = _label(
                "Niciun disc cunoscut încă.\nApasă „Detectează” cu un disc USB conectat.",
                10, color=MUTED,
            )
            self.cards_layout.insertWidget(0, empty)
            return

        # grupare pe disc fizic (inventar de harduri, nu doar volume)
        groups: dict[str, list[DriveSummary]] = {}
        for summary in summaries:
            groups.setdefault(summary.physical_id or summary.id, []).append(summary)

        position = 0
        for group in groups.values():
            label_text = group[0].physical_label
            if len(group) > 1:
                label_text += f" — {len(group)} volume"
            header = _label(label_text.upper(), 8, bold=True, color=MUTED)
            header.setWordWrap(True)  # nu forta latimea containerului peste viewport
            self.cards_layout.insertWidget(position, header)
            position += 1
            for summary in group:
                card = DriveCard(summary, summary.id in self._connected)
                card.clicked.connect(self._select_card)
                card.navigate.connect(self._navigate_card)
                self.cards_layout.insertWidget(position, card)
                position += 1
                self._cards[summary.id] = card
                self._card_order.append(summary.id)
            self.cards_layout.insertSpacing(position, 8)
            position += 1

        if self._current_drive_id in self._cards:
            self._select_card(self._current_drive_id, refresh=False)
        elif summaries:
            self._select_card(summaries[0].id)

    def _navigate_card(self, direction: int) -> None:
        """Navigare cu sagetile intre carduri (focus + selectie)."""
        if not self._card_order:
            return
        current = self._current_drive_id
        try:
            index = self._card_order.index(current)
        except ValueError:
            index = 0
        index = (index + direction) % len(self._card_order)
        drive_id = self._card_order[index]
        self._select_card(drive_id)
        card = self._cards.get(drive_id)
        if card is not None:
            card.setFocus()
            self.cards_scroll.ensureWidgetVisible(card)

    def _select_card(self, drive_id: str, refresh: bool = True) -> None:
        if drive_id not in self._cards:
            return
        self._current_drive_id = drive_id
        for card_id, card in self._cards.items():
            card.set_selected(card_id == drive_id)
        if refresh:
            self._on_drive_selected()

    # ------------------------------------------------------------------
    # Detectare
    # ------------------------------------------------------------------
    def refresh_drives(self) -> None:
        if self._detect_running:
            self._detect_queued = True  # rulează o detectare; reprogramăm după
            return
        self._detect_running = True
        self.statusBar().showMessage("Se detectează discurile USB…")
        self.detect_button.setEnabled(False)
        threading.Thread(
            target=self._detect_worker, name="HddListQtDetector", daemon=True
        ).start()

    def _emit(self, signal, *args) -> None:
        """Emisie Qt din thread de lucru; ignorata dupa inchiderea ferestrei
        (previne 'Signal source has been deleted' la teardown)."""
        if not self._closing:
            signal.emit(*args)

    def _detect_worker(self) -> None:
        try:
            drives = self.detector.detect()
            # inainte de save: marcheaza deconectarile, ca save_detection
            # sa distinga reconectarea (sesiune noua) de re-detectare
            self.repository.mark_disconnected_except([drive.id for drive in drives])
            for drive in drives:
                self.repository.save_detection(drive)
            self._emit(self.bridge.detection_done, drives)
        except Exception as error:  # noqa: BLE001
            self._emit(self.bridge.detection_error, str(error))

    def _finish_detection(self) -> None:
        self._detect_running = False
        self.detect_button.setEnabled(True)
        if self._detect_queued:
            self._detect_queued = False
            QTimer.singleShot(0, self.refresh_drives)

    def _on_detection_error(self, message: str) -> None:
        self._finish_detection()
        self.statusBar().showMessage(f"Eroare la detectare: {message}")

    def _apply_detection(self, drives: list) -> None:
        self._finish_detection()
        self._connected = {drive.id: drive for drive in drives}
        for drive_id in list(self._scan_cancel_events):
            if drive_id not in self._connected:
                self._scan_cancel_events[drive_id].set()
        self._render_drive_cards()
        for summary in self.repository.get_drives():
            if (
                summary.id in self._connected
                and summary.last_scan is None
                and summary.id not in self._scan_cancel_events
                and summary.id not in self._pending_scan_ids
            ):
                self._enqueue_scan(summary.id, auto=True)
        self.statusBar().showMessage(
            f"{len(drives)} discuri USB conectate. Datele au fost actualizate."
        )
        self._update_status_indicator()

    def _drain_device_events(self) -> None:
        try:
            while True:
                self.notifier.events.get_nowait()
                # debounce: reporneste cronometrul; detectarea ruleaza o singura
                # data, la 2.5 s dupa ULTIMUL eveniment (furtuni USB = o detectare)
                self._debounce_timer.start()
                self.statusBar().showMessage(
                    "Schimbare de discuri detectată — se reîmprospătează…"
                )
        except queue.Empty:
            pass

    # ------------------------------------------------------------------
    # Selecție + randare detalii
    # ------------------------------------------------------------------
    def _on_drive_selected(self) -> None:
        summaries = {s.id: s for s in self.repository.get_drives()}
        summary = summaries.get(self._current_drive_id)
        self._render_details(summary)
        self._render_structure(summary)
        self._render_history(summary)
        can_scan = summary is not None and summary.id in self._connected
        self.scan_button.setEnabled(can_scan)
        self.rescan_button.setEnabled(can_scan)
        self.edit_button.setEnabled(summary is not None)
        if self._search_dialog is not None:
            self._search_dialog.set_current_drive(self._current_drive_id)

    def _render_details(self, summary: Optional[DriveSummary]) -> None:
        if summary is None:
            self.detail_title.setText("Selectează un disc")
            self.detail_subtitle.setText("")
            for value in self.detail_values:
                value.setText("—")
            self.occupancy_bar.setValue(0)
            self.occupancy_percent.setText("—")
            self.summary_total.setText("—")
            self.summary_free.setText("—")
            self.summary_used.setText("—")
            self.notes_label.setVisible(False)
            return

        letter = summary.drive_letter.rstrip("\\")
        self.detail_title.setText(f"{letter} — {summary.display_name or 'Fără etichetă'}")
        self.detail_subtitle.setText(summary.model or "—")

        free = summary.total_bytes - summary.used_bytes
        percent_used = (
            summary.used_bytes / summary.total_bytes * 100
            if summary.total_bytes
            else 0
        )
        self.occupancy_bar.setValue(int(percent_used))
        self.occupancy_percent.setText(f"{percent_used:.1f} %")

        values = (
            f"{letter}\\",
            summary.volume_label or "—",
            summary.file_system or "—",
            summary.serial_number or "—",
            summary.physical_label,
            format_dt(summary.first_seen),
            f"{format_dt(summary.last_seen)} ({_rel_time(summary.last_seen)})",
            (
                f"{format_dt(summary.last_scan)} ({_rel_time(summary.last_scan)})"
                if summary.last_scan
                else "niciodată"
            ),
        )
        for value, text in zip(self.detail_values, values):
            value.setText(text)

        self.summary_total.setText(format_bytes(summary.total_bytes))
        self.summary_free.setText(format_bytes(free))
        self.summary_used.setText(format_bytes(summary.used_bytes))

        if summary.notes:
            self.notes_label.setText(f"Note: {summary.notes}")
            self.notes_label.setVisible(True)
        else:
            self.notes_label.setVisible(False)

    # ------------------------------------------------------------------
    # Arbore lazy
    # ------------------------------------------------------------------
    def _render_structure(self, summary: Optional[DriveSummary]) -> None:
        self.structure_model.removeRows(0, self.structure_model.rowCount())
        if summary is None:
            self.structure_info.setText(
                "Extinde directoarele pentru încărcare la cerere, "
                "în pagini de 500 de elemente."
            )
            return
        if not summary.last_scan:
            self.structure_info.setText(
                "Nicio structură salvată. Se scanează automat la conectare, "
                "sau apasă „Actualizează structura”."
                if summary.id in self._connected
                else "Nicio structură salvată. Discul nu este conectat."
            )
            return
        directories, files = self.repository.get_structure_summary(summary.id)
        self.structure_info.setText(
            f"Ultima scanare: {format_dt(summary.last_scan)} · "
            + f"{directories:,}".replace(",", ".") + " foldere, "
            + f"{files:,}".replace(",", ".") + " fișiere"
        )
        root_node = self.repository.get_node(summary.id, 0)
        if root_node is None:
            return
        row = self._make_node_row(root_node, is_root=True,
                                  total_bytes=summary.total_bytes)
        self.structure_model.appendRow(row)
        root_item = self.structure_model.item(0, 0)
        self._load_structure_page(summary.id, root_item, 0, 0)
        # root expandat implicit pentru o prima impresie mai buna
        self.structure_view.expand(self.structure_model.index(0, 0))

    def _make_node_row(self, node, is_root: bool = False,
                       total_bytes: Optional[int] = None) -> list[QStandardItem]:
        """Construieste un rand de 3 coloane (Nume, Tip, Dimensiune)."""
        name = QStandardItem(node.name)
        name.setEditable(False)
        name.setData(node.node_key, NODE_KEY_ROLE)

        tip_text = "Volum" if is_root else ("Folder" if node.is_directory else "Fișier")
        tip = QStandardItem(tip_text)
        tip.setEditable(False)

        if is_root:
            size_text = format_bytes(total_bytes)
        else:
            size_text = "" if node.is_directory else format_bytes(node.size_bytes)
        size = QStandardItem(size_text)
        size.setEditable(False)
        size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)

        if node.has_children:
            marker = QStandardItem("")
            marker.setEditable(False)
            marker.setData(True, MARKER_ROLE)
            name.appendRow(marker)
        return [name, tip, size]

    def _load_structure_page(self, drive_id: str, parent_item: QStandardItem,
                             parent_key, offset: int) -> None:
        page = self.repository.get_structure_page(
            drive_id, parent_key, limit=PAGE_SIZE, offset=offset
        )
        for node in page.nodes:
            parent_item.appendRow(self._make_node_row(node))
        if page.has_more:
            more = QStandardItem(
                f"· · · încarcă următoarele {PAGE_SIZE} elemente · · ·"
            )
            more.setEditable(False)
            more.setForeground(QBrush(QColor(ACCENT)))
            more.setData(
                (drive_id, parent_item, parent_key, offset + PAGE_SIZE), MORE_ROLE
            )
            parent_item.appendRow(more)

    def _on_tree_expanded(self, index) -> None:
        item = self.structure_model.itemFromIndex(index)
        if item is None:
            return
        # incarcare lazy: daca primul copil e marcatorul, il inlocuim cu pagina
        if item.rowCount() == 1:
            child = item.child(0)
            if child is not None and child.data(MARKER_ROLE):
                item.removeRow(0)
                drive_id = self._current_drive_id
                key = item.data(NODE_KEY_ROLE)
                if drive_id and key is not None:
                    self._load_structure_page(drive_id, item, key, 0)

    def _on_tree_clicked(self, index) -> None:
        item = self.structure_model.itemFromIndex(index)
        if item is None:
            return
        more = item.data(MORE_ROLE)
        if more:
            drive_id, parent_item, parent_key, next_offset = more
            parent_item.removeRow(item.row())
            self._load_structure_page(drive_id, parent_item, parent_key, next_offset)

    # ------------------------------------------------------------------
    # Istoric
    # ------------------------------------------------------------------
    def _render_history(self, summary: Optional[DriveSummary]) -> None:
        self.history_model.removeRows(0, self.history_model.rowCount())
        if summary is None:
            self.history_info.setText("")
            return
        entries = self.repository.get_history(summary.id, limit=100)
        self.history_info.setText(
            f"{len(entries)} conectări înregistrate (ultimele 100 afișate)"
        )
        for entry in entries:
            row = [
                QStandardItem(format_dt(entry.seen_at)),
                QStandardItem(entry.drive_letter.rstrip("\\")),
                QStandardItem(entry.volume_label or "—"),
                QStandardItem(format_bytes(entry.total_bytes)),
                QStandardItem(format_bytes(entry.total_bytes - entry.used_bytes)),
            ]
            for cell in row:
                cell.setEditable(False)
            self.history_model.appendRow(row)

    # ------------------------------------------------------------------
    # Scanare
    # ------------------------------------------------------------------
    def scan_selected(self) -> None:
        drive_id = self._current_drive_id
        if not drive_id or drive_id not in self._connected:
            return
        self._enqueue_scan(drive_id, auto=False)

    def _enqueue_scan(self, drive_id: str, auto: bool) -> None:
        if drive_id in self._pending_scan_ids or drive_id in self._scan_cancel_events:
            return
        self._pending_scan_ids.add(drive_id)
        self._scan_queue.put(drive_id)
        self.statusBar().showMessage(
            ("Scanare programată" if auto else "Scanare pornită")
            + f" pentru {drive_id}. Structura veche rămâne până la finalizare."
        )
        self._update_status_indicator()

    def _scan_worker(self) -> None:
        lower_thread_priority()
        while True:
            drive_id = self._scan_queue.get()
            if drive_id is None:
                return
            self._pending_scan_ids.discard(drive_id)
            cancel_event = threading.Event()
            self._scan_cancel_events[drive_id] = cancel_event
            try:
                connected = self._connected.get(drive_id)
                if connected is None or not os.path.isdir(connected.drive_letter):
                    raise FileNotFoundError(
                        f"Volumul nu mai este disponibil: "
                        f"{connected.drive_letter if connected else drive_id}"
                    )
                session = self.repository.begin_structure_scan(drive_id)
                try:
                    result = scanner_module.scan(
                        connected.drive_letter,
                        session,
                        progress=lambda p: self._emit(
                            self.bridge.scan_progress, drive_id,
                            p.directory_count, p.file_count
                        ),
                        should_cancel=cancel_event.is_set,
                    )
                    session.complete()
                    self._emit(self.bridge.scan_done, drive_id, result)
                except BaseException:
                    session.close()
                    raise
            except ScanCancelled:
                self._emit(self.bridge.scan_cancelled, drive_id)
            except Exception as error:  # noqa: BLE001
                self._emit(self.bridge.scan_error, drive_id, str(error))
            finally:
                self._scan_cancel_events.pop(drive_id, None)

    def _on_scan_progress(self, drive_id: str, directories: int, files: int) -> None:
        self.statusBar().showMessage(
            f"Se scanează {drive_id}… "
            + f"{directories:,}".replace(",", ".") + " foldere, "
            + f"{files:,}".replace(",", ".") + " fișiere"
        )

    def _on_scan_done(self, drive_id: str, result) -> None:
        self._after_scan(drive_id)
        if result.error_count:
            self.statusBar().showMessage(
                f"Scanare finalizată pentru {drive_id}: "
                f"{result.error_count} elemente inaccesibile sărite."
            )
            self._show_scan_errors(drive_id, result)
        else:
            self.statusBar().showMessage(
                f"Scanare finalizată pentru {drive_id}. Datele au fost actualizate."
            )

    def _show_scan_errors(self, drive_id: str, result) -> None:
        """Dialog nemodal cu elementele inaccesibile sarite la scanare."""
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(self)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.setWindowTitle("Elemente sărite la scanare")
        box.setIcon(QMessageBox.Warning)
        shown = result.errors[:15]
        details = "\n".join(shown)
        if result.error_count > len(shown):
            details += f"\n… și încă {result.error_count - len(shown)}."
        box.setText(
            f"Scanarea pentru {drive_id} s-a încheiat, dar "
            f"{result.error_count} elemente au fost inaccesibile și sărite.\n"
            "Structura salvată este completă pentru restul elementelor."
        )
        box.setDetailedText(details)
        box.setStandardButtons(QMessageBox.Ok)
        box.show()

    def _on_scan_cancelled(self, drive_id: str) -> None:
        self._after_scan(drive_id)
        self.statusBar().showMessage(
            f"Scanare oprită pentru {drive_id}. Arborele anterior a fost păstrat."
        )

    def _on_scan_error(self, drive_id: str, error: str) -> None:
        self._after_scan(drive_id)
        self.statusBar().showMessage(
            f"Scanarea pentru {drive_id} a eșuat: {error}. "
            "Structura anterioară a fost păstrată."
        )

    def _after_scan(self, drive_id: str) -> None:
        self._render_drive_cards()
        if self._current_drive_id == drive_id:
            self._on_drive_selected()
        self._update_status_indicator()

    # ------------------------------------------------------------------
    # Editare nume / note si cautare
    # ------------------------------------------------------------------
    def _open_edit_dialog(self) -> None:
        summaries = {s.id: s for s in self.repository.get_drives()}
        summary = summaries.get(self._current_drive_id)
        if summary is None:
            return
        dialog = DriveEditDialog(summary, self.repository, self)
        dialog.exec()
        if not dialog.changed:
            return
        if dialog.action == "deleted":
            if self._current_drive_id == summary.id:
                self._current_drive_id = None
            message = f"Discul „{summary.display_name}” a fost șters din inventar."
        elif dialog.action == "merged":
            message = f"Istoricul a fost mutat: {dialog.merge_moved} intrări."
        else:
            message = "Numele și notele au fost salvate."
        self._render_drive_cards()
        self._on_drive_selected()
        self.statusBar().showMessage(message)

    def _open_backup_dialog(self) -> None:
        from hddlist.dialogs import BackupDialog

        dialog = BackupDialog(self.repository, self._db_path, self)
        dialog.restored.connect(self._on_backup_restored)
        dialog.exec()

    def _on_backup_restored(self) -> None:
        self._connected = {}
        self._current_drive_id = None
        self._render_drive_cards()
        self._on_drive_selected()
        self.statusBar().showMessage(
            "Backup restaurat. Apasă „Detectează” pentru starea curentă a discurilor."
        )

    def _open_search(self) -> None:
        if self._search_dialog is None:
            self._search_dialog = SearchDialog(self.repository, self)
            self._search_dialog.drive_activated.connect(self._on_search_drive_activated)
        self._search_dialog.set_current_drive(self._current_drive_id)
        self._search_dialog.show()
        self._search_dialog.raise_()
        self._search_dialog.activateWindow()

    def _on_search_drive_activated(self, drive_id: str) -> None:
        """Din rezultatele cautarii: selecteaza discul in fereastra principala."""
        self._select_card(drive_id)
        card = self._cards.get(drive_id)
        if card is not None:
            self.cards_scroll.ensureWidgetVisible(card)

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:
        self._closing = True  # threadurile nu mai emit semnale Qt
        self._settings.setValue("window/geometry", self.saveGeometry())
        for cancel in self._scan_cancel_events.values():
            cancel.set()
        self.notifier.stop()
        self._scan_queue.put(None)
        super().closeEvent(event)


def _acquire_single_instance_mutex():
    """Mutex Windows numit: o singura instanta a aplicatiei la un moment dat.

    Intoarce (achiziționat, handle). Pe non-Windows intoarce (True, None).
    Nu e o masura de securitate, doar previne doua procese scriind in
    aceeasi baza SQLite.
    """
    if os.name != "nt":
        return True, None
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, "Local\\HddListSingleInstance")
    if not handle:
        return True, None  # nu putem crea mutex-ul; pornim oricum
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return False, None
    return True, handle


def run_app(database_path: Optional[str] = None) -> int:
    acquired, mutex = _acquire_single_instance_mutex()
    app = QApplication.instance() or QApplication(sys.argv)
    if not acquired:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.information(
            None,
            "hddList",
            "hddList rulează deja.\nComutați la fereastra existentă din bara de activități.",
        )
        return 0
    app.setStyle("windows11")
    app.setFont(QFont(FONT_FAMILY, 10))
    window = HddListQtApp(database_path)
    window.show()
    try:
        return app.exec()
    finally:
        if mutex:
            import ctypes

            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(mutex))
