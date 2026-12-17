"""P2 CLI acceptance; deferred capability guards are partial-build checks only."""

import io
import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from unittest.mock import patch

from test_model import full

from mini_git.cli import execute_command, run_repl
from mini_git.cli_protocol import (
    Command,
    CommitResult,
    InitResult,
    format_result,
    parse_command,
)
from mini_git.repository import MAX_SEQUENCE, Commit, ModelError, Repository

H1, H2, H3 = ("c0000000000000001", "c0000000000000002", "c0000000000000003")
T = datetime(2026, 10, 6, tzinfo=timezone.utc)
P = "mini-git> "


class Flushed(io.StringIO):
    def __init__(self):
        super().__init__()
        self.flushes = []

    def flush(self):
        self.flushes.append(self.getvalue())
        super().flush()


class CLI(unittest.TestCase):
    def session(self, source, repo=None):
        out, err = Flushed(), io.StringIO()
        status = run_repl(
            stdin=io.StringIO(source), stdout=out, stderr=err, repository=repo
        )
        return status, out, err.getvalue()

    def reject_parse(self, line, message="Invalid args"):
        with self.assertRaises(ModelError) as caught:
            parse_command(line)
        self.assertEqual(str(caught.exception), message)

    def test_basic_exact_transcript_and_complete_expected_state(self):
        r = Repository(clock=lambda: T)
        code, out, err = self.session(
            'iNiT Alice\ncommit "First Hello"\nbranch dev\n'
            'SWITCH dev\ncommit "Second hello"\n'
            "switch main\nCOMMIT Third\nquit\n",
            r,
        )
        expected = (
            P + 'Initialized repository.\nCurrent branch: "main"\n'
            'Current user: "Alice"\n'
            + P
            + f"commit {H1[-6:]} [main] Alice (2026-10-06T00:00:00.000000Z)\n    First Hello\n"
            + P
            + 'Created branch: "dev"\n'
            + P
            + 'Switched to branch: "dev"\n'
            + P
            + f"commit {H2[-6:]} [dev] Alice (2026-10-06T00:00:00.000000Z)\n    Second hello\n"
            + P
            + 'Switched to branch: "main"\n'
            + P
            + f"commit {H3[-6:]} [main] Alice (2026-10-06T00:00:00.000000Z)\n    Third\n"
            + P
        )
        self.assertEqual((code, out.getvalue(), err), (None, expected, ""))
        self.assertEqual(len(out.flushes), 8)
        self.assertEqual(
            (r.user, r.head, dict(r.branches), r.next_sequence),
            ("Alice", "main", {"main": H3, "dev": H2}, 4),
        )
        self.assertEqual(
            {h: node.parents for h, node in r.commits.items()},
            {H1: (), H2: (H1,), H3: (H1,)},
        )
        self.assertEqual(
            dict(r.keyword_index),
            {
                "first": frozenset((H1,)),
                "hello": frozenset((H1, H2)),
                "second": frozenset((H2,)),
                "third": frozenset((H3,)),
            },
        )
        self.assertEqual(dict(r.author_index), {"Alice": frozenset((H1, H2, H3))})
        self.assertEqual(
            [
                (c.hash, c.message, c.author, c.timestamp, c.parents, c.sequence)
                for c in r.commits.values()
            ],
            [
                (H1, "First Hello", "Alice", "2026-10-06T00:00:00.000000Z", (), 1),
                (H2, "Second hello", "Alice", "2026-10-06T00:00:00.000000Z", (H1,), 2),
                (H3, "Third", "Alice", "2026-10-06T00:00:00.000000Z", (H1,), 3),
            ],
        )

    def test_posix_values_unicode_literal_symbols_and_space_preserved(self):
        cases = [
            ("commit ' A 한글 # $HOME `echo` '", (" A 한글 # $HOME `echo` ",)),
            ("commit hello\\ world", ("hello world",)),
            ('commit "a\\"b"', ('a"b',)),
            ("COMMIT --fix", ("--fix",)),
            ("BRANCH --author=x", ("--author=x",)),
            ("SWITCH --author=x", ("--author=x",)),
            ('DIFF "--old file" new', ("--old file", "new")),
            ("SEARCH -fix", ("-fix",)),
        ]
        for line, args in cases:
            with self.subTest(line=line):
                self.assertEqual(parse_command(line).arguments, args)
        r = Repository(clock=lambda: T)
        code, out, err = self.session("INIT ' 한글 '\nCOMMIT ' # $X `x` '\nexit\n", r)
        self.assertEqual(
            (code, err, r.user, r.commits[H1].message),
            (None, "", " 한글 ", " # $X `x` "),
        )
        self.assertIn('Current user: " \\ud55c\\uae00 "\n', out.getvalue())
        self.assertIn(
            f"commit {H1[-6:]} [main]  한글  (2026-10-06T00:00:00.000000Z)\n     # $X `x` \n",
            out.getvalue(),
        )

    def test_blank_empty_unknown_and_raw_api_types(self):
        for line in ("", " \t\r\n "):
            self.assertIsNone(parse_command(line))
        self.reject_parse('""', 'Unknown command: ""')
        self.reject_parse('"  "', 'Unknown command: "  "')
        self.reject_parse("MiSsIng arg", 'Unknown command: "MiSsIng"')
        self.reject_parse("한글", 'Unknown command: "\\ud55c\\uae00"')
        for value in (None, 1, b"INIT A", ["EXIT"]):
            self.reject_parse(value)

    def test_malformed_quotes_control_chars_and_exact_arities(self):
        for line in (
            "COMMIT 'bad",
            "COMMIT bad\\",
            "INIT",
            "INIT A B",
            "BRANCH",
            "SWITCH a b",
            "COMMIT",
            "ANCESTORS a b",
            "PATH a",
            "PATH a b c",
            "MERGE",
            "DIFF a",
            "EXIT extra",
            "QUIT x",
            'INIT " "',
            'COMMIT ""',
            'BRANCH "a\x00b"',
            'SEARCH "a\x7fb"',
            'PATH a "b\x85c"',
            'INIT "a\tb"',
        ):
            with self.subTest(line=line):
                self.reject_parse(line)

    def test_deferred_option_grammar_exact_and_case_sensitive(self):
        for line in (
            "LOG",
            "log --sort-by=date",
            "LOG --sort-by=author",
            'SEARCH --author="Alice Kim"',
            "SEARCH 'New Token'",
            "SEARCH --author=-x",
        ):
            self.assertIsInstance(parse_command(line), Command)
        for line in (
            "LOG date",
            "LOG --sort-by=Date",
            "LOG --SORT-BY=date",
            "LOG --sort-by date",
            "LOG --sort-by=date --sort-by=author",
            "SEARCH",
            "SEARCH a b",
            "SEARCH --Author=A",
            "SEARCH --author=",
            'SEARCH --author=" "',
            "SEARCH --author A",
            "SEARCH --author=A query",
            "SEARCH --author=A --author=A",
            "SEARCH --unknown",
            "SEARCH '--unknown'",
            "SEARCH --sort-by=date",
        ):
            with self.subTest(line=line):
                self.reject_parse(line)

    def test_syntax_precedes_init_and_exit_extra_continues(self):
        code, out, err = self.session(
            "COMMIT\nSEARCH --Author=X\nPATH a\nCOMMIT ok\nEXIT extra\nQUIT\n"
        )
        self.assertEqual(
            (code, out.getvalue(), err),
            (
                None,
                P * 6,
                "Invalid args\nInvalid args\nInvalid args\n"
                "Repository not initialized\nInvalid args\n",
            ),
        )

    def test_unborn_duplicate_reinit_and_exact_unknown_refs(self):
        r = Repository(clock=lambda: T)
        code, out, err = self.session(
            "INIT A\nBRANCH main\nBRANCH dev\nSWITCH MAIN\nSWITCH main\nINIT B\nQUIT\n",
            r,
        )
        self.assertEqual(
            (code, err),
            (
                None,
                'Branch already exists: "main"\nNo commits yet\n'
                'Unknown branch: "MAIN"\nRepository already initialized\n',
            ),
        )
        self.assertEqual(
            (r.user, r.head, dict(r.branches), dict(r.commits), r.next_sequence),
            ("A", "main", {"main": None}, {}, 1),
        )
        self.assertEqual(
            out.getvalue(),
            P + 'Initialized repository.\nCurrent branch: "main"\n'
            'Current user: "A"\n' + P * 4 + 'Switched to branch: "main"\n' + P * 2,
        )

    def test_failures_and_current_switch_preserve_snapshot_and_next_id(self):
        r = Repository(clock=lambda: T)
        execute_command(r, parse_command("INIT A"))
        execute_command(r, parse_command("COMMIT root"))
        execute_command(r, parse_command("BRANCH dev"))
        before = full(r)
        for line, message in [
            ("BRANCH dev", 'Branch already exists: "dev"'),
            ("SWITCH Dev", 'Unknown branch: "Dev"'),
            ("INIT B", "Repository already initialized"),
        ]:
            with self.assertRaises(ModelError) as caught:
                execute_command(r, parse_command(line))
            self.assertEqual(str(caught.exception), message)
            self.assertEqual(full(r), before)
        result = execute_command(r, parse_command("SWITCH main"))
        self.assertEqual(format_result(result), 'Switched to branch: "main"\n')
        self.assertEqual(full(r), before)
        result = execute_command(r, parse_command("COMMIT next"))
        self.assertEqual(
            (result.commit.hash, result.branch, result.commit.message),
            (H2, "main", "next"),
        )
        self.assertEqual(r.next_sequence, 3)

    def test_p5_merge_diff_errors_after_init_and_no_mutation(self):
        lines = ("MERGE missing", "DIFF a b")
        for initialized in (False, True):
            r = Repository(clock=lambda: T)
            if initialized:
                r.init("A")
                r.commit("root")
            before = full(r)
            for line in lines:
                command = parse_command(line)
                expected = (
                    'File not found: "a"'
                    if command.verb == "DIFF"
                    else 'Unknown branch: "missing"'
                    if initialized
                    else "Repository not initialized"
                )
                with self.subTest(line=line, initialized=initialized):
                    with self.assertRaises(ModelError) as caught:
                        execute_command(r, command)
                    self.assertEqual(str(caught.exception), expected)
                    self.assertEqual(full(r), before)

    def test_p3_basic_queries_and_failed_lookup_keep_state(self):
        r = Repository(clock=lambda: T)
        r.init("A")
        r.commit("root")
        before = full(r)
        for line, output in [
            ("PATH " + H1 + " " + H1, "Path: 000001[main]\n"),
            ("ANCESTORS " + H1, "No ancestors\n"),
            (
                "LOG",
                "commit 000001 [main] A (2026-10-06T00:00:00.000000Z)\n    root\n",
            ),
        ]:
            self.assertEqual(
                format_result(execute_command(r, parse_command(line))), output
            )
            self.assertEqual(full(r), before)
        with self.assertRaisesRegex(ModelError, 'Unknown commit: "c000"'):
            execute_command(r, parse_command("PATH c000 " + H1))
        self.assertEqual(full(r), before)
        self.assertEqual(r.commit("next").hash, H2)

    def test_compact_commit_id_boundaries_and_legacy_inputs(self):
        for sequence, compact in (
            (1, "000001"),
            (0xFFFFFF, "ffffff"),
            (0x1000000, "1000000"),
            (MAX_SEQUENCE, "ffffffffffffffff"),
        ):
            with self.subTest(sequence=sequence):
                repo = Repository(allocator_start=sequence, clock=lambda: T)
                repo.init("A")
                result = execute_command(repo, parse_command("COMMIT seed"))
                full_id = f"c{sequence:016x}"
                self.assertEqual(result.commit.hash, full_id)
                self.assertEqual(
                    format_result(result),
                    f"commit {compact} [main] A (2026-10-06T00:00:00.000000Z)\n    seed\n",
                )
                path = execute_command(repo, parse_command(f"PATH {full_id} {compact}"))
                self.assertEqual(format_result(path), f"Path: {compact}[main]\n")
                ancestors = execute_command(repo, parse_command(f"ANCESTORS {compact}"))
                self.assertEqual(format_result(ancestors), "No ancestors\n")
        legacy = Commit("synthetic", "seed", "A", T.isoformat(), (), 1)
        self.assertIsNone(legacy.branch)

    def test_creation_branch_display_escapes_brackets_and_unsafe_unicode(self):
        repo = Repository(clock=lambda: T)
        repo.init("한글\u202e")
        repo.commit("root")
        branch = "기능[둘]\\하나"
        repo.branch(branch)
        repo.switch(branch)
        node = repo.commit("메시지\u2028다음")
        repo.switch("main")
        shown = "commit 000002 [기능\\[둘\\]\\\\하나] 한글\\u202e (2026-10-06T00:00:00.000000Z)\n    메시지\\u2028다음\n"
        self.assertEqual(format_result(CommitResult(node, "main")), shown)
        path = execute_command(repo, parse_command(f"PATH 000002 {H1}"))
        self.assertEqual(path.path, (H2, H1))
        self.assertEqual(
            format_result(path), "Path: 000002[기능\\[둘\\]\\\\하나] -> 000001[main]\n"
        )

    def test_case_sensitive_and_option_shaped_branch_names(self):
        r = Repository(clock=lambda: T)
        code, out, err = self.session(
            "INIT A\nCOMMIT seed\nBRANCH Feature\nBRANCH feature\n"
            "BRANCH --author=x\nSWITCH --author=x\nCOMMIT --fix\nQUIT\n",
            r,
        )
        self.assertEqual((code, err), (None, ""))
        self.assertEqual(
            dict(r.branches),
            {"main": H1, "Feature": H1, "feature": H1, "--author=x": H2},
        )
        self.assertEqual(r.head, "--author=x")
        self.assertEqual(r.commits[H2].message, "--fix")
        self.assertIn(
            f"commit {H2[-6:]} [--author=x] A (2026-10-06T00:00:00.000000Z)\n    --fix\n",
            out.getvalue(),
        )

    def test_capacity_errors_and_invalid_values_preserve_state(self):
        r = Repository(clock=lambda: T, allocator_start=(1 << 64) - 1)
        r.init("A")
        first = execute_command(r, parse_command("COMMIT last"))
        self.assertEqual(first.commit.hash, "cffffffffffffffff")
        before = full(r)
        code, out, err = self.session(
            'COMMIT ""\nCOMMIT rejected\nSWITCH main\nEXIT\n', r
        )
        self.assertEqual((code, err), (None, "Invalid args\nHash space exhausted\n"))
        self.assertEqual(out.getvalue(), P * 3 + 'Switched to branch: "main"\n' + P)
        self.assertEqual(full(r), before)

    def test_command_result_immutable_detached_and_validated(self):
        args = ["A"]
        c = Command("INIT", args)
        args[0] = "B"
        self.assertEqual(c.arguments, ("A",))
        result = InitResult("A")
        self.assertEqual(result.user, "A")
        for obj, attr in ((c, "verb"), (result, "user")):
            with self.assertRaises(FrozenInstanceError):
                setattr(obj, attr, "bad")
        for factory in (
            lambda: Command("init", ("A",)),
            lambda: Command("COMMIT", ("",)),
            lambda: Command("SEARCH", ("--author=",)),
            lambda: InitResult(""),
            lambda: CommitResult("x", "main"),
            lambda: execute_command(Repository(), None),
        ):
            with self.assertRaises(ModelError):
                factory()

    def test_eof_prompt_flush_no_echo_blank_and_crlf(self):
        code, out, err = self.session("\n \t\r\nINIT A\r\n")
        self.assertEqual(
            (code, out.getvalue(), err),
            (
                None,
                P * 3 + "Initialized repository.\n"
                'Current branch: "main"\nCurrent user: "A"\n' + P,
                "",
            ),
        )
        self.assertEqual(len(out.flushes), 4)
        self.assertEqual(out.flushes[-1], out.getvalue())
        self.assertNotIn("INIT A", out.getvalue())
        code, out, err = self.session("")
        self.assertEqual(
            (code, out.getvalue(), len(out.flushes), err), (None, P, 1, "")
        )

    def test_default_streams_resolved_at_call_time(self):
        out, err = Flushed(), io.StringIO()
        with (
            patch("sys.stdin", io.StringIO("quit\n")),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
        ):
            self.assertIsNone(run_repl())
        self.assertEqual((out.getvalue(), err.getvalue(), len(out.flushes)), (P, "", 1))

    def test_clock_fault_fatal_preserves_state_and_retry_identifier(self):
        outcomes = iter((RuntimeError("private details"), T))

        def clock():
            item = next(outcomes)
            if isinstance(item, Exception):
                raise item
            return item

        r = Repository(clock=clock)
        r.init("A")
        before = full(r)
        with self.assertRaisesRegex(RuntimeError, "private details"):
            self.session("COMMIT unpublished\nCOMMIT not reached\n", r)
        self.assertEqual(full(r), before)
        self.assertEqual(r.commit("retry").hash, H1)

    def test_read_interrupt_and_internal_faults_propagate_unchanged(self):
        class Broken:
            def __init__(self, failure):
                self.failure = failure

            def readline(self):
                raise self.failure

        for failure in (KeyboardInterrupt(), OSError("private details")):
            out, err = Flushed(), io.StringIO()
            with self.assertRaises(type(failure)) as caught:
                run_repl(stdin=Broken(failure), stdout=out, stderr=err)
            self.assertIs(caught.exception, failure)
            self.assertEqual((out.getvalue(), err.getvalue()), (P, ""))
        for target, failure in (
            ("mini_git.cli.format_result", RuntimeError("secret")),
            ("mini_git.cli.execute_command", RuntimeError("secret")),
            ("mini_git.cli.format_result", ModelError("formatter defect")),
        ):
            out, err = Flushed(), io.StringIO()
            with patch(target, side_effect=failure):
                with self.assertRaises(type(failure)) as caught:
                    run_repl(stdin=io.StringIO("EXIT\n"), stdout=out, stderr=err)
            self.assertIs(caught.exception, failure)
            self.assertEqual((out.getvalue(), err.getvalue()), (P, ""))

    def test_output_failure_propagates_after_publication(self):
        failure = OSError("output failed")

        class OutputFault(Flushed):
            def write(self, value):
                if value != P:
                    raise failure
                return super().write(value)

        err = io.StringIO()
        r = Repository()
        with self.assertRaises(OSError) as caught:
            run_repl(
                stdin=io.StringIO("INIT A\n"),
                stdout=OutputFault(),
                stderr=err,
                repository=r,
            )
        self.assertIs(caught.exception, failure)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(r.user, "A")

    def test_actual_entrypoint_exit_codes_and_quiet_import(self):
        for source, output, error in [
            ("EXIT\n", P, ""),
            ("", P, ""),
            ("QUIT extra\nQUIT\n", P * 2, "Invalid args\n"),
            ("missing\n", P * 2, 'Unknown command: "missing"\n'),
        ]:
            proc = subprocess.run(
                [sys.executable, "-m", "main"],
                input=source,
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                (proc.returncode, proc.stdout, proc.stderr), (0, output, error)
            )
        for failure, status, error in [
            ("KeyboardInterrupt()", 130, "Interrupted\n"),
            ('OSError("secret")', 1, "Internal error\n"),
        ]:
            script = (
                "import runpy, sys\nclass Broken:\n def readline(self): raise "
                + failure
                + '\nsys.stdin=Broken()\nrunpy.run_module("main", run_name="__main__")'
            )
            proc = subprocess.run(
                [sys.executable, "-c", script], capture_output=True, text=True
            )
            self.assertEqual(
                (proc.returncode, proc.stdout, proc.stderr), (status, P, error)
            )
        script = """import builtins, sys

def unexpected(*args, **kwargs):
    raise AssertionError("side effect during import")

class Guard:
    def __getattr__(self, name):
        unexpected()

old = sys.stdin, sys.stdout, sys.stderr
sys.stdin = sys.stdout = sys.stderr = Guard()
builtins.input = unexpected
try:
    from mini_git import repository
    model = repository.Repository
    assert not any(isinstance(value, model) for value in vars(repository).values())
    model.__init__ = unexpected
    import main
finally:
    sys.stdin, sys.stdout, sys.stderr = old
"""
        proc = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True
        )
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
