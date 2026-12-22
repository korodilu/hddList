"""Teste pentru detectorul USB — payload fake, fără WMI real."""

import unittest

from hddlist.detector import build_drives


def volume(device_id, label, serial, fs, size, free, model, disk_serial,
           iface, pnp):
    return {
        "deviceId": device_id,
        "label": label,
        "volumeSerial": serial,
        "fileSystem": fs,
        "size": size,
        "free": free,
        "model": model,
        "diskSerial": disk_serial,
        "interfaceType": iface,
        "pnpDeviceId": pnp,
    }


INTERNAL_C = volume(
    "C:", "Windows", "8479775F", "NTFS", 508_086_448_128, 345_420_083_200,
    "PM9A1 NVMe Samsung 512GB", "3648_3330", "SCSI",
    r"SCSI\DISK&VEN_NVME&PROD_PM9A1",
)
INTERNAL_D = volume(
    "D:", "Data", "D216FFF6", "NTFS", 512_092_008_448, 165_341_229_056,
    "Micron 2300 NVMe 512GB", "0000_0001", "SCSI",
    r"SCSI\DISK&VEN_NVME&PROD_MICRON",
)
USB_F = volume(
    "F:", "SSHD 1TB", "16A19FDB", "NTFS", 1_000_202_039_296, 380_896_886_784,
    "Innostor Ext. HDD USB Device", "0000020170808", "USB",
    r"USBSTOR\DISK&VEN_INNOSTOR&PROD_EXT._HDD",
)
# Disk USB în formatare: volum fără size -> ignorat, fără eroare.
FORMATTING_USB = volume(
    "G:", "", "", "", 0, 0, "Format Disk USB", "AA11", "USB",
    r"USBSTOR\DISK&VEN_GENERIC&PROD_FLASH",
)


class BuildDrivesTests(unittest.TestCase):
    def test_internal_drives_excluded(self):
        drives = build_drives([INTERNAL_C.copy(), INTERNAL_D.copy()])
        self.assertEqual(drives, [])

    def test_usb_drive_detected_with_volume_serial_id(self):
        drives = build_drives([INTERNAL_C.copy(), USB_F.copy(), FORMATTING_USB.copy()])
        self.assertEqual(len(drives), 1)
        drive = drives[0]
        self.assertEqual(drive.drive_letter, "F:\\")
        self.assertEqual(drive.volume_label, "SSHD 1TB")
        self.assertEqual(drive.model, "Innostor Ext. HDD USB Device")
        self.assertEqual(drive.id, "volume:16A19FDB")
        self.assertEqual(drive.total_bytes, 1_000_202_039_296)
        self.assertEqual(drive.used_bytes, 1_000_202_039_296 - 380_896_886_784)

    def test_formatting_drive_ignored_without_error(self):
        drives = build_drives([FORMATTING_USB.copy()])
        self.assertEqual(drives, [])

    def test_disk_serial_fallback_id(self):
        item = USB_F.copy()
        item["volumeSerial"] = ""
        drives = build_drives([item])
        self.assertEqual(drives[0].id, "disk:0000020170808:F:")

    def test_letter_fallback_id(self):
        item = USB_F.copy()
        item["volumeSerial"] = ""
        item["diskSerial"] = ""
        drives = build_drives([item])
        self.assertEqual(drives[0].id, "letter:F:")

    def test_usb_detected_via_pnp_when_interface_differs(self):
        # Unele discuri USB raportează InterfaceType diferit; PNPDeviceID rămâne criteriu.
        item = USB_F.copy()
        item["interfaceType"] = "IDE"
        drives = build_drives([item])
        self.assertEqual(len(drives), 1)

    def test_size_as_string_is_accepted(self):
        # PowerShell 5.1 poate serializa UInt64 ca text.
        item = USB_F.copy()
        item["size"] = str(item["size"])
        item["free"] = str(item["free"])
        drives = build_drives([item])
        self.assertEqual(drives[0].total_bytes, 1_000_202_039_296)

    def test_single_object_payload(self):
        drives = build_drives(USB_F.copy())
        self.assertEqual(len(drives), 1)

    def test_empty_and_none_payload(self):
        self.assertEqual(build_drives(None), [])
        self.assertEqual(build_drives([]), [])


if __name__ == "__main__":
    unittest.main()
