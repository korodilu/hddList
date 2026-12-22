"""Interfata Tkinter pentru HddList — tema dark moderna, fara dependente externe.

Arhitectura:
- threaduri de lucru (detectie, scanare) comunica cu UI-ul printr-o coada de
  mesaje drenata cu after() (verificarea unei coade interne in-process este
  practic gratuita, spre deosebire de polling de sistem);
- detectia porneste la evenimente WM_DEVICECHANGE (devnotify), nu in bucla;
- scanarea structurii ruleaza intr-un singur thread de lucru, cu prioritate
  redusa, si este anulabila la deconectarea discului.
"""

from __future__ import annotations

import os
import queue
import threading
import traceback
from datetime import datetime, timezone
from typing import Optional

import tkinter as tk
from tkinter import ttk

from . import scanner as scanner_module
from .detector import UsbDriveDetector
from .devnotify import DeviceNotifier
from .models import DetectedDrive, DriveSummary, ScanCancelled
from .repository import SqliteDriveRepository, default_database_path
from .scanner import lower_thread_priority

PAGE_SIZE = 500

# ---------------------------------------------------------------------------
# Paleta (light, contrast AA, accent albastru)
# ---------------------------------------------------------------------------
BG = "#f4f5f7"
PANEL = "#ffffff"
PANEL_2 = "#eceef2"
BORDER = "#d8dbe1"
TEXT = "#1b1d22"
MUTED = "#5b6470"
ACCENT = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
GREEN = "#059669"
RED = "#dc2626"
FONT = "Segoe UI"
FONT_UI = (FONT, 10)
FONT_SMALL = (FONT, 9)
FONT_TITLE = (FONT, 16, "bold")
FONT_SUBTITLE = (FONT, 10)
FONT_SECTION = (FONT, 11, "bold")


def format_bytes(value: Optional[int]) -> str:
    if value is None:
        return "—"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if size < 1024 or unit == "PB":
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PB"


def format_dt(value: Optional[datetime]) -> str:
    if value is None:
        return "—"
    local = value.astimezone()
    return local.strftime("%d.%m.%Y %H:%M")


def _rel_time(value: Optional[datetime]) -> str:
    if value is None:
        return "—"
    delta = datetime.now(timezone.utc) - value
    seconds = int(delta.total_seconds())
    if seconds < 0:
        seconds = 0
    if seconds < 60:
        return "chiar acum"
    if seconds < 3600:
        return f"{seconds // 60} min în urmă"
    if seconds < 86400:
        return f"{seconds // 3600} h în urmă"
    return f"{seconds // 86400} zile în urmă"


