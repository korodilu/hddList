"""Punct de intrare: python -m hddlist [--database CALE] [--self-test]."""

from __future__ import annotations

import sys


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="hddlist",
        description="Inventarierea diskurilor USB (Python + PySide6/Qt 6).",
    )
    parser.add_argument(
        "--database",
        default=None,
        help="Cale opțională către baza SQLite (implicit: %%LOCALAPPDATA%%\\HddList\\hddlist.db).",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Rulează detectarea, afișează rezultatele, deschide UI 5s și iese.",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        from .detector import UsbDriveDetector
        from .repository import SqliteDriveRepository, default_database_path

        path = args.database or default_database_path()
        repository = SqliteDriveRepository(path)
        repository.initialize()
        drives = UsbDriveDetector().detect()
        repository.mark_disconnected_except([drive.id for drive in drives])
        for drive in drives:
            repository.save_detection(drive)
        print(f"SELF-TEST db={path}")
        print(f"SELF-TEST diskuri USB detectate: {len(drives)}")
        for drive in drives:
            print(
                f"  {drive.drive_letter} '{drive.volume_label}' model={drive.model} "
                f"total={drive.total_bytes} folosit={drive.used_bytes} id={drive.id}"
            )
        known = repository.get_drives()
        print(f"SELF-TEST diskuri cunoscute in DB: {len(known)}")
        for summary in known:
            print(
                f"  {summary.drive_letter} '{summary.volume_label}' "
                f"last_scan={'da' if summary.last_scan else 'nu'}"
            )

        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QTimer
        from .app import HddListQtApp

        app = QApplication.instance() or QApplication(sys.argv)
        app.setStyle("windows11")
        window = HddListQtApp(path)
        window.show()
        QTimer.singleShot(5000, window.close)
        QTimer.singleShot(5500, app.quit)
        app.exec()
        print("SELF-TEST OK")
        return 0

    from .app import run_app

    return run_app(args.database)


if __name__ == "__main__":
    sys.exit(main())
