"""Absolute imports work both in a checkout and a PyInstaller archive."""

import sys
from multiprocessing import freeze_support

# Vendored Python modules are loaded from the distribution directory.
sys.dont_write_bytecode = True

from desktop.launcher import main


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
