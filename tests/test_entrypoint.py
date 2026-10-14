"""Executable failure policy and reusable REPL I/O boundaries."""

import io
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from cli import run_repl

ROOT = Path(__file__).resolve().parents[1]


class Entrypoint(unittest.TestCase):
    def test_prompt_write_flush_and_error_write_propagate_identity(self):
        failure = OSError("secret stream failure")

        class Broken(io.StringIO):
            def write(self, value):
                raise failure

        class FlushBroken(io.StringIO):
            def flush(self):
                raise failure

        for source, out, err in (
            ("EXIT\n", Broken(), io.StringIO()),
            ("EXIT\n", FlushBroken(), io.StringIO()),
            ("unknown\n", io.StringIO(), Broken()),
        ):
            with self.subTest(source=source, output=type(out).__name__):
                with self.assertRaises(OSError) as caught:
                    run_repl(stdin=io.StringIO(source), stdout=out, stderr=err)
                self.assertIs(caught.exception, failure)

    def test_constructor_interrupt_propagates_identity(self):
        failure = KeyboardInterrupt()
        with patch("cli.Repository", side_effect=failure):
            with self.assertRaises(KeyboardInterrupt) as caught:
                run_repl(stdin=io.StringIO(""), stdout=io.StringIO())
        self.assertIs(caught.exception, failure)

    def test_interrupt_diagnostic_failure_is_sanitized(self):
        setup = """import cli, runpy, sys
class BrokenOnce:
    failed = False
    def write(self, value):
        if not self.failed:
            self.failed = True
            raise OSError("secret diagnostic fault")
        return sys.__stderr__.write(value)
    def flush(self):
        return sys.__stderr__.flush()
cli.run_repl = lambda: (_ for _ in ()).throw(KeyboardInterrupt())
"""
        for stderr_setup, status, diagnostic in (
            ("", 130, "Interrupted\n"),
            ("sys.stderr = BrokenOnce()\n", 1, "Internal error\n"),
        ):
            with self.subTest(stderr_setup=stderr_setup):
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        setup
                        + stderr_setup
                        + 'runpy.run_path("main.py", run_name="__main__")',
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(
                    (proc.returncode, proc.stdout, proc.stderr),
                    (status, "", diagnostic),
                )
                self.assertNotIn("secret", proc.stderr)
                self.assertNotIn("Traceback", proc.stderr)

    def test_entrypoint_internal_failures_are_sanitized(self):
        cases = (
            'cli.Repository = lambda: (_ for _ in ()).throw(RuntimeError("secret"))',
            'cli.execute_command = lambda *a: (_ for _ in ()).throw(RuntimeError("secret"))',
            'cli.format_result = lambda *a: (_ for _ in ()).throw(RuntimeError("secret"))',
            'class Broken(io.StringIO):\n failed = False\n def flush(self):\n  if not self.failed:\n   self.failed = True\n   raise OSError("secret")\n  return super().flush()\nsys.stdout = Broken()',
            'class Broken(io.StringIO):\n def write(self, value):\n  if value != "mini-git> ": raise OSError("secret")\n  return super().write(value)\nsys.stdout = Broken()',
            'class Broken(io.StringIO):\n def write(self, value): raise OSError("secret")\nsys.stderr = Broken()',
        )
        for setup in cases:
            script = (
                'import cli, io, runpy, sys\nsys.stdin = io.StringIO("INIT A\\nunknown\\n")\n'
                + setup
                + "\nrunpy.run_path("
                + repr(str(ROOT / "main.py"))
                + ', run_name="__main__")'
            )
            with self.subTest(setup=setup):
                proc = subprocess.run(
                    [sys.executable, "-c", script],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 1)
                # A broken stderr cannot display diagnostics, but must not leak details.
                self.assertIn(proc.stderr, ("Internal error\n", "", "\n"))
                self.assertNotIn("secret", proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
