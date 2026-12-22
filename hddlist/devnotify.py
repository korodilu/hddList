"""Monitorizarea conectarii/deconectarii diskurilor USB — event-driven, fara polling.

Ruleaza un thread cu o fereastra message-only (invizibila) care primeste
WM_DEVICECHANGE prin RegisterDeviceNotification cu GUID_DEVINTERFACE_VOLUME.
La conectare/deconectare pune un eveniment in coada; interfata il consuma.
Daca infrastructura nu e disponibila, aplicatia functioneaza in continuare
(detectare la pornire + buton manual).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import queue
import threading

WM_DEVICECHANGE = 0x0219
DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004
DBT_DEVTYP_DEVICEINTERFACE = 0x00000005
DBT_DEVICEREMOVEPENDING = 0x8003
DBT_QUERYCHANGECONFIG = 0x0017  # ignorat

GUID_DEVINTERFACE_VOLUME = "{71A27CDD-812A-11D0-BEC7-08002BE2092F}"

_HWND_MESSAGE = wt.HWND(-3)
_DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000


class DeviceNotifier:
    """Primeste evenimente de tip device arrival/remove intr-o coada."""

    def __init__(self):
        self.events: "queue.Queue[str]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._hwnd = None
        self._thread_id = None
        self._wndproc_ref = None  # tine referinta ca sa nu fie colectat callback-ul
        self._started = threading.Event()

    def start(self) -> bool:
        """Porneste monitorul. Returneaza False daca platforma nu suporta."""
        if self._thread is not None:
            return self._started.is_set()
        try:
            self._thread = threading.Thread(
                target=self._run, name="HddListDeviceMonitor", daemon=True
            )
            self._thread.start()
            self._started.wait(3.0)
            return self._started.is_set()
        except Exception:
            self._thread = None
            return False

    def stop(self) -> None:
        thread_id = self._thread_id
        if thread_id:
            ctypes.windll.user32.PostThreadMessageW(thread_id, 0x0012, 0, 0)  # WM_QUIT
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(2.0)
        self._thread = None

    # -- implementare interna ----------------------------------------------

    def _run(self) -> None:  # pragma: no cover - necesita fereastra reala
        try:
            self._run_window()
        except Exception:
            pass
        finally:
            self._started.set()

    def _run_window(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        wndproc = ctypes.WINFUNCTYPE(
            wt.LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM
        )(self._on_message)
        self._wndproc_ref = wndproc

        class_name = "HddListMonitorClass"
        wndclass = wt.WNDCLASSW()
        wndclass.style = 0
        wndclass.lpfnWndProc = wndproc
        wndclass.hInstance = kernel32.GetModuleHandleW(None)
        wndclass.lpszClassName = class_name
        if not user32.RegisterClassW(ctypes.byref(wndclass)):
            return

        # Fereastra message-only: invizibila, primeste doar mesaje directate.
        hwnd = user32.CreateWindowExW(
            0, class_name, "HddListDeviceMonitor", 0, 0, 0, 0, 0,
            _HWND_MESSAGE, None, wndclass.hInstance, None,
        )
        if not hwnd:
            user32.UnregisterClassW(class_name, wndclass.hInstance)
            return

        notification = _pack_devbroadcast_interface(GUID_DEVINTERFACE_VOLUME)
        notify_handle = user32.RegisterDeviceNotificationW(
            hwnd, notification, _DEVICE_NOTIFY_WINDOW_HANDLE
        )
        if not notify_handle:
            user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(class_name, wndclass.hInstance)
            return

        self._hwnd = hwnd
        self._started.set()

        message = wt.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

        user32.UnregisterDeviceNotification(notify_handle)
        user32.DestroyWindow(hwnd)
        user32.UnregisterClassW(class_name, wndclass.hInstance)
        self._hwnd = None

    def _on_message(self, hwnd, message, wparam, lparam):
        if message == WM_DEVICECHANGE and lparam:
            header = ctypes.cast(
                lparam, ctypes.POINTER(ctypes.c_uint32 * 3)
            ).contents
            if header[1] == DBT_DEVTYP_DEVICEINTERFACE:
                if wparam in (DBT_DEVICEARRIVAL, DBT_DEVICEREMOVECOMPLETE):
                    self.events.put(
                        "arrival" if wparam == DBT_DEVICEARRIVAL else "removal"
                    )
        return 0


def _pack_devbroadcast_interface(guid_text: str) -> bytes:
    """DEV_BROADCAST_DEVICEINTERFACE_W cu dbcc_size corect si GUID."""
    import struct
    import uuid

    guid = uuid.UUID(guid_text)
    name = "\0"  # filtrare dupa GUID; numele dispozitivului e ignorat
    name_bytes = name.encode("utf-16-le") + b"\0\0"
    size = 4 + 4 + 4 + 16 + len(name_bytes) + 2  # aliniere WCHAR
    header = struct.pack("<III", size, DBT_DEVTYP_DEVICEINTERFACE, 0)
    return header + guid.bytes_le + name_bytes + b"\0\0"
