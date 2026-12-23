"""Punkt startowy pliku LaserPilot.exe (używa go zbuduj_exe.py)."""
import multiprocessing
import sys

from laserpilot.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
