"""Entry of the frozen `mento-tray` (no console window): the panel icon, which
runs the `mento` program next to it (tray.cli_command)."""

import multiprocessing
import sys

from mento.tray import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # see entry_cli.py
    sys.exit(main())
