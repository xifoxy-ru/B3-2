"""Mini Git executable entrypoint; import public APIs from their owning modules."""

import sys

from cli import run_repl

if __name__ == "__main__":
    sys.exit(run_repl())