class HddListApp(tk.Tk):
    def __init__(self, database_path: Optional[str] = None):
        super().__init__()
        self.title("HddList — inventar diskuri USB")
        self.configure(bg=BG)
        self.geometry("1200x740")
        self.minsize(940, 600)

        self._db_path = database_path or default_database_path()
        self.repository = SqliteDriveRepository(self._db_path)
        self.repository.initialize()
        self.detector = UsbDriveDetector()
        self.notifier = DeviceNotifier()

        self.messages: "queue.Queue[tuple]" = queue.Queue()
        self._scan_queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._scan_cancel_events: dict[str, threading.Event] = {}
        self._pending_scan_ids: set[str] = set()
        self._connected: dict[str, DetectedDrive] = {}
        self._current_drive_id: Optional[str] = None
        self._loaded_tree_drive: Optional[str] = None
        self._node_keys: dict[str, int] = {}
        self._more_offsets: dict[str, tuple] = {}

        self._build_style()
        self._build_ui()

        self.notifier.start()
        threading.Thread(
            target=self._scan_worker, name="HddListScanner", daemon=True
        ).start()
        self.after(150, self._drain_messages)
        self.after(100, self.refresh_drives)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # Stil
    # ------------------------------------------------------------------
    def _build_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure(".", background=BG, foreground=TEXT, font=FONT_UI)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Card.TFrame", background=PANEL, relief="flat")

        style.configure(
            "Accent.TButton", background=ACCENT, foreground="#ffffff",
            borderwidth=0, focusthickness=0, padding=(14, 7), font=FONT_UI
        )
        style.map(
            "Accent.TButton",
            background=[("active", ACCENT_HOVER), ("disabled", "#c3c9d4")],
            foreground=[("disabled", "#868e9a")],
        )
        style.configure(
            "Ghost.TButton", background=PANEL_2, foreground=TEXT,
            borderwidth=0, focusthickness=0, padding=(12, 7), font=FONT_UI
        )
        style.map(
            "Ghost.TButton",
            background=[("active", "#e0e3e9"), ("disabled", "#f1f2f4")],
            foreground=[("disabled", "#a2a9b3")],
        )

        style.configure(
            "Treeview", background=PANEL, fieldbackground=PANEL,
            foreground=TEXT, borderwidth=0, rowheight=34, font=FONT_UI
        )
        style.map(
            "Treeview",
            background=[("selected", "#d5e2fa")],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Treeview.Heading", background=PANEL_2, foreground=MUTED,
            borderwidth=0, padding=(8, 7), font=(FONT, 9, "bold")
        )
        style.map(
            "Treeview.Heading",
            background=[("active", "#e4e7ec")],
            foreground=[("active", TEXT)],
        )
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 4, 0, 0))
        style.configure(
            "TNotebook.Tab", background=BG, foreground=MUTED, padding=(18, 9),
            borderwidth=0, font=FONT_UI
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", PANEL), ("active", "#edeef1")],
            foreground=[("selected", TEXT), ("active", TEXT)],
        )
        style.configure(
            "Vertical.TScrollbar", background="#c9cdd5", troughcolor=BG,
            borderwidth=0, arrowsize=12
        )
        style.configure(
            "Horizontal.TScrollbar", background="#c9cdd5", troughcolor=BG,
            borderwidth=0, arrowsize=12
        )
        style.configure(
            "Thin.Vertical.TScrollbar", background="#c9cdd5", troughcolor=BG,
            borderwidth=0, arrowsize=11, gripcount=0
        )
        style.configure(
            "Accent.Horizontal.TProgressbar", background=ACCENT,
            troughcolor=PANEL_2, borderwidth=0, thickness=10
        )

    # ------------------------------------------------------------------
    # Construcție UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        # --- bara de sus -------------------------------------------------
        header = ttk.Frame(self, style="TFrame", padding=(20, 16, 20, 12))
        header.pack(fill="x")
        title_box = ttk.Frame(header, style="TFrame")
        title_box.pack(side="left")
        tk.Label(
            title_box, text="HddList", font=FONT_TITLE, bg=BG, fg=TEXT
        ).pack(anchor="w")
        tk.Label(
            title_box,
            text="Inventar al diskurilor USB — volum, capacitate, istoric și structură",
            font=FONT_SUBTITLE, bg=BG, fg=MUTED,
        ).pack(anchor="w")

        self.refresh_button = ttk.Button(
            header, text="Reîmprospătează", style="Ghost.TButton",
            command=self.refresh_drives,
        )
        self.refresh_button.pack(side="right")
        self.scan_button = ttk.Button(
            header, text="Scanează structura", style="Accent.TButton",
            command=self.scan_selected, state="disabled",
        )
        self.scan_button.pack(side="right", padx=(0, 8))

        # --- corp principal ----------------------------------------------
        body = ttk.Frame(self, style="TFrame", padding=(20, 0, 20, 0))
        body.pack(fill="both", expand=True)

        # lista de diskuri (stânga)
        left = ttk.Frame(body, style="TFrame")
        left.pack(side="left", fill="y", padx=(0, 14))
        tk.Label(
            left, text="Diskuri", font=FONT_SECTION, bg=BG, fg=MUTED
        ).pack(anchor="w", pady=(0, 6))
        list_frame = tk.Frame(left, bg=BORDER, bd=0, highlightthickness=1,
                              highlightbackground=BORDER)
        list_frame.pack(fill="both", expand=True)
        self.drives_view = ttk.Treeview(
            list_frame, columns=("disc", "model", "total", "liber", "stare"),
            show="headings", selectmode="browse",
        )
        self.drives_view.heading("disc", text="Disc")
        self.drives_view.heading("model", text="Model")
        self.drives_view.heading("total", text="Total")
        self.drives_view.heading("liber", text="Liber")
        self.drives_view.heading("stare", text="Stare")
        self.drives_view.column("disc", width=150, anchor="w")
        self.drives_view.column("model", width=180, anchor="w")
        self.drives_view.column("total", width=90, anchor="e", stretch=False)
        self.drives_view.column("liber", width=90, anchor="e", stretch=False)
        self.drives_view.column("stare", width=110, anchor="center", stretch=False)
        self.drives_view.tag_configure("connected", foreground=TEXT)
        self.drives_view.tag_configure("disconnected", foreground=MUTED)
        self.drives_view.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(
            list_frame, orient="vertical", command=self.drives_view.yview,
            style="Thin.Vertical.TScrollbar"
        )
        self.drives_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.drives_view.bind("<<TreeviewSelect>>", lambda _e: self._on_drive_selected())

        # panou detalii (dreapta)
        right = ttk.Frame(body, style="TFrame")
        right.pack(side="left", fill="both", expand=True)
        self.notebook = ttk.Notebook(right)
        self.notebook.pack(fill="both", expand=True)

        self._build_details_tab()
        self._build_structure_tab()
        self._build_history_tab()

        # --- bara de stare ------------------------------------------------
        status = tk.Frame(self, bg=PANEL, bd=0, highlightthickness=1,
                          highlightbackground=BORDER)
        status.pack(fill="x", side="bottom")
        self.status_label = tk.Label(
            status, text="Se pornește detectarea…", font=FONT_SMALL,
            bg=PANEL, fg=MUTED, anchor="w", padx=14, pady=6
        )
        self.status_label.pack(fill="x")

    def _build_details_tab(self) -> None:
        tab = ttk.Frame(self.notebook, style="Card.TFrame", padding=24)
        self.notebook.add(tab, text="   Detalii   ")
        self.details_tab = tab

        self.detail_title = tk.Label(
            tab, text="Selectează un disc", font=(FONT, 18, "bold"),
            bg=PANEL, fg=TEXT
        )
        self.detail_title.pack(anchor="w")
        self.detail_state = tk.Label(
            tab, text="", font=(FONT, 10, "bold"), bg=PANEL, fg=MUTED
        )
        self.detail_state.pack(anchor="w", pady=(2, 14))

        self.usage_canvas = tk.Canvas(
            tab, height=12, bg=PANEL, bd=0, highlightthickness=0
        )
        self.usage_canvas.pack(fill="x")
        self._last_usage_percent = 0.0
        self.usage_canvas.bind(
            "<Configure>", lambda _e: self._draw_usage_bar(self._last_usage_percent)
        )
        self.usage_text = tk.Label(
            tab, text="", font=FONT_SMALL, bg=PANEL, fg=MUTED, anchor="w"
        )
        self.usage_text.pack(anchor="w", pady=(6, 18))

        grid = ttk.Frame(tab, style="Card.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        self.detail_rows: list[tuple[tk.Label, tk.Label]] = []
        for index, label in enumerate((
            "Model", "Număr serie disc", "Sistem de fișiere",
            "Capacitate totală", "Spațiu ocupat", "Spațiu liber",
            "Prima conectare", "Ultima conectare", "Ultima scanare",
        )):
            row, column = divmod(index, 2)
            cell = ttk.Frame(grid, style="Card.TFrame")
            cell.grid(row=row, column=column, sticky="ew", padx=(0, 24), pady=5)
            tk.Label(
                cell, text=label.upper(), font=(FONT, 8), bg=PANEL, fg=MUTED
            ).pack(anchor="w")
            value = tk.Label(cell, text="—", font=(FONT, 11), bg=PANEL, fg=TEXT)
            value.pack(anchor="w")
            self.detail_rows.append((value,))

    def _build_structure_tab(self) -> None:
        tab = ttk.Frame(self.notebook, style="Card.TFrame", padding=16)
        self.notebook.add(tab, text="   Structură   ")
        self.structure_tab = tab

        bar = ttk.Frame(tab, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 8))
        self.structure_info = tk.Label(
            bar, text="", font=FONT_UI, bg=PANEL, fg=MUTED, anchor="w"
        )
        self.structure_info.pack(side="left")
        self.rescan_button = ttk.Button(
            bar, text="Rescanează", style="Ghost.TButton",
            command=self.scan_selected,
        )
        self.rescan_button.pack(side="right")

        frame = tk.Frame(tab, bg=BORDER, bd=0, highlightthickness=1,
                         highlightbackground=BORDER)
        frame.pack(fill="both", expand=True)
        self.structure_view = ttk.Treeview(
            frame, columns=("nume", "tip", "dimensiune"), show="tree headings",
            selectmode="browse",
        )
        self.structure_view.heading("#0", text="Nume")
        self.structure_view.heading("nume", text="Cale element")
        self.structure_view.heading("tip", text="Tip")
        self.structure_view.heading("dimensiune", text="Dimensiune")
        self.structure_view.column("#0", width=330, anchor="w")
        self.structure_view.column("nume", width=0, anchor="w", stretch=False)
        self.structure_view.column("tip", width=110, anchor="w", stretch=False)
        self.structure_view.column("dimensiune", width=130, anchor="e", stretch=False)
        self.structure_view.tag_configure("more", foreground=ACCENT)
        self.structure_view.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(
            frame, orient="vertical", command=self.structure_view.yview,
            style="Thin.Vertical.TScrollbar"
        )
        self.structure_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.structure_view.bind(
            "<<TreeviewOpen>>", lambda _e: self._on_structure_open()
        )

    def _build_history_tab(self) -> None:
        tab = ttk.Frame(self.notebook, style="Card.TFrame", padding=16)
        self.notebook.add(tab, text="   Istoric   ")
        self.history_tab = tab

        self.history_info = tk.Label(
            tab, text="", font=FONT_UI, bg=PANEL, fg=MUTED, anchor="w"
        )
        self.history_info.pack(anchor="w", pady=(0, 8))

        frame = tk.Frame(tab, bg=BORDER, bd=0, highlightthickness=1,
                         highlightbackground=BORDER)
        frame.pack(fill="both", expand=True)
        self.history_view = ttk.Treeview(
            frame, columns=("data", "litera", "eticheta", "total", "ocupat"),
            show="headings",
        )
        self.history_view.heading("data", text="Data conectării")
        self.history_view.heading("litera", text="Literă")
        self.history_view.heading("eticheta", text="Etichetă volum")
        self.history_view.heading("total", text="Total")
        self.history_view.heading("ocupat", text="Ocupat")
        self.history_view.column("data", width=160, anchor="w")
        self.history_view.column("litera", width=70, anchor="center")
        self.history_view.column("eticheta", width=200, anchor="w")
        self.history_view.column("total", width=100, anchor="e")
        self.history_view.column("ocupat", width=100, anchor="e")
        self.history_view.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(
            frame, orient="vertical", command=self.history_view.yview,
            style="Thin.Vertical.TScrollbar"
        )
        self.history_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------
    # Detectare
    # ------------------------------------------------------------------
    def refresh_drives(self) -> None:
        """Pornește detectarea în fundal (la pornire, manual sau la eveniment)."""
        self.status_label.configure(text="Se detectează diskurile USB…")
        self.refresh_button.configure(state="disabled")
        threading.Thread(
            target=self._detect_worker, name="HddListDetector", daemon=True
        ).start()

    def _detect_worker(self) -> None:
        try:
            drives = self.detector.detect()
            for drive in drives:
                self.repository.save_detection(drive)
            self.messages.put(("detect_done", drives))
        except Exception as error:  # noqa: BLE001 - raportat în UI
            self.messages.put(("detect_error", str(error), traceback.format_exc()))

    def _apply_detection(self, drives: list[DetectedDrive]) -> None:
        self._connected = {drive.id: drive for drive in drives}
        for drive_id in list(self._scan_cancel_events):
            if drive_id not in self._connected:
                self._scan_cancel_events[drive_id].set()
        self._reload_drive_list()
        # Auto-scanare doar la prima detectare (fără scanare salvată).
        for summary in self.repository.get_drives():
            if (
                summary.id in self._connected
                and summary.last_scan is None
                and summary.id not in self._scan_cancel_events
                and summary.id not in self._pending_scan_ids
            ):
                self._enqueue_scan(summary.id, auto=True)
        self.status_label.configure(
            text=f"{len(drives)} disk USB conectat(e) · "
                 f"{len(self.repository.get_drives())} cunoscut(e) în total."
        )

    def _reload_drive_list(self) -> None:
        selection = self.drives_view.selection()
        self.drives_view.delete(*self.drives_view.get_children())
        for summary in self.repository.get_drives():
            connected = summary.id in self._connected
            letter = summary.drive_letter.rstrip("\\") or "—"
            display = f"{summary.volume_label or 'Fără etichetă'}  ({letter})"
            self.drives_view.insert(
                "",
                "end",
                iid=summary.id,
                values=(
                    display,
                    summary.model or "—",
                    format_bytes(summary.total_bytes),
                    format_bytes(summary.total_bytes - summary.used_bytes),
                    "Conectat" if connected else "Deconectat",
                ),
                tags=("connected" if connected else "disconnected",),
            )
        if selection and self.drives_view.exists(selection[0]):
            self.drives_view.selection_set(selection[0])
        elif self.drives_view.get_children():
            first = self.drives_view.get_children()[0]
            self.drives_view.selection_set(first)

    # ------------------------------------------------------------------
    # Selecție disk curent
    # ------------------------------------------------------------------
    def _on_drive_selected(self) -> None:
        selected = self.drives_view.selection()
        drive_id = selected[0] if selected else None
        self._current_drive_id = drive_id
        summaries = {
            summary.id: summary for summary in self.repository.get_drives()
        }
        summary = summaries.get(drive_id)
        self._render_details(summary)
        self._render_structure(summary)
        self._render_history(summary)
        can_scan = (
            summary is not None and summary.id in self._connected
        )
        self.scan_button.configure(state="normal" if can_scan else "disabled")
        self.rescan_button.configure(state="normal" if can_scan else "disabled")

    def _render_details(self, summary: Optional[DriveSummary]) -> None:
        if summary is None:
            self.detail_title.configure(text="Selectează un disc")
            self.detail_state.configure(text="", fg=MUTED)
            self.usage_text.configure(text="")
            self.usage_canvas.delete("all")
            for (value,) in self.detail_rows:
                value.configure(text="—")
            return

        connected = summary.id in self._connected
        letter = summary.drive_letter.rstrip("\\")
        self.detail_title.configure(
            text=f"{summary.volume_label or 'Fără etichetă'} ({letter})"
        )
        self.detail_state.configure(
            text="● Conectat acum" if connected else "○ Deconectat",
            fg=GREEN if connected else MUTED,
        )
        free = summary.total_bytes - summary.used_bytes
        percent_used = (
            summary.used_bytes / summary.total_bytes * 100
            if summary.total_bytes
            else 0
        )
        self.usage_text.configure(
            text=(
                f"{format_bytes(summary.used_bytes)} ocupat din "
                f"{format_bytes(summary.total_bytes)} · "
                f"{format_bytes(free)} liber ({percent_used:.1f}% ocupat)"
            )
        )
        self._draw_usage_bar(percent_used)
        values = (
            summary.model or "—",
            summary.serial_number or "—",
            summary.file_system or "—",
            format_bytes(summary.total_bytes),
            format_bytes(summary.used_bytes),
            format_bytes(free),
            format_dt(summary.first_seen),
            f"{format_dt(summary.last_seen)} ({_rel_time(summary.last_seen)})",
            (
                f"{format_dt(summary.last_scan)} ({_rel_time(summary.last_scan)})"
                if summary.last_scan
                else "niciodată"
            ),
        )
        for (value,), text_value in zip(self.detail_rows, values):
            value.configure(text=text_value)

    def _draw_usage_bar(self, percent_used: float) -> None:
        self._last_usage_percent = percent_used
        canvas = self.usage_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 10)
        canvas.create_rectangle(0, 0, width, 12, fill=PANEL_2, outline="")
        fill_width = int(width * min(percent_used, 100.0) / 100)
        if fill_width > 0:
            color = ACCENT if percent_used < 85 else RED
            canvas.create_rectangle(0, 0, fill_width, 12, fill=color, outline="")

    def _render_structure(self, summary: Optional[DriveSummary]) -> None:
        view = self.structure_view
        view.delete(*view.get_children())
        self._node_keys.clear()
        self._more_offsets.clear()
        self._loaded_tree_drive = summary.id if summary else None
        if summary is None:
            self.structure_info.configure(text="Selectează un disc.")
            return
        if not summary.last_scan:
            self.structure_info.configure(
                text="Nicio structură salvată. Se scansează automat la conectare, "
                     "sau apasă „Rescanează”."
                if summary.id in self._connected
                else "Nicio structură salvată. Discul nu este conectat."
            )
            return
        directories, files = self.repository.get_structure_summary(summary.id)
        self.structure_info.configure(
            text=f"Ultima scanare: {format_dt(summary.last_scan)} · "
                 f"{directories:,} foldere, {files:,} fișiere".replace(",", ".")
        )
        root_node = self.repository.get_node(summary.id, 0)
        if root_node is None:
            return
        root_id = view.insert(
            "", "end", text=root_node.name, values=("", "Volum", format_bytes(summary.total_bytes)),
            open=False,
        )
        self._load_structure_page(summary.id, root_id, 0, 0)

    def _load_structure_page(self, drive_id: str, parent_iid: str, parent_key, offset: int) -> None:
        """Încarcă o pagină de maxim PAGE_SIZE copii (lazy, la cerere)."""
        page = self.repository.get_structure_page(
            drive_id, parent_key, limit=PAGE_SIZE, offset=offset
        )
        for node in page.nodes:
            iid = self.structure_view.insert(
                parent_iid, "end",
                text=node.name,
                values=(
                    node.name,
                    "Folder" if node.is_directory else "Fișier",
                    "" if node.is_directory else format_bytes(node.size_bytes),
                ),
                open=False,
            )
            self._node_keys[iid] = node.node_key
            if node.has_children:
                # marcator: copiii se încarcă la deschidere
                self.structure_view.insert(iid, "end", text="…")
        if page.has_more:
            more_iid = self.structure_view.insert(
                parent_iid, "end",
                text=f"· · · încarcă următoarele {PAGE_SIZE} elemente · · ·",
                values=("", "", ""),
                tags=("more",),
            )
            self._more_offsets[more_iid] = (
                drive_id, parent_iid, parent_key, offset + PAGE_SIZE
            )

    def _on_structure_open(self, event=None) -> None:
        view = self.structure_view
        item = view.focus()
        if not item:
            return
        tags = view.item(item, "tags") or []
        if "more" in tags:
            data = self._more_offsets.pop(item, None)
            if data:
                view.delete(item)
                drive_id, parent_iid, parent_key, next_offset = data
                self._load_structure_page(drive_id, parent_iid, parent_key, next_offset)
            return

        children = view.get_children(item)
        # Încărcare lazy: primul copil e marcatorul „…”.
        if len(children) == 1 and view.item(children[0], "text") == "…":
            drive_id = self._loaded_tree_drive
            if not drive_id:
                return
            key = self._node_keys.get(item)
            if key is None:
                return
            view.delete(children[0])
            self._load_structure_page(drive_id, item, key, 0)

    def _render_history(self, summary: Optional[DriveSummary]) -> None:
        view = self.history_view
        view.delete(*view.get_children())
        if summary is None:
            self.history_info.configure(text="Selectează un disc.")
            return
        entries = self.repository.get_history(summary.id, limit=100)
        self.history_info.configure(
            text=f"{len(entries)} conectări înregistrate (ultimele 100)"
        )
        for index, entry in enumerate(entries):
            view.insert(
                "", "end", iid=f"h{index}",
                values=(
                    format_dt(entry.seen_at),
                    entry.drive_letter.rstrip("\\"),
                    entry.volume_label or "—",
                    format_bytes(entry.total_bytes),
                    format_bytes(entry.used_bytes),
                ),
            )

    # ------------------------------------------------------------------
    # Scanare structură
    # ------------------------------------------------------------------
    def scan_selected(self) -> None:
        drive_id = self._current_drive_id
        if not drive_id or drive_id not in self._connected:
            return
        if drive_id in self._scan_cancel_events:
            return  # deja rulează
        self._enqueue_scan(drive_id, auto=False)

    def _enqueue_scan(self, drive_id: str, auto: bool) -> None:
        if (
            drive_id in self._pending_scan_ids
            or drive_id in self._scan_cancel_events
        ):
            return
        self._pending_scan_ids.add(drive_id)
        self._scan_queue.put(drive_id)
        self.status_label.configure(
            text=("Scanare programată" if auto else "Scanare pornită")
            + f" pentru {drive_id}."
        )

    def _scan_worker(self) -> None:
        """Un singur scanner, secvențial, cu prioritate redusă."""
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
                        f"Volumul nu mai este disponibil: {connected.drive_letter if connected else drive_id}"
                    )
                session = self.repository.begin_structure_scan(drive_id)
                try:
                    result = scanner_module.scan(
                        connected.drive_letter,
                        session,
                        progress=lambda p: self.messages.put(
                            ("scan_progress", drive_id, p.directory_count, p.file_count, p.current_path)
                        ),
                        should_cancel=cancel_event.is_set,
                    )
                    session.complete()
                    self.messages.put(("scan_done", drive_id, result))
                except BaseException:
                    session.close()  # păstrează arborele vechi
                    raise
            except ScanCancelled:
                self.messages.put(("scan_cancelled", drive_id))
            except Exception as error:  # noqa: BLE001
                self.messages.put(("scan_error", drive_id, str(error)))
            finally:
                self._scan_cancel_events.pop(drive_id, None)

    # ------------------------------------------------------------------
    # Consuma mesajele threadurilor de lucru si evenimentele device
    # ------------------------------------------------------------------
    def _drain_messages(self) -> None:
        try:
            while True:
                message = self.messages.get_nowait()
                kind = message[0]
                if kind == "detect_done":
                    self._apply_detection(message[1])
                elif kind == "detect_error":
                    self.status_label.configure(
                        text=f"Eroare la detectare: {message[1]}"
                    )
                elif kind == "scan_progress":
                    drive_id, directories, files, path = message[1:5]
                    self.status_label.configure(
                        text=f"Se scanează {drive_id}… {directories:,} foldere, "
                             f"{files:,} fișiere".replace(",", ".")
                    )
                elif kind == "scan_done":
                    drive_id, result = message[1], message[2]
                    extra = (
                        f" ({result.error_count} elemente inaccesibile sărite)"
                        if result.error_count
                        else ""
                    )
                    self._after_scan(drive_id, True)
                    self.status_label.configure(
                        text=f"Scanare finalizată pentru {drive_id}.{extra}"
                    )
                elif kind == "scan_cancelled":
                    self._after_scan(message[1], False)
                elif kind == "scan_error":
                    drive_id, error = message[1], message[2]
                    self._after_scan(drive_id, False)
                    self.status_label.configure(
                        text=f"Scanarea pentru {drive_id} a eșuat: {error}. "
                             "Structura anterioară a fost păstrată."
                    )
        except queue.Empty:
            pass
        # Evenimentele de conectare/deconectare (WM_DEVICECHANGE).
        try:
            while True:
                self.notifier.events.get_nowait()
                self.status_label.configure(
                    text="Schimbare de diskuri detectată — se reîmprospătează…"
                )
                self.refresh_drives()
        except queue.Empty:
            pass
        self.after(200, self._drain_messages)

    def _after_scan(self, drive_id: str, succeeded: bool) -> None:
        if succeeded:
            self.status_label.configure(
                text=f"Scanare finalizată pentru {drive_id}."
            )
        else:
            self.status_label.configure(
                text=f"Scanare oprită pentru {drive_id}. "
                     "Arborele anterior a fost păstrat."
            )
        self._reload_drive_list()
        if self._current_drive_id == drive_id:
            summaries = {
                summary.id: summary for summary in self.repository.get_drives()
            }
            summary = summaries.get(drive_id)
            self._render_details(summary)
            self._render_structure(summary)
            self._render_history(summary)

    def _on_close(self) -> None:
        try:
            for event in self._scan_cancel_events.values():
                event.set()
            self.notifier.stop()
            self._scan_queue.put(None)
        finally:
            self.destroy()


def run_app(database_path: Optional[str] = None) -> None:
    app = HddListApp(database_path)
    app.mainloop()
