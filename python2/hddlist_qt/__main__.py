"""Punct de intrare Qt: python -m hddlist_qt [--database CALE] [--self-test]."""

from __future__ import annotations

import os
import sys

# nucleul comun din ../python (repository, detector, scanner, formatting)
_HERE = os.path.dirname(os.path.abspath(__file__))
_CORE = os.path.join(os.path.dirname(os.path.dirname(_HERE)), "python")
for _path in (_HERE, os.path.dirname(_HERE), _CORE):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="hddlist_qt")
    parser.add_argument("--database", default=None)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        from hddlist.detector import UsbDriveDetector
        from hddlist.repository import SqliteDriveRepository, default_database_path

        path = args.database or default_database_path()
        repository = SqliteDriveRepository(path)
        repository.initialize()
        drives = UsbDriveDetector().detect()
        for drive in drives:
            repository.save_detection(drive)
        print(f"SELF-TEST-QT db={path}")
        print(f"SELF-TEST-QT diskuri USB detectate: {len(drives)}")
        for drive in drives:
            print(
                f"  {drive.drive_letter} '{drive.volume_label}' model={drive.model} "
                f"total={drive.total_bytes} folosit={drive.used_bytes} id={drive.id}"
            )

        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QTimer
        from hddlist_qt.app import HddListQtApp

        app = QApplication.instance() or QApplication(sys.argv)
        app.setStyle("windows11")
        window = HddListQtApp(path)
        window.show()
        QTimer.singleShot(5000, window.close)
        QTimer.singleShot(5500, app.quit)
        app.exec()
        print("SELF-TEST-QT OK")
        return 0

    from hddlist_qt.app import run_app

    return run_app(args.database)


if __name__ == "__main__":
    sys.exit(main())
