"""Interfata HddList — ttkbootstrap (tema "bootstrap-light"), layout ca versiunea C#.

Design (identic cu aplicatia C# originala, rafinat cu ttkbootstrap):
- stanga: butoane „Detecteaza" / „Actualizeaza structura", carduri pentru
  discurile cunoscute (titlu, model, liber/total, bara verde, stare);
- dreapta: titlu disc + model, randuri de detalii, bara „Ocupat" cu procent,
  sumar Total/Liber/Ocupat, sectiunea „Structura fisiere" (arbore lazy,
  pagini de 500) si „Istoricul conectarilor";
- bara de stare jos.

ttkbootstrap este pur Python peste ttk/Tkinter: nu adauga binare native,
deci nu introduce risc nou pentru Smart App Control.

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

try:
    import ttkbootstrap as ttb
except ImportError:  # pragma: no cover
    raise SystemExit(
        "Dependenta lipsa: ttkbootstrap. Instaleaza cu:\n"
        "    python -m pip install ttkbootstrap"
    )

from . import scanner as scanner_module
from .detector import UsbDriveDetector
from .devnotify import DeviceNotifier
from .models import DetectedDrive, DriveSummary, ScanCancelled
from .repository import SqliteDriveRepository, default_database_path
from .scanner import lower_thread_priority

PAGE_SIZE = 500
THEME = "bootstrap-light"
FONT = "Segoe UI"
FONT_UI = (FONT, 10)
FONT_SMALL = (FONT, 9)
FONT_TITLE = (FONT, 18, "bold")
FONT_SECTION = (FONT, 11, "bold")

# sabloane 16x16 pentru chevron-urile arborelui (X = pixel colorat)
_CHEVRON_RIGHT = (
    "................",
    "................",
    "................",
    "................",
    ".....XX.........",
    ".....XXX........",
    "......XXX.......",
    ".......XXX......",
    ".......XXX......",
    "......XXX.......",
    ".....XXX........",
    ".....XX.........",
    "................",
    "................",
    "................",
    "................",
)
_CHEVRON_DOWN = (
    "................",
    "................",
    "................",
    "................",
    "................",
    "................",
    "..XX......XX....",
    "..XXX....XXX....",
    "...XXX..XXX.....",
    "....XXXXXX......",
    ".....XXXX.......",
    "......XX........",
    "................",
    "................",
    "................",
    "................",
)


def _pattern_image(pattern: tuple[str, ...], color: str) -> tk.PhotoImage:
    """Construiește un PhotoImage transparent dintr-un sablon de caractere."""
    size = len(pattern)
    image = tk.PhotoImage(width=size, height=size)
    for y, row in enumerate(pattern):
        x = 0
        while x < size:
            if row[x] == "X":
                start = x
                while x < size and row[x] == "X":
                    x += 1
                image.put(color, (start, y, x, y + 1))
            else:
                x += 1
    return image


from .formatting import format_bytes, format_dt, rel_time as _rel_time


class HddListApp(ttb.Window):
    def __init__(self, database_path: Optional[str] = None):
        super().__init__(
            title="hddList — diskuri USB",
            themename=THEME,
            minsize=(1180, 720),
            high_dpi=True,
        )
        self.geometry("1320x860")

        # Window expune deja instanta Style a aplicatiei prin proprietatea .style
        colors = self.style.colors
        # paleta derivata din tema (coerenta cu ttkbootstrap)
        self.C_BG = colors.light       # fundal fereastra (gri deschis)
        self.C_CARD = colors.bg        # carduri / panouri (alb)
        self.C_BORDER = colors.border
        self.C_TEXT = colors.fg
        self.C_MUTED = colors.secondary
        self.C_ACCENT = colors.primary
        self.C_GREEN = colors.success
        # tonuri proprii pentru sidebar si carduri (contrast mai bun ca tema)
        self.C_SIDEBAR = "#E9EBEE"
        self.C_CARD_BORDER = "#D8DBE0"
        self.C_CARD_SELECTED_BG = "#F2F6FF"
        self.C_CARD_HOVER_BORDER = "#B9C6E8"
        self.configure(bg=self.C_BG)

        # barele de progres folosesc bootstyle-urile temei (fill-ul e o
        # imagine recolorata in ttkbootstrap 2.x, nu optiunea background)
        self.style.configure(
            "Treeview", rowheight=30, font=FONT_UI, borderwidth=0
        )
        self.style.map(
            "Treeview",
            background=[("selected", colors.primary)],
            foreground=[("selected", "#ffffff")],
        )
        self.style.configure(
            "Treeview.Heading", font=(FONT, 9, "bold"), padding=(8, 6)
        )

        # indicator nativ inlocuit cu chevron-uri imagine pe rand (Tk 8.6 nu
        # permite stari open/closed pe elemente imagine)
        self._img_chevron_right = _pattern_image(_CHEVRON_RIGHT, self.C_MUTED)
        self._img_chevron_down = _pattern_image(_CHEVRON_DOWN, self.C_MUTED)
        self._img_spacer = tk.PhotoImage(width=16, height=16)
        self.style.layout(
            "Treeview.Item",
            [("Treeitem.padding", {
                "sticky": "nswe",
                "children": [
                    ("Treeitem.image", {"side": "left", "sticky": ""}),
                    ("Treeitem.text", {"sticky": "nswe"}),
                ],
            })],
        )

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

        self._build_ui()

        self.notifier.start()
        threading.Thread(
            target=self._scan_worker, name="HddListScanner", daemon=True
        ).start()
        self.after(150, self._drain_messages)
        self.after(100, self.refresh_drives)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # Construcție UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        body = tk.Frame(self, bg=self.C_BG, padx=16, pady=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        self._build_sidebar(body)
        self._build_main_pane(body)
        self._build_status_bar()

    # --- bara stângă ------------------------------------------------------

    def _build_sidebar(self, parent) -> None:
        sidebar = tk.Frame(parent, bg=self.C_SIDEBAR, width=300)
        sidebar.grid(row=0, column=0, sticky="nsw", padx=(0, 16))
        sidebar.grid_propagate(False)
        sidebar.rowconfigure(2, weight=1)

        buttons = tk.Frame(sidebar, bg=self.C_SIDEBAR)
        buttons.grid(row=0, column=0, sticky="ew", padx=14, pady=(14, 0))
        self.detect_button = ttb.Button(
            buttons, text="Detectează", bootstyle="primary",
            command=self.refresh_drives,
        )
        self.detect_button.pack(fill="x")
        self.scan_button = ttb.Button(
            buttons, text="Actualizează structura", bootstyle="secondary-outline",
            command=self.scan_selected,
        )
        self.scan_button.pack(fill="x", pady=(6, 0))
        self.scan_button.state(["disabled"])
        ttb.ToolTip(
            self.detect_button,
            text="Detectează discurile USB conectate acum și actualizează istoricul.",
        )
        ttb.ToolTip(
            self.scan_button,
            text="Rescanează structura discului selectat (manual, în fundal).",
        )

        tk.Label(
            sidebar, text="DISCURI USB CUNOSCUTE", font=(FONT, 9, "bold"),
            bg=self.C_SIDEBAR, fg=self.C_MUTED,
        ).grid(row=1, column=0, sticky="w", padx=16, pady=(18, 10))

        # zonă de carduri, derulabilă (canvas propriu, probat)
        canvas_frame = tk.Frame(sidebar, bg=self.C_SIDEBAR)
        canvas_frame.grid(row=2, column=0, sticky="nsew")
        self.cards_canvas = tk.Canvas(
            canvas_frame, bg=self.C_SIDEBAR, highlightthickness=0, bd=0
        )
        self.cards_scroll = ttb.Scrollbar(
            canvas_frame, orient="vertical", command=self.cards_canvas.yview,
            bootstyle="light-round",
        )
        self.cards_canvas.configure(yscrollcommand=self.cards_scroll.set)
        self.cards_inner = tk.Frame(self.cards_canvas, bg=self.C_SIDEBAR, padx=14)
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
        self.cards_canvas.bind(
            "<MouseWheel>",
            lambda e: self.cards_canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"),
        )
        self.cards_inner.bind(
            "<Enter>",
            lambda _e: self.cards_inner.bind_all(
                "<MouseWheel>",
                lambda e: self.cards_canvas.yview_scroll(
                    -1 if e.delta > 0 else 1, "units"
                ),
            ),
        )
        self.cards_inner.bind(
            "<Leave>", lambda _e: self.unbind_all("<MouseWheel>")
        )
        self.cards_canvas.pack(side="left", fill="both", expand=True)
        self.cards_scroll.pack(side="right", fill="y")

    # --- panoul principal (dreapta) ----------------------------------------

    def _build_main_pane(self, parent) -> None:
        pane = tk.Frame(parent, bg=self.C_CARD, highlightthickness=1,
                        highlightbackground=self.C_BORDER)
        pane.grid(row=0, column=1, sticky="nsew")
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(5, weight=3)  # structura primeste mai mult spatiu
        pane.rowconfigure(7, weight=2)  # istoricul se extinde si el

        # rand 0 — antet disc
        header = tk.Frame(pane, bg=self.C_CARD)
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 0))
        self.detail_title = tk.Label(
            header, text="Selectează un disc", font=FONT_TITLE,
            bg=self.C_CARD, fg=self.C_TEXT,
        )
        self.detail_title.pack(anchor="w")
        self.detail_subtitle = tk.Label(
            header, text="", font=FONT_UI, bg=self.C_CARD, fg=self.C_MUTED
        )
        self.detail_subtitle.pack(anchor="w")

        # rand 1 — perechi de detalii
        details = tk.Frame(pane, bg=self.C_CARD)
        details.grid(row=1, column=0, sticky="ew", padx=24, pady=(16, 0))
        self.detail_pair_values: list[tk.Label] = []
        labels = (
            "Literă", "Etichetă", "Fișier sistem", "Serial disk",
            "Prima detectare", "Ultima detectare", "Ultima scanare",
        )
        for index, label in enumerate(labels):
            row, column = divmod(index, 2)
            cell = tk.Frame(details, bg=self.C_CARD)
            cell.grid(row=row, column=column, sticky="w", padx=(0, 28), pady=3)
            tk.Label(
                cell, text=f"{label}: ", font=(FONT, 10, "bold"),
                bg=self.C_CARD, fg=self.C_TEXT,
            ).pack(side="left")
            value = tk.Label(
                cell, text="—", font=FONT_UI, bg=self.C_CARD, fg=self.C_TEXT
            )
            value.pack(side="left")
            self.detail_pair_values.append(value)

        # rand 2 — bara „Ocupat"
        bar_row = tk.Frame(pane, bg=self.C_CARD)
        bar_row.grid(row=2, column=0, sticky="ew", padx=24, pady=(18, 4))
        bar_row.columnconfigure(1, weight=1)
        tk.Label(
            bar_row, text="Ocupat", font=(FONT, 10, "bold"),
            bg=self.C_CARD, fg=self.C_TEXT,
        ).grid(row=0, column=0, sticky="w")
        self.occupancy_bar = ttb.Progressbar(
            bar_row, bootstyle="success",
            maximum=100, value=0, mode="determinate",
        )
        self.occupancy_bar.grid(row=0, column=1, sticky="ew", padx=(12, 12))
        self.occupancy_percent = tk.Label(
            bar_row, text="—", font=(FONT, 10, "bold"),
            bg=self.C_CARD, fg=self.C_TEXT,
        )
        self.occupancy_percent.grid(row=0, column=2, sticky="e")

        # rand 3 — sumar Total / Liber / Ocupat
        summary = tk.Frame(pane, bg=self.C_CARD)
        summary.grid(row=3, column=0, sticky="ew", padx=24)
        self.summary_total = self._summary_value(summary, "Total")
        self.summary_free = self._summary_value(summary, "Liber")
        self.summary_used = self._summary_value(summary, "Ocupat")

        # rand 4 — separator
        ttb.Separator(pane, orient="horizontal").grid(
            row=4, column=0, sticky="ew", padx=24, pady=(16, 0)
        )

        # rand 5 — sectiunea Structura fisierelor (se extinde)
        structure = tk.Frame(pane, bg=self.C_CARD)
        structure.grid(row=5, column=0, sticky="nsew", padx=24, pady=(8, 12))
        structure.columnconfigure(0, weight=1)
        structure.rowconfigure(2, weight=1)

        header_s = tk.Frame(structure, bg=self.C_CARD)
        header_s.grid(row=0, column=0, sticky="ew")
        tk.Label(
            header_s, text="Structură fișiere", font=FONT_SECTION,
            bg=self.C_CARD, fg=self.C_TEXT,
        ).pack(side="left")
        self.rescan_button = ttb.Button(
            header_s, text="Actualizează structura", bootstyle="secondary-outline",
            command=self.scan_selected,
        )
        self.rescan_button.pack(side="right")
        self.rescan_button.state(["disabled"])

        self.structure_info = tk.Label(
            structure,
            text="Extinde directoarele pentru încărcare la cerere, "
                 "în pagini de 500 de elemente.",
            font=FONT_SMALL, bg=self.C_CARD, fg=self.C_MUTED, anchor="w",
        )
        self.structure_info.grid(row=1, column=0, sticky="ew", pady=(4, 8))

        tree_frame = tk.Frame(structure, bg=self.C_BORDER, highlightthickness=1,
                              highlightbackground=self.C_BORDER)
        tree_frame.grid(row=2, column=0, sticky="nsew")
        self.structure_view = ttb.Treeview(
            tree_frame, columns=("tip", "dimensiune"), show="tree headings",
            selectmode="browse", height=7,
        )
        self.structure_view.heading("#0", text="Nume", anchor="w")
        self.structure_view.heading("tip", text="Tip", anchor="w")
        self.structure_view.heading("dimensiune", text="Dimensiune", anchor="e")
        self.structure_view.column("#0", width=460, anchor="w", stretch=True)
        self.structure_view.column("tip", width=120, anchor="w", stretch=True)
        self.structure_view.column("dimensiune", width=140, anchor="e", stretch=True)
        self.structure_view.tag_configure("more", foreground=self.C_ACCENT)
        self.structure_view.pack(side="left", fill="both", expand=True)
        scroll = ttb.Scrollbar(
            tree_frame, orient="vertical", command=self.structure_view.yview,
            bootstyle="light-round",
        )
        self.structure_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.structure_view.bind(
            "<<TreeviewOpen>>", lambda _e: self._on_structure_open()
        )
        self.structure_view.bind(
            "<<TreeviewClose>>", lambda _e: self._on_structure_close()
        )
        self.structure_view.bind(
            "<Button-1>", self._on_structure_click
        )

        # rand 6 — separator
        ttb.Separator(pane, orient="horizontal").grid(
            row=6, column=0, sticky="ew", padx=24
        )

        # rand 7 — sectiunea Istoric (se extinde, cu scrollbar)
        history = tk.Frame(pane, bg=self.C_CARD)
        history.grid(row=7, column=0, sticky="nsew", padx=24, pady=(4, 16))
        history.columnconfigure(0, weight=1)
        history.rowconfigure(1, weight=1)
        header_h = tk.Frame(history, bg=self.C_CARD)
        header_h.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tk.Label(
            header_h, text="Istoricul conectărilor", font=FONT_SECTION,
            bg=self.C_CARD, fg=self.C_TEXT,
        ).pack(side="left")
        self.history_info = tk.Label(
            header_h, text="", font=FONT_SMALL, bg=self.C_CARD, fg=self.C_MUTED
        )
        self.history_info.pack(side="right")

        history_frame = tk.Frame(history, bg=self.C_BORDER, highlightthickness=1,
                                 highlightbackground=self.C_BORDER)
        history_frame.grid(row=1, column=0, sticky="nsew")
        self.history_view = ttb.Treeview(
            history_frame, columns=("data", "litera", "eticheta", "total", "liber"),
            show="headings", height=5,
        )
        for column, text, width, anchor in (
            ("data", "Data", 150, "w"),
            ("litera", "Literă", 70, "center"),
            ("eticheta", "Etichetă", 240, "w"),
            ("total", "Total", 120, "e"),
            ("liber", "Liber", 120, "e"),
        ):
            self.history_view.heading(column, text=text, anchor=anchor)
            self.history_view.column(column, width=width, anchor=anchor, stretch=True)
        self.history_view.pack(side="left", fill="both", expand=True)
        history_scroll = ttb.Scrollbar(
            history_frame, orient="vertical", command=self.history_view.yview,
            bootstyle="light-round",
        )
        self.history_view.configure(yscrollcommand=history_scroll.set)
        history_scroll.pack(side="right", fill="y")

    def _summary_value(self, parent, label) -> tk.Label:
        cell = tk.Frame(parent, bg=self.C_CARD)
        cell.pack(side="left", padx=(0, 40))
        tk.Label(
            cell, text=f"{label}: ", font=(FONT, 10, "bold"),
            bg=self.C_CARD, fg=self.C_TEXT,
        ).pack(side="left")
        value = tk.Label(cell, text="—", font=FONT_UI, bg=self.C_CARD, fg=self.C_TEXT)
        value.pack(side="left")
        return value

    def _build_status_bar(self) -> None:
        status = tk.Frame(self, bg=self.C_CARD, highlightthickness=1,
                          highlightbackground=self.C_BORDER)
        status.pack(fill="x", side="bottom")
        self.status_label = tk.Label(
            status, text="Se pornește detectarea…", font=FONT_SMALL,
            bg=self.C_CARD, fg=self.C_MUTED, anchor="w", padx=14, pady=6
        )
        self.status_label.pack(fill="x")

    # ------------------------------------------------------------------
    # Carduri de diskuri (stânga)
    # ------------------------------------------------------------------
    def _render_drive_cards(self) -> None:
        for widget in self.cards_inner.winfo_children():
            widget.destroy()
        self._cards.clear()

        summaries = self.repository.get_drives()
        if not summaries:
            tk.Label(
                self.cards_inner,
                text="Niciun disc cunoscut încă.\nApasă „Detectează” cu un disc USB conectat.",
                font=FONT_UI, bg=self.C_SIDEBAR, fg=self.C_MUTED, justify="left",
            ).pack(anchor="w", pady=8)
            return

        for summary in summaries:
            self._make_drive_card(self.cards_inner, summary)

        if self._current_drive_id in self._cards:
            self._select_card(self._current_drive_id, refresh=False)
        elif summaries:
            self._select_card(summaries[0].id)

    def _bind_card_tree(self, widget, drive_id: str) -> None:
        """Leagă click + hover de card și de toți descendenții lui."""
        widget.bind("<Button-1>", lambda _e, i=drive_id: self._select_card(i))
        widget.bind(
            "<Enter>",
            lambda _e, i=drive_id: self._hover_card(i, True),
        )
        widget.bind(
            "<Leave>",
            lambda _e, i=drive_id: self._hover_card(i, False),
        )
        for child in widget.winfo_children():
            self._bind_card_tree(child, drive_id)

    def _hover_card(self, drive_id: str, entered: bool) -> None:
        card = self._cards.get(drive_id)
        if card is None or drive_id == self._current_drive_id:
            return
        if not entered:
            # Leave pe un copil nu inseamna ca pointerul a parasit cardul:
            # verificam daca inca e deasupra cardului sau a unui descendent.
            x, y = card.winfo_pointerxy()
            inside = card.winfo_containing(x, y)
            widget = inside
            while widget is not None:
                if widget == card:
                    return
                widget = widget.master
        card.configure(
            highlightbackground=(
                self.C_CARD_HOVER_BORDER if entered else self.C_CARD_BORDER
            )
        )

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
            parent, bg=self.C_CARD, highlightthickness=1,
            highlightbackground=self.C_CARD_BORDER,
        )
        card.pack(fill="x", pady=(0, 10))
        self._cards[summary.id] = card

        top = tk.Frame(card, bg=self.C_CARD)
        top.pack(fill="x", padx=14, pady=(12, 0))
        tk.Label(
            top, text=f"{letter} — {summary.volume_label or 'Fără etichetă'}",
            font=(FONT, 11, "bold"), bg=self.C_CARD, fg=self.C_TEXT,
        ).pack(side="left")
        badge = tk.Label(
            top,
            text="Conectat" if connected else "Deconectat",
            font=(FONT, 9, "bold"),
            bg=self.C_CARD,
            fg=self.C_GREEN if connected else self.C_MUTED,
        )
        badge.pack(side="right")

        tk.Label(
            card, text=summary.model or "—", font=FONT_SMALL,
            bg=self.C_CARD, fg=self.C_MUTED, anchor="w",
        ).pack(fill="x", padx=14, pady=(2, 0))

        free_label = tk.Label(
            card,
            text=f"Liber: {format_bytes(free)} din {format_bytes(summary.total_bytes)}",
            font=FONT_SMALL, bg=self.C_CARD, fg=self.C_MUTED, anchor="w",
        )
        free_label.pack(fill="x", padx=14, pady=(6, 0))

        bar = ttb.Progressbar(
            card, bootstyle="success-thin",
            maximum=100, value=percent_used, mode="determinate",
        )
        bar.pack(fill="x", padx=14, pady=(8, 12))

        self._bind_card_tree(card, summary.id)

    def _select_card(self, drive_id: str, refresh: bool = True) -> None:
        if drive_id not in self._cards:
            return
        self._current_drive_id = drive_id
        for card_id, card in self._cards.items():
            if card_id == drive_id:
                card.configure(
                    highlightthickness=1,
                    highlightbackground=self.C_ACCENT,
                    bg=self.C_CARD_SELECTED_BG,
                )
                self._recolor_card_children(card, self.C_CARD_SELECTED_BG)
            else:
                card.configure(
                    highlightthickness=1,
                    highlightbackground=self.C_CARD_BORDER,
                    bg=self.C_CARD,
                )
                self._recolor_card_children(card, self.C_CARD)
        if refresh:
            self._on_drive_selected()

    def _recolor_card_children(self, widget, bg: str) -> None:
        """Actualizează fundalul etichetelor din card la selecție."""
        for child in widget.winfo_children():
            if isinstance(child, tk.Label) or isinstance(child, tk.Frame):
                try:
                    child.configure(bg=bg)
                except tk.TclError:
                    pass
            self._recolor_card_children(child, bg)

    # ------------------------------------------------------------------
    # Detectare
    # ------------------------------------------------------------------
    def refresh_drives(self) -> None:
        """Pornește detectarea în fundal (la pornire, manual sau la eveniment)."""
        self.status_label.configure(text="Se detectează discurile USB…")
        self.detect_button.state(["disabled"])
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
        for button in (self.scan_button, self.rescan_button):
            button.state(["!disabled"] if can_scan else ["disabled"])

    def _render_details(self, summary: Optional[DriveSummary]) -> None:
        if summary is None:
            self.detail_title.configure(text="Selectează un disc")
            self.detail_subtitle.configure(text="")
            for value in self.detail_pair_values:
                value.configure(text="—")
            self.occupancy_percent.configure(text="—")
            self.occupancy_bar.configure(value=0)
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
        self.occupancy_bar.configure(value=percent_used)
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
            "", "end", text=root_node.name,
            values=("Volum", format_bytes(summary.total_bytes)),
            image=self._img_chevron_right,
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
                image=(
                    self._img_chevron_right
                    if node.has_children
                    else self._img_spacer
                ),
                open=False,
            )
            self._node_keys[iid] = node.node_key
            if node.has_children:
                # marcator: copiii se încarcă la deschidere
                self.structure_view.insert(
                    iid, "end", text="…", image=self._img_spacer
                )
        if page.has_more:
            more_iid = self.structure_view.insert(
                parent_iid, "end",
                text=f"· · · încarcă următoarele {PAGE_SIZE} elemente · · ·",
                values=("", ""),
                tags=("more",),
                image=self._img_spacer,
            )
            self._more_offsets[more_iid] = (
                drive_id, parent_iid, parent_key, offset + PAGE_SIZE
            )

    def _set_chevron(self, item: str, is_open: bool) -> None:
        """Comută chevron-ul unui rand de tip director."""
        if not item or not self.structure_view.exists(item):
            return
        tags = self.structure_view.item(item, "tags") or []
        if "more" in tags:
            return
        children = self.structure_view.get_children(item)
        if not children:
            return  # fisier: fara chevron
        self.structure_view.item(
            item,
            image=self._img_chevron_down if is_open else self._img_chevron_right,
        )

    def _on_structure_close(self, event=None) -> None:
        self._set_chevron(self.structure_view.focus(), is_open=False)

    def _on_structure_click(self, event) -> Optional[str]:
        """Click pe zona chevron-ului comută expandarea (ca în explorerele moderne)."""
        view = self.structure_view
        item = view.identify_row(event.y)
        if not item:
            return None
        bbox = view.bbox(item, "#0")
        if not bbox:
            return None
        # zona din stanga textului = chevron-ul
        if event.x > bbox[0] + 26:
            return None
        if not view.get_children(item):
            return None  # fisier
        is_open = bool(view.item(item, "open"))
        view.focus(item)
        view.selection_set(item)
        view.item(item, open=not is_open)
        # toggle-ul programatic nu genereaza singur evenimentele virtuale;
        # le emitem explicit ca sa ruleze incarcarea lazy si comutarea chevron-ului
        view.event_generate(
            "<<TreeviewClose>>" if is_open else "<<TreeviewOpen>>"
        )
        return "break"

    def _on_structure_open(self, event=None) -> None:
        view = self.structure_view
        item = view.focus()
        if not item:
            return
        self._set_chevron(item, is_open=True)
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
                    self.detect_button.state(["!disabled"])
                    self._apply_detection(message[1])
                elif kind == "detect_error":
                    self.detect_button.state(["!disabled"])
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
    app = HddListApp(database_path)
    app.mainloop()
