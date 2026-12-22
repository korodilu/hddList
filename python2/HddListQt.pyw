"""Lansator fara consola pentru versiunea Qt: HddListQt.pyw (rulat cu pythonw)."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CORE = os.path.join(os.path.dirname(HERE), "python")  # nucleul comun (repository, detector, scanner)

sys.path.insert(0, HERE)
sys.path.insert(0, CORE)

from hddlist_qt.__main__ import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
