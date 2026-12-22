"""Conversie intre tick-uri .NET (folosite de versiunea C# in SQLite) si datetime Python.

Un tick .NET = 100 ns, masurati de la 0001-01-01 00:00:00 UTC.
Versiunea C# stocheaza toate datele in acest format; pastram compatibilitatea
exacta cu baza de date existenta.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

_NET_EPOCH = datetime(1, 1, 1, tzinfo=timezone.utc)
_NET_EPOCH_DELTA_TICKS = 621_355_968_000_000_000  # 0001-01-01 -> 1970-01-01, in tick-uri .NET


def utcnow_ticks() -> int:
    """Tick-uri .NET pentru momentul curent (UTC)."""
    return time.time_ns() // 100 + _NET_EPOCH_DELTA_TICKS


def datetime_to_ticks(value: datetime) -> int:
    """datetime (ideal UTC) -> tick-uri .NET. Calcul exact, fara float."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = value - _NET_EPOCH
    seconds = delta.days * 86_400 + delta.seconds
    microseconds = seconds * 1_000_000 + delta.microseconds
    return microseconds * 10


def ticks_to_datetime(ticks: int) -> datetime:
    """Tick-uri .NET -> datetime UTC (timezone-aware)."""
    microseconds = (ticks - _NET_EPOCH_DELTA_TICKS) // 10
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=microseconds)
