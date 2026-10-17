"""Executable failure policy and reusable REPL I/O boundaries."""

import io
import subprocess
import sys
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

from mini_git.cli import run_repl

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
        with patch("mini_git.cli.Repository", side_effect=failure):
            with self.assertRaises(KeyboardInterrupt) as caught:
                run_repl(stdin=io.StringIO(""), stdout=io.StringIO())
        self.assertIs(caught.exception, failure)

    def test_interrupt_diagnostic_failure_is_sanitized(self):
        setup = """import runpy, sys
from mini_git import cli
class BrokenOnce:
    failed = False
    def write(self, value):
        if not self.failed:
            self.failed = True
            raise OSError("secret diagnostic fault")
        return sys.__stderr__.write(value)
    def flush(self):
        return sys.__stderr__.flush()
def interrupt():
    raise KeyboardInterrupt()

cli.run_repl = interrupt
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
            dedent("""
                def fail_constructor():
                    raise RuntimeError("secret")

                cli.Repository = fail_constructor
            """),
            dedent("""
                def fail_execution(*args):
                    raise RuntimeError("secret")

                cli.execute_command = fail_execution
            """),
            dedent("""
                def fail_formatting(*args):
                    raise RuntimeError("secret")

                cli.format_result = fail_formatting
            """),
            dedent("""
                class Broken(io.StringIO):
                    failed = False

                    def flush(self):
                        if not self.failed:
                            self.failed = True
                            raise OSError("secret")
                        return super().flush()

                sys.stdout = Broken()
            """),
            dedent("""
                class Broken(io.StringIO):
                    def write(self, value):
                        if value != "mini-git> ":
                            raise OSError("secret")
                        return super().write(value)

                sys.stdout = Broken()
            """),
            dedent("""
                class Broken(io.StringIO):
                    def write(self, value):
                        raise OSError("secret")

                sys.stderr = Broken()
            """),
        )
        for setup in cases:
            script = dedent(
                r"""
                from mini_git import cli
                import io
                import runpy
                import sys

                sys.stdin = io.StringIO("INIT A\nunknown\n")
                """
            )
            script += setup
            script += (
                f"\nrunpy.run_path({str(ROOT / 'main.py')!r}, run_name='__main__')"
            )
            with self.subTest(setup=setup):
                proc = subprocess.run(
                    [sys.executable, "-c", script],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 1)

                self.assertIn(proc.stderr, ("Internal error\n", "", "\n"))
                self.assertNotIn("secret", proc.stdout + proc.stderr)
                self.assertNotIn("Traceback", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
