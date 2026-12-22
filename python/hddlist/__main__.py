"""Punct de intrare: python -m hddlist [--database CALE] [--self-test]."""

from __future__ import annotations

import argparse
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="hddlist",
        description="Inventarierea diskurilor USB (Python/Tkinter).",
    )
    parser.add_argument(
        "--database",
        default=None,
        help="Cale opțională către baza de date SQLite (implicit: %%LOCALAPPDATA%%\\HddList\\hddlist.db).",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Rulează detectarea, salvează rezultatele, deschide UI 4s și iese (cod 0).",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        from .detector import UsbDriveDetector
        from .repository import SqliteDriveRepository, default_database_path

        path = args.database or default_database_path()
        repository = SqliteDriveRepository(path)
        repository.initialize()
        drives = UsbDriveDetector().detect()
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

        from .app import HddListApp

        app = HddListApp(path)
        app.after(4000, app._on_close)
        app.mainloop()
        print("SELF-TEST OK")
        return 0

    from .app import run_app

    run_app(args.database)
    return 0


if __name__ == "__main__":
    sys.exit(main())
