"""Mini Git executable entrypoint; import public APIs from their owning modules."""

import signal
import sys

from mini_git.cli import run_repl

if __name__ == "__main__":
    try:
        try:
            run_repl()
        except KeyboardInterrupt:
            sys.stderr.write("Interrupted\n")

            raise SystemExit(128 + signal.SIGINT) from None
    except Exception:
        raise SystemExit("Internal error") from None
