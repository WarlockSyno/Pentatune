"""Entry point for the frozen app: `pentatune` opens the GUI, `pentatune cli ...` runs the CLI."""
import sys

if len(sys.argv) > 1 and sys.argv[1] == "cli":
    from tsmec.cli import main
    sys.exit(main(sys.argv[2:]))

from tsmec.app.main import run

sys.exit(run())
