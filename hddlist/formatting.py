"""Helper-e de formatare partajate de ambele interfete (Tkinter si Qt)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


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


def rel_time(value: Optional[datetime]) -> str:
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
