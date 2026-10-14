"""Mini Git executable entrypoint; import public APIs from their owning modules."""

import signal
import sys

from cli import run_repl

if __name__ == "__main__":
    try:
        try:
            run_repl()
        except KeyboardInterrupt:
            sys.stderr.write("Interrupted\n")
            # 셸은 신호로 중단된 상태를 128 + 신호 번호로 표시합니다.
            raise SystemExit(128 + signal.SIGINT) from None
    except Exception:
        raise SystemExit("Internal error") from None
