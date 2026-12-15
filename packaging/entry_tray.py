"""Entry of the frozen `mento-tray` (no console window): the panel icon, which
runs the `mento` program next to it (tray.cli_command)."""

import sys

from mento.tray import main

if __name__ == "__main__":
    sys.exit(main())
