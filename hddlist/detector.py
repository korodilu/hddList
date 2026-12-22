"""Detectia diskurilor USB — aceeasi strategie ca versiunea C#:

volum (Win32_LogicalDisk) -> partiție (Win32_LogicalDiskToPartition)
-> disc fizic (Win32_DiskDrive) -> filtrare USB.

Filtrarea USB foloseste TREI semnale (oricare pozitiv e de ajuns):
  1. BusType din storage stack (Get-Disk) — cel mai fiabil; prinde si
     enclosures USB-SATA care se raporteaza ca "SCSI Disk Device";
  2. InterfaceType == "USB" (Win32_DiskDrive);
  3. "USB" in PNPDeviceID (ex. USBSTOR\...).

Interogarea WMI/CIM ruleaza prin PowerShell (built-in Windows, zero dependente).
Diskurile interne (C:, D:) si volumele neformatate (fara Size) sunt excluse
natural, fara sa intrerupa detectarea celorlalte.
"""

from __future__ import annotations

import base64
import json
import subprocess
from typing import Callable, Optional

from .models import DetectedDrive

# Scriptul este doar ASCII: numele de volume (pot contine diacritice) circula
# prin JSON cu [Console]::OutputEncoding = UTF8.
_QUERY = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = New-Object System.Collections.Generic.List[object]
# BusType din storage stack: 'USB' pentru discuri pe USB, 'NVMe'/'SATA' etc.
# pentru interne. Unele enclosures USB-SATA raporteaza discul ca SCSI la WMI,
# dar Get-Disk il clasifica corect.
$busByNumber = @{}
try {
    Get-Disk -ErrorAction Stop | ForEach-Object {
        $busByNumber[$_.Number] = [string]$_.BusType
    }
} catch { $busByNumber = @{} }
Get-CimInstance -ClassName Win32_LogicalDisk | ForEach-Object {
    $v = $_
    try { $parts = @($v | Get-CimAssociatedInstance -Association Win32_LogicalDiskToPartition -ErrorAction Stop) } catch { $parts = @() }
    foreach ($p in $parts) {
        try { $disks = @($p | Get-CimAssociatedInstance -Association Win32_DiskDriveToDiskPartition -ErrorAction Stop) } catch { $disks = @() }
        foreach ($d in $disks) {
            $out.Add([pscustomobject]@{
                deviceId = [string]$v.DeviceID
                label = [string]$v.VolumeName
                volumeSerial = [string]$v.VolumeSerialNumber
                fileSystem = [string]$v.FileSystem
                size = $v.Size
                free = $v.FreeSpace
                model = [string]$d.Model
                diskSerial = [string]$d.SerialNumber
                interfaceType = [string]$d.InterfaceType
                pnpDeviceId = [string]$d.PNPDeviceID
                busType = [string]$busByNumber[$d.Index]
            })
        }
    }
}
$out | ConvertTo-Json -Compress -Depth 3
"""


def _to_int(value) -> int:
    """PowerShell poate serializa UInt64 ca numar sau ca text; normalizam aici."""
    if value is None:
        return 0
    try:
        return int(str(value).strip())
    except ValueError:
        return 0


def _clean(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _valid_serial(value) -> str:
    """Serial curatat; valorile invalide (goale sau doar zerouri/separatori)
    sunt tratate ca lipsa. Multe enclosures USB-SATA nu forward-eaza serialul
    real al discului si raporteaza siruri de zerouri — folosite ca identitate,
    ar grupa gresit discuri fizice diferite."""
    text = _clean(value)
    if not text:
        return ""
    core = text.replace("_", "").replace(".", "").replace("-", "").replace(" ", "")
    if not core or set(core) <= {"0"}:
        return ""
    return text


def _is_usb(interface_type: str, pnp_device_id: str, bus_type: str = "") -> bool:
    """USB daca ORICARE semnal o confirma (BusType e cel mai fiabil)."""
    if bus_type.strip().upper() == "USB":
        return True
    return interface_type.upper() == "USB" or "USB" in pnp_device_id.upper()


def build_drives(items) -> list[DetectedDrive]:
    """Construieste lista de diskuri USB din payload-ul JSON al interogarii CIM.

    Identificator stabil, cu fallback (ca in versiunea C#):
      1. volume:<serial volum>            — supravietuieste schimbarii literei
      2. disk:<serial disc>:<litera>      — cand volumul nu are serial
      3. letter:<litera>                  — ultim fallback
    """
    if items is None:
        return []
    if isinstance(items, dict):
        items = [items]

    drives: dict[str, DetectedDrive] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        volume_id = _clean(item.get("deviceId"))
        total_bytes = _to_int(item.get("size"))
        if not volume_id or total_bytes <= 0:
            # Volum neformatat / fara size (ex. disk in formatare) -> ignorat.
            continue

        interface_type = _clean(item.get("interfaceType"))
        pnp_device_id = _clean(item.get("pnpDeviceId"))
        bus_type = _clean(item.get("busType"))
        if not _is_usb(interface_type, pnp_device_id, bus_type):
            continue

        volume_serial = _valid_serial(item.get("volumeSerial"))
        disk_serial = _valid_serial(item.get("diskSerial"))
        free_bytes = max(0, min(_to_int(item.get("free")), total_bytes))
        drive_letter = volume_id if volume_id.endswith("\\") else volume_id + "\\"

        if volume_serial:
            drive_id = f"volume:{volume_serial}"
        elif disk_serial:
            drive_id = f"disk:{disk_serial}:{volume_id}"
        else:
            drive_id = f"letter:{volume_id}"

        model = _clean(item.get("model"))
        if disk_serial:
            physical_id = f"disk:{disk_serial}"
        elif model:
            physical_id = f"model:{model}"
        else:
            physical_id = f"letter:{volume_id}"
        drives[drive_id] = DetectedDrive(
            id=drive_id,
            drive_letter=drive_letter,
            volume_label=_clean(item.get("label")),
            model=model,
            serial_number=disk_serial,
            file_system=_clean(item.get("fileSystem")),
            total_bytes=total_bytes,
            used_bytes=total_bytes - free_bytes,
            physical_id=physical_id,
        )

    return [drives[key] for key in sorted(drives, key=lambda k: drives[k].drive_letter)]


def _run_powershell(script: str) -> str:
    """Ruleaza scriptul prin -EncodedCommand (base64 UTF-16LE).

    Alternativele `-File` (politica de executare) si `-Command -` (stdin rup
    scriptblock-urile multi-linie) nu sunt fiabile; EncodedCommand e echivalent
    cu -Command si nu depinde de nicio politica de securitate.
    """
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=30,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Interogarea CIM a esuat (cod {completed.returncode}): {detail}")
    return completed.stdout.decode("utf-8", errors="replace")


class UsbDriveDetector:
    """Detector USB. `runner` este injectabil pentru teste."""

    def __init__(self, runner: Optional[Callable[[str], str]] = None):
        self._runner = runner or _run_powershell

    def detect(self) -> list[DetectedDrive]:
        output = self._runner(_QUERY)
        return build_drives(json.loads(output) if output.strip() else None)
