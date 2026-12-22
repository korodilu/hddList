"""Modele de date (echivalentele record-urilor C# din HddList.Core.Models)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(frozen=True)
class DetectedDrive:
    """Un disk USB detectat acum, cu volum montat."""

    id: str
    drive_letter: str
    volume_label: str
    model: str
    serial_number: str
    file_system: str
    total_bytes: int
    used_bytes: int
    physical_id: str = ""


@dataclass(frozen=True)
class DriveSummary:
    """Un disk cunoscut din baza de date (conectat sau nu)."""

    id: str
    model: str
    serial_number: str
    drive_letter: str
    volume_label: str
    file_system: str
    total_bytes: int
    used_bytes: int
    first_seen: datetime
    last_seen: datetime
    last_scan: Optional[datetime] = None
    custom_name: str = ""
    notes: str = ""
    physical_id: str = ""
    connected: bool = False

    @property
    def display_name(self) -> str:
        """Numele afișat: cel personalizat de utilizator, altfel eticheta volumului."""
        return self.custom_name or self.volume_label

    @property
    def physical_label(self) -> str:
        """Eticheta discului fizic (model + serial scurt), pentru grupare."""
        serial = self.serial_number.strip().rstrip(".")
        short = serial[-12:] if len(serial) > 12 else serial
        base = self.model or "Disc necunoscut"
        return f"{base} (SN …{short})" if short else base


@dataclass(frozen=True)
class SearchHit:
    """Un rezultat de căutare în structurile salvate."""

    drive_id: str
    node_key: int
    parent_key: Optional[int]
    name: str
    is_directory: bool
    size_bytes: Optional[int]
    path: str = ""


@dataclass(frozen=True)
class DriveHistoryEntry:
    drive_id: str
    seen_at: datetime
    drive_letter: str
    volume_label: str
    total_bytes: int
    used_bytes: int


@dataclass(frozen=True)
class FileNode:
    node_key: int
    parent_key: Optional[int]
    name: str
    is_directory: bool
    size_bytes: Optional[int]
    has_children: bool = False


@dataclass(frozen=True)
class ScannedNode:
    key: int
    parent_key: Optional[int]
    name: str
    is_directory: bool
    size_bytes: Optional[int]


@dataclass(frozen=True)
class StructurePage:
    nodes: list[FileNode]
    has_more: bool


@dataclass(frozen=True)
class ScanProgress:
    directory_count: int
    file_count: int
    current_path: str


@dataclass(frozen=True)
class ScanResult:
    directory_count: int
    file_count: int
    error_count: int
    errors: list[str] = field(default_factory=list)


class ScanCancelled(Exception):
    """Ridicata cand scanarea este anulata (ex. la deconectarea discului)."""
