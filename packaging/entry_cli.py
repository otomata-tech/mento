"""Entry of the frozen `mento` command (PyInstaller builds, see mento.spec).

The package starts its background processes as `sys.executable -m mento.recorder`
`-m mento.live` or `-m mento.dictate` (control.spawn_detached). In a frozen app sys.executable is
this program, so those calls land here and run the module's main().
"""

import importlib
import multiprocessing
import sys

BACKGROUND = ("mento.recorder", "mento.live", "mento.dictate")


def run():
    if len(sys.argv) > 2 and sys.argv[1] == "-m":
        module = sys.argv[2]
        if module not in BACKGROUND:
            print(f"mento: no module {module}", file=sys.stderr)
            return 2
        sys.argv = [module, *sys.argv[3:]]
        return importlib.import_module(module).main()
    from mento.cli import main
    return main()


if __name__ == "__main__":
    # Libraries (huggingface_hub, tqdm) start multiprocessing helpers, which a frozen
    # program receives as `-c "from multiprocessing… import main"`
    multiprocessing.freeze_support()
    sys.exit(run())
