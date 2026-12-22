"""Interfata Tkinter pentru HddList — tema light, layout ca versiunea C# ( imbunatatit ).

Design (identic cu aplicatia C# originala, rafinat):
- stanga: butoane „Detecteaza" / „Actualizeaza structura", carduri pentru
  discurile cunoscute (titlu, model, liber/total, bara verde, stare);
- dreapta: titlu disc + model, randuri de detalii, bara „Ocupat" cu procent,
  sumar Total/Liber/Ocupat, sectiunea „Structura fisiere" (arbore lazy,
  pagini de 500) si „Istoricul conectarilor";
- bara de stare jos.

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
# Paleta (extrasa din captura versiunii C#: alb pe gri deschis, verde #06B025)
# ---------------------------------------------------------------------------
BG = "#F3F3F3"          # fundal fereastra (gri deschis)
CARD = "#FFFFFF"        # carduri si panouri
BORDER = "#D0D0D0"      # borduri
TRACK = "#E6E6E6"       # pista barelor de progres
TEXT = "#1A1A1A"
MUTED = "#6E6E6E"
ACCENT = "#2563EB"      # albastru butoane / selectie
ACCENT_SOFT = "#EAF1FE" # selectie rânduri
GREEN = "#06B025"       # verde bare de progres (ca in C#)
GREEN_SOFT = "#0C9B2F"
FONT = "Segoe UI"
FONT_UI = (FONT, 10)
FONT_SMALL = (FONT, 9)
FONT_TITLE = (FONT, 18, "bold")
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
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} PB"


def format_dt(value: Optional[datetime]) -> str:
    if value is None:
        return "—"
    local = value.astimezone()
    return local.strftime("%d.%m.%Y %H:%M")


def _rel_time(value: Optional[datetime]) -> str:
    if value is None:
        return "—"
    delta = datetime.now(timezone.utc) - value
    seconds = max(0, int(delta.total_seconds()))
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
        self.title("hddList — diskuri USB")
        self.configure(bg=BG)
        self.geometry("1240x780")
        self.minsize(1000, 640)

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
        self._cards: dict[str, tk.Frame] = {}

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

        style.configure(
            "Accent.TButton", background=ACCENT, foreground="#ffffff",
            borderwidth=0, focusthickness=0, padding=(10, 7), font=FONT_UI
        )
        style.map(
            "Accent.TButton",
            background=[("active", "#1D4ED8"), ("disabled", "#C3C9D4")],
            foreground=[("disabled", "#ffffff")],
        )
        style.configure(
            "Ghost.TButton", background=CARD, foreground=TEXT,
            borderwidth=1, focusthickness=0, padding=(10, 7), font=FONT_UI
        )
        style.map(
            "Ghost.TButton",
            background=[("active", "#F6F8FD"), ("disabled", "#F1F2F4")],
            foreground=[("disabled", "#A2A9B3")],
        )

        style.configure(
            "Treeview", background=CARD, fieldbackground=CARD,
            foreground=TEXT, borderwidth=0, rowheight=30, font=FONT_UI
        )
        style.map(
            "Treeview",
            background=[("selected", ACCENT_SOFT)],
            foreground=[("selected", TEXT)],
        )
        style.configure(
            "Treeview.Heading", background=BG, foreground=MUTED,
            borderwidth=0, padding=(8, 6), font=(FONT, 9, "bold")
        )
        style.map(
            "Treeview.Heading",
            background=[("active", "#E4E7EC")],
            foreground=[("active", TEXT)],
        )
        style.configure(
            "Thin.Vertical.TScrollbar", background="#C9CDD5", troughcolor=CARD,
            borderwidth=0, arrowsize=11, gripcount=0
        )

    # ------------------------------------------------------------------
    # Construcție UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        body = ttk.Frame(self, style="TFrame", padding=(16, 12, 16, 8))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self._build_sidebar(body)
        self._build_main_pane(body)
        self._build_status_bar()

    # --- bara stângă ------------------------------------------------------

    def _build_sidebar(self, parent) -> None:
        sidebar = tk.Frame(parent, bg=BG)
        sidebar.grid(row=0, column=0, sticky="nsw", padx=(0, 16))

        buttons = tk.Frame(sidebar, bg=BG)
        buttons.pack(fill="x")
        self.detect_button = ttk.Button(
            buttons, text="Detectează", style="Accent.TButton",
            command=self.refresh_drives,
        )
        self.detect_button.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.scan_button = ttk.Button(
            buttons, text="Actualizează structura", style="Ghost.TButton",
            command=self.scan_selected, state="disabled",
        )
        self.scan_button.pack(side="left", fill="x", expand=True)

        tk.Label(
            sidebar, text="Discuri USB cunoscute", font=FONT_SECTION,
            bg=BG, fg=TEXT,
        ).pack(anchor="w", pady=(16, 8))

        # zonă de carduri, derulabilă
        canvas_frame = tk.Frame(sidebar, bg=BG)
        canvas_frame.pack(fill="both", expand=True)
        self.cards_canvas = tk.Canvas(
            canvas_frame, bg=BG, highlightthickness=0, bd=0
        )
        self.cards_scroll = ttk.Scrollbar(
            canvas_frame, orient="vertical", command=self.cards_canvas.yview,
            style="Thin.Vertical.TScrollbar"
        )
        self.cards_canvas.configure(yscrollcommand=self.cards_scroll.set)
        self.cards_inner = tk.Frame(self.cards_canvas, bg=BG)
        self.cards_window = self.cards_canvas.create_window(
            (0, 0), window=self.cards_inner, anchor="nw"
        )
        self.cards_inner.bind(
            "<Configure>",
            lambda _e: self.cards_canvas.configure(
                scrollregion=self.cards_canvas.bbox("all")
            ),
        )
        self.cards_canvas.bind(
            "<Configure>",
            lambda e: self.cards_canvas.itemconfigure(
                self.cards_window, width=e.width
            ),
        )
        self._bind_wheel(self.cards_canvas, self.cards_inner)
        self.cards_canvas.pack(side="left", fill="both", expand=True)
        self.cards_scroll.pack(side="right", fill="y")

    def _bind_wheel(self, widget, *targets) -> None:
        def on_wheel(event):
            delta = -1 if event.delta > 0 else 1
            widget.yview_scroll(delta, "units")

        for target in targets:
            target.bind("<MouseWheel>", on_wheel)
            target.bind("<Enter>", lambda _e, t=target: t.bind_all("<MouseWheel>", on_wheel))
            target.bind("<Leave>", lambda _e: self.unbind_all("<MouseWheel>"))

    # --- panoul principal (dreapta) ----------------------------------------

    def _build_main_pane(self, parent) -> None:
        pane = tk.Frame(parent, bg=CARD, highlightthickness=1,
                        highlightbackground=BORDER)
        pane.grid(row=0, column=1, sticky="nsew")
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(5, weight=1)  # sectiunea structura se extinde

        # rand 0 — antet disc
        header = tk.Frame(pane, bg=CARD)
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 0))
        self.detail_title = tk.Label(
            header, text="Selectează un disc", font=FONT_TITLE, bg=CARD, fg=TEXT
        )
        self.detail_title.pack(anchor="w")
        self.detail_subtitle = tk.Label(
            header, text="", font=FONT_SUBTITLE, bg=CARD, fg=MUTED
        )
        self.detail_subtitle.pack(anchor="w")

        # rand 1 — perechi de detalii
        details = tk.Frame(pane, bg=CARD)
        details.grid(row=1, column=0, sticky="ew", padx=24, pady=(16, 0))
        self.detail_pair_labels: list[tk.Label] = []
        self.detail_pair_values: list[tk.Label] = []
        labels = (
            "Literă", "Etichetă", "Fișier sistem", "Serial disk",
            "Prima detectare", "Ultima detectare", "Ultima scanare",
        )
        for index, label in enumerate(labels):
            row, column = divmod(index, 4)
            cell = tk.Frame(details, bg=CARD)
            cell.grid(row=row, column=column, sticky="w", padx=(0, 28), pady=3)
            pair = tk.Label(
                cell, text=f"{label}: ", font=(FONT, 10, "bold"), bg=CARD, fg=TEXT
            )
            pair.pack(side="left")
            value = tk.Label(cell, text="—", font=FONT_UI, bg=CARD, fg=TEXT)
            value.pack(side="left")
            self.detail_pair_labels.append(pair)
            self.detail_pair_values.append(value)

        # rand 2 — bara „Ocupat"
        bar_row = tk.Frame(pane, bg=CARD)
        bar_row.grid(row=2, column=0, sticky="ew", padx=24, pady=(18, 4))
        bar_row.columnconfigure(1, weight=1)
        tk.Label(
            bar_row, text="Ocupat", font=(FONT, 10, "bold"), bg=CARD, fg=TEXT
        ).grid(row=0, column=0, sticky="w")
        self.occupancy_canvas = tk.Canvas(
            bar_row, height=14, bg=CARD, bd=0, highlightthickness=0
        )
        self.occupancy_canvas.grid(row=0, column=1, sticky="ew", padx=(12, 12))
        self.occupancy_percent = tk.Label(
            bar_row, text="—", font=(FONT, 10, "bold"), bg=CARD, fg=TEXT
        )
        self.occupancy_percent.grid(row=0, column=2, sticky="e")
        self._occupancy_percent_value = 0.0
        self.occupancy_canvas.bind(
            "<Configure>",
            lambda _e: self._draw_occupancy(self._occupancy_percent_value),
        )

        # rand 3 — sumar Total / Liber / Ocupat
        summary = tk.Frame(pane, bg=CARD)
        summary.grid(row=3, column=0, sticky="ew", padx=24)
        self.summary_total = self._summary_value(summary, "Total")
        self.summary_free = self._summary_value(summary, "Liber")
        self.summary_used = self._summary_value(summary, "Ocupat")

        # rand 4 — separator
        tk.Frame(pane, bg=BORDER, height=1).grid(
            row=4, column=0, sticky="ew", padx=24, pady=(16, 0)
        )

        # rand 5 — sectiunea Structura fisierelor (se extinde)
        structure = tk.Frame(pane, bg=CARD)
        structure.grid(row=5, column=0, sticky="nsew", padx=24, pady=(8, 12))
        structure.columnconfigure(0, weight=1)
        structure.rowconfigure(3, weight=1)

        header_s = tk.Frame(structure, bg=CARD)
        header_s.grid(row=0, column=0, sticky="ew")
        tk.Label(
            header_s, text="Structură fișiere", font=FONT_SECTION,
            bg=CARD, fg=TEXT,
        ).pack(side="left")
        self.rescan_button = ttk.Button(
            header_s, text="Actualizează structura", style="Ghost.TButton",
            command=self.scan_selected,
        )
        self.rescan_button.pack(side="right")

        self.structure_info = tk.Label(
            structure,
            text="Extinde directoarele pentru încărcare la cerere, "
                 "în pagini de 500 de elemente.",
            font=FONT_SMALL, bg=CARD, fg=MUTED, anchor="w",
        )
        self.structure_info.grid(row=1, column=0, sticky="ew", pady=(4, 8))

        tree_frame = tk.Frame(structure, bg=BORDER, highlightthickness=1,
                              highlightbackground=BORDER)
        tree_frame.grid(row=3, column=0, sticky="nsew")
        self.structure_view = ttk.Treeview(
            tree_frame, columns=("tip", "dimensiune"), show="tree headings",
            selectmode="browse",
        )
        self.structure_view.heading("#0", text="Nume")
        self.structure_view.heading("tip", text="Tip")
        self.structure_view.heading("dimensiune", text="Dimensiune")
        self.structure_view.column("#0", width=460, anchor="w")
        self.structure_view.column("tip", width=120, anchor="w", stretch=False)
        self.structure_view.column("dimensiune", width=140, anchor="e", stretch=False)
        self.structure_view.tag_configure("more", foreground=ACCENT)
        self.structure_view.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(
            tree_frame, orient="vertical", command=self.structure_view.yview,
            style="Thin.Vertical.TScrollbar"
        )
        self.structure_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.structure_view.bind(
            "<<TreeviewOpen>>", lambda _e: self._on_structure_open()
        )

        # rand 6 — separator
        tk.Frame(pane, bg=BORDER, height=1).grid(
            row=6, column=0, sticky="ew", padx=24, pady=(0, 0)
        )

        # rand 7 — sectiunea Istoric
        history = tk.Frame(pane, bg=CARD)
        history.grid(row=7, column=0, sticky="ew", padx=24, pady=(4, 16))
        history.columnconfigure(0, weight=1)
        header_h = tk.Frame(history, bg=CARD)
        header_h.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tk.Label(
            header_h, text="Istoricul conectărilor", font=FONT_SECTION,
            bg=CARD, fg=TEXT,
        ).pack(side="left")
        self.history_info = tk.Label(
            header_h, text="", font=FONT_SMALL, bg=CARD, fg=MUTED
        )
        self.history_info.pack(side="right")

        history_frame = tk.Frame(history, bg=BORDER, highlightthickness=1,
                                 highlightbackground=BORDER)
        history_frame.grid(row=1, column=0, sticky="ew")
        self.history_view = ttk.Treeview(
            history_frame, columns=("data", "litera", "eticheta", "total", "liber"),
            show="headings", height=6,
        )
        for column, text, width, anchor in (
            ("data", "Data", 150, "w"),
            ("litera", "Literă", 70, "center"),
            ("eticheta", "Etichetă", 240, "w"),
            ("total", "Total", 120, "e"),
            ("liber", "Liber", 120, "e"),
        ):
            self.history_view.heading(column, text=text)
            self.history_view.column(column, width=width, anchor=anchor)
        self.history_view.pack(side="left", fill="both", expand=True)

    def _summary_value(self, parent, label) -> tk.Label:
        cell = tk.Frame(parent, bg=CARD)
        cell.pack(side="left", padx=(0, 40))
        tk.Label(
            cell, text=f"{label}: ", font=(FONT, 10, "bold"), bg=CARD, fg=TEXT
        ).pack(side="left")
        value = tk.Label(cell, text="—", font=FONT_UI, bg=CARD, fg=TEXT)
        value.pack(side="left")
        return value

    def _build_status_bar(self) -> None:
        status = tk.Frame(self, bg=CARD, highlightthickness=1,
                          highlightbackground=BORDER)
        status.pack(fill="x", side="bottom")
        self.status_label = tk.Label(
            status, text="Se pornește detectarea…", font=FONT_SMALL,
            bg=CARD, fg=MUTED, anchor="w", padx=14, pady=6
        )
        self.status_label.pack(fill="x")

    # ------------------------------------------------------------------
    # Carduri de diskuri (stânga)
    # ------------------------------------------------------------------
    def _render_drive_cards(self) -> None:
        for card in list(self._cards.values()):
            card.destroy()
        self._cards.clear()
        for widget in self.cards_inner.winfo_children():
            widget.destroy()

        summaries = self.repository.get_drives()
        if not summaries:
            tk.Label(
                self.cards_inner,
                text="Niciun disc cunoscut încă.\nApasă „Detectează” cu un disc USB conectat.",
                font=FONT_UI, bg=BG, fg=MUTED, justify="left",
            ).pack(anchor="w", pady=8)
            return

        for summary in summaries:
            self._make_drive_card(self.cards_inner, summary)

        if self._current_drive_id in self._cards:
            self._select_card(self._current_drive_id, refresh=False)
        elif summaries:
            self._select_card(summaries[0].id)

    def _make_drive_card(self, parent, summary: DriveSummary) -> None:
        connected = summary.id in self._connected
        letter = summary.drive_letter.rstrip("\\")
        free = summary.total_bytes - summary.used_bytes
        percent_used = (
            summary.used_bytes / summary.total_bytes * 100
            if summary.total_bytes
            else 0
        )

        card = tk.Frame(
            parent, bg=CARD, highlightthickness=1, highlightbackground=BORDER
        )
        card.pack(fill="x", pady=(0, 10), ipadx=2, ipady=1)
        self._cards[summary.id] = card

        top = tk.Frame(card, bg=CARD)
        top.pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(
            top, text=f"{letter} — {summary.volume_label or 'Fără etichetă'}",
            font=(FONT, 11, "bold"), bg=CARD, fg=TEXT,
        ).pack(side="left")
        badge = tk.Label(
            top,
            text="Conectat" if connected else "Deconectat",
            font=(FONT, 9, "bold"),
            bg=CARD,
            fg=GREEN if connected else MUTED,
        )
        badge.pack(side="right")

        tk.Label(
            card, text=summary.model or "—", font=FONT_UI,
            bg=CARD, fg=MUTED, anchor="w",
        ).pack(fill="x", padx=14)

        free_label = tk.Label(
            card,
            text=f"Liber: {format_bytes(free)} din {format_bytes(summary.total_bytes)}",
            font=FONT_SMALL, bg=CARD, fg=MUTED, anchor="w",
        )
        free_label.pack(fill="x", padx=14, pady=(2, 0))

        bar = tk.Canvas(card, height=6, bg=CARD, bd=0, highlightthickness=0)
        bar.pack(fill="x", padx=14, pady=(6, 12))
        bar.bind(
            "<Configure>",
            lambda e, p=percent_used, c=bar: self._draw_bar(c, p, 6),
        )

        for widget in (card, top, badge, free_label):
            widget.bind("<Button-1>", lambda _e, i=summary.id: self._select_card(i))

    def _select_card(self, drive_id: str, refresh: bool = True) -> None:
        if drive_id not in self._cards:
            return
        self._current_drive_id = drive_id
        for card_id, card in self._cards.items():
            if card_id == drive_id:
                card.configure(
                    highlightthickness=2, highlightbackground=ACCENT
                )
            else:
                card.configure(highlightthickness=1, highlightbackground=BORDER)
        if refresh:
            self._on_drive_selected()

    # ------------------------------------------------------------------
    # Detectare
    # ------------------------------------------------------------------
    def refresh_drives(self) -> None:
        """Pornește detectarea în fundal (la pornire, manual sau la eveniment)."""
        self.status_label.configure(text="Se detectează discurile USB…")
        self.detect_button.configure(state="disabled")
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
        self._render_drive_cards()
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
            text=f"{len(drives)} discuri USB conectate. "
                 "Datele au fost actualizate."
        )

    # ------------------------------------------------------------------
    # Selecție disk curent
    # ------------------------------------------------------------------
    def _on_drive_selected(self) -> None:
        drive_id = self._current_drive_id
        summaries = {summary.id: summary for summary in self.repository.get_drives()}
        summary = summaries.get(drive_id)
        self._render_details(summary)
        self._render_structure(summary)
        self._render_history(summary)
        can_scan = summary is not None and summary.id in self._connected
        self.scan_button.configure(state="normal" if can_scan else "disabled")
        self.rescan_button.configure(state="normal" if can_scan else "disabled")

    def _render_details(self, summary: Optional[DriveSummary]) -> None:
        if summary is None:
            self.detail_title.configure(text="Selectează un disc")
            self.detail_subtitle.configure(text="")
            for value in self.detail_pair_values:
                value.configure(text="—")
            self.occupancy_percent.configure(text="—")
            self._draw_occupancy(0)
            self.summary_total.configure(text="—")
            self.summary_free.configure(text="—")
            self.summary_used.configure(text="—")
            return

        letter = summary.drive_letter.rstrip("\\")
        self.detail_title.configure(
            text=f"{letter} — {summary.volume_label or 'Fără etichetă'}"
        )
        self.detail_subtitle.configure(text=summary.model or "—")

        free = summary.total_bytes - summary.used_bytes
        percent_used = (
            summary.used_bytes / summary.total_bytes * 100
            if summary.total_bytes
            else 0
        )
        self._draw_occupancy(percent_used)
        self.occupancy_percent.configure(text=f"{percent_used:.1f} %")

        values = (
            f"{letter}\\",
            summary.volume_label or "—",
            summary.file_system or "—",
            summary.serial_number or "—",
            format_dt(summary.first_seen),
            f"{format_dt(summary.last_seen)} ({_rel_time(summary.last_seen)})",
            (
                f"{format_dt(summary.last_scan)} ({_rel_time(summary.last_scan)})"
                if summary.last_scan
                else "niciodată"
            ),
        )
        for value, text_value in zip(self.detail_pair_values, values):
            value.configure(text=text_value)

        self.summary_total.configure(text=format_bytes(summary.total_bytes))
        self.summary_free.configure(text=format_bytes(free))
        self.summary_used.configure(text=format_bytes(summary.used_bytes))

    def _draw_occupancy(self, percent_used: float) -> None:
        self._occupancy_percent_value = percent_used
        canvas = self.occupancy_canvas
        canvas.delete("all")
        width = max(canvas.winfo_width(), 10)
        canvas.create_rectangle(0, 0, width, 14, fill=TRACK, outline="")
        fill_width = int(width * min(percent_used, 100.0) / 100)
        if fill_width > 0:
            color = GREEN if percent_used < 90 else "#D97706"
            canvas.create_rectangle(0, 0, fill_width, 14, fill=color, outline="")

    @staticmethod
    def _draw_bar(canvas: tk.Canvas, percent: float, height: int) -> None:
        canvas.delete("all")
        width = max(canvas.winfo_width(), 10)
        canvas.create_rectangle(0, 0, width, height, fill=TRACK, outline="")
        fill_width = int(width * min(percent, 100.0) / 100)
        if fill_width > 0:
            canvas.create_rectangle(
                0, 0, fill_width, height, fill=GREEN, outline=""
            )

    def _render_structure(self, summary: Optional[DriveSummary]) -> None:
        view = self.structure_view
        view.delete(*view.get_children())
        self._node_keys.clear()
        self._more_offsets.clear()
        self._loaded_tree_drive = summary.id if summary else None
        if summary is None:
            self.structure_info.configure(
                text="Extinde directoarele pentru încărcare la cerere, "
                     "în pagini de 500 de elemente."
            )
            return
        if not summary.last_scan:
            self.structure_info.configure(
                text="Nicio structură salvată. Se scansează automat la conectare, "
                     "sau apasă „Actualizează structura”."
                if summary.id in self._connected
                else "Nicio structură salvată. Discul nu este conectat."
            )
            return
        directories, files = self.repository.get_structure_summary(summary.id)
        self.structure_info.configure(
            text=f"Ultima scanare: {format_dt(summary.last_scan)} · "
                 + f"{directories:,}".replace(",", ".") + " foldere, "
                 + f"{files:,}".replace(",", ".") + " fișiere"
        )
        root_node = self.repository.get_node(summary.id, 0)
        if root_node is None:
            return
        root_id = view.insert(
            "", "end", text=root_node.name, values=("Volum", format_bytes(summary.total_bytes)),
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
                values=("", ""),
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
            self.history_info.configure(text="")
            return
        entries = self.repository.get_history(summary.id, limit=100)
        self.history_info.configure(
            text=f"{len(entries)} conectări înregistrate (ultimele 100 afișate)"
        )
        for index, entry in enumerate(entries):
            view.insert(
                "", "end", iid=f"h{index}",
                values=(
                    format_dt(entry.seen_at),
                    entry.drive_letter.rstrip("\\"),
                    entry.volume_label or "—",
                    format_bytes(entry.total_bytes),
                    format_bytes(entry.total_bytes - entry.used_bytes),
                ),
            )

    # ------------------------------------------------------------------
    # Scanare structură
    # ------------------------------------------------------------------
    def scan_selected(self) -> None:
        drive_id = self._current_drive_id
        if not drive_id or drive_id not in self._connected:
            return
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
            + f" pentru {drive_id}. Structura veche rămâne până la finalizare."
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
                        f"Volumul nu mai este disponibil: "
                        f"{connected.drive_letter if connected else drive_id}"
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
                    self.detect_button.configure(state="normal")
                    self._apply_detection(message[1])
                elif kind == "detect_error":
                    self.detect_button.configure(state="normal")
                    self.status_label.configure(
                        text=f"Eroare la detectare: {message[1]}"
                    )
                elif kind == "scan_progress":
                    drive_id, directories, files, path = message[1:5]
                    self.status_label.configure(
                        text=f"Se scanează {drive_id}… "
                             + f"{directories:,}".replace(",", ".") + " foldere, "
                             + f"{files:,}".replace(",", ".") + " fișiere"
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
                        text=f"Scanare finalizată pentru {drive_id}.{extra} "
                             "Datele au fost actualizate."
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
                    text="Schimbare de discuri detectată — se reîmprospătează…"
                )
                self.refresh_drives()
        except queue.Empty:
            pass
        self.after(200, self._drain_messages)

    def _after_scan(self, drive_id: str, succeeded: bool) -> None:
        if not succeeded:
            self.status_label.configure(
                text=f"Scanare oprită pentru {drive_id}. "
                     "Arborele anterior a fost păstrat."
            )
        self._render_drive_cards()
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
    app = HddListApp()
    app.mainloop()
