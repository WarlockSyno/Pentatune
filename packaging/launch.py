"""Entry point for the frozen app.

`pentatune` opens the GUI; `pentatune cli ...` runs the CLI (on Windows that exe is windowed, so it prints
nothing there). `pentatune-cli` is the same program built as a console exe (packaging/tsmec.spec): it is
CLI only and takes the same arguments without the leading `cli` (`pentatune-cli check tune.mpt`); a bare
launch prints the CLI usage error instead of opening the GUI. The two are told apart by the name of the executable (it must start with "pentatune-cli"), so one Analysis builds both.
"""
import os
import re
import sys

CLI_EXE_NAME = "pentatune-cli"


def cli_args(argv, executable):
    """The arguments for tsmec.cli.main, or None when the GUI should start."""
    name = os.path.basename(str(executable).replace("\\", "/")).lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if re.fullmatch(re.escape(CLI_EXE_NAME) + r"( \(\d+\))?", name):   # also "pentatune-cli (1).exe" (a browser's copy)
        return list(argv[1:])
    if len(argv) > 1 and argv[1] == "cli":
        return list(argv[2:])
    return None


if __name__ == "__main__":
    args = cli_args(sys.argv, sys.executable)
    if args is not None:
        from tsmec.cli import main
        sys.exit(main(args))

    from tsmec.app.main import run

    sys.exit(run())
