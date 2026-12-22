"""Scanarea structurii de fisiere — iterativa, cu prioritate redusa.

Echivalentul lui FileSystemScanner din C#:
- parcurgere iterativa (stack, fara recursie);
- ocoleste reparse points (junction-uri, symlink-uri) — nu urmareste niciodata;
- elementele inaccesibile sunt sarite si numarate ca erori (maxim 50 pastrate);
- anulare cooperativa prin callback (ex. la deconectarea discului).
"""

from __future__ import annotations

import os
from typing import Callable, Optional

from .models import ScanCancelled, ScanProgress, ScanResult, ScannedNode

try:  # Windows only
    import ctypes

    _kernel32 = ctypes.windll.kernel32
except Exception:  # pragma: no cover - non-Windows
    _kernel32 = None

MAX_STORED_ERRORS = 50
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
REPORT_INTERVAL = 250
THREAD_PRIORITY_BELOW_NORMAL = -1


def _is_reparse_point(entry_stat: os.stat_result) -> bool:
    attributes = getattr(entry_stat, "st_file_attributes", 0)
    return bool(attributes & FILE_ATTRIBUTE_REPARSE_POINT)


def lower_thread_priority() -> None:
    """Marcheaza threadul curent cu prioritate redusa (doar Windows)."""
    if _kernel32 is not None:
        try:
            thread = -2  # GetCurrentThread() pseudo-handle
            _kernel32.SetThreadPriority(thread, THREAD_PRIORITY_BELOW_NORMAL)
        except Exception:
            pass


def scan(
    root_path: str,
    session,
    progress: Optional[Callable[[ScanProgress], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> ScanResult:
    """Scaneaza `root_path` si scrie nodurile in `session`.

    Ridica ScanCancelled daca `should_cancel()` devine True; apelantul inchide
    sesiunea fara complete(), pastrand arborele anterior.
    """
    if not root_path or not root_path.strip():
        raise ValueError("Calea radacina este vida.")
    if should_cancel and should_cancel():
        raise ScanCancelled()

    root = os.path.normpath(root_path)
    if not os.path.isdir(root):
        raise FileNotFoundError(f"Volumul nu este disponibil: {root_path}")

    root_name = os.path.basename(root) or root
    session.add_node(ScannedNode(0, None, root_name, True, None))

    pending = [(root, 0)]
    next_key = 0
    directory_count = 1
    file_count = 0
    error_count = 0
    errors: list[str] = []
    processed_since_report = 0

    def add_error(path: str, message: str) -> None:
        nonlocal error_count
        error_count += 1
        if len(errors) < MAX_STORED_ERRORS:
            errors.append(f"{path}: {message}")

    while pending:
        if should_cancel and should_cancel():
            raise ScanCancelled()

        directory, parent_key = pending.pop()
        try:
            iterator = os.scandir(directory)
        except OSError as error:
            add_error(directory, str(error))
            continue

        with iterator:
            try:
                entries = list(iterator)
            except OSError as error:
                add_error(directory, str(error))
                continue

        for entry in entries:
            if should_cancel and should_cancel():
                raise ScanCancelled()

            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError as error:
                add_error(entry.path, str(error))
                continue

            if _is_reparse_point(entry_stat):
                continue

            next_key += 1
            is_dir = False
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError as error:
                add_error(entry.path, str(error))

            if is_dir:
                session.add_node(
                    ScannedNode(next_key, parent_key, entry.name, True, None)
                )
                pending.append((entry.path, next_key))
                directory_count += 1
            else:
                size = None
                try:
                    size = entry.stat(follow_symlinks=False).st_size
                except OSError as error:
                    add_error(entry.path, str(error))
                session.add_node(
                    ScannedNode(next_key, parent_key, entry.name, False, size)
                )
                file_count += 1

            processed_since_report += 1
            if progress and processed_since_report >= REPORT_INTERVAL:
                progress(ScanProgress(directory_count, file_count, directory))
                processed_since_report = 0

    if progress:
        progress(ScanProgress(directory_count, file_count, root_path))
    return ScanResult(directory_count, file_count, error_count, errors)
