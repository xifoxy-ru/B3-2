"""P5 merge, full LCS/file contracts and benchmark protocol tests."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from functools import lru_cache
from itertools import product
from pathlib import Path
from unittest.mock import Mock, patch

from test_model import full

from mini_git.algorithms import line_diff
from mini_git.cli import execute_command, read_text_lines, run_repl
from mini_git.cli_protocol import (
    DiffResult,
    format_result,
    parse_command,
)
from mini_git.repository import MAX_SEQUENCE, ModelError, Repository
from tooling import benchmark_sort

NOW = datetime(2026, 10, 6, tzinfo=timezone.utc)


class Merge(unittest.TestCase):
    def repo(self):
        return Repository(clock=lambda: NOW)

    def test_divergent_merge_exact_all_indices_and_graph_queries(self):
        r = self.repo()
        r.init("Alice")
        a = r.commit("root")
        r.branch("feature")
        m = r.commit("main")
        r.switch("feature")
        f = r.commit("feature")
        r.switch("main")
        old_nodes = dict(r.commits)
        before = full(r)
        result = execute_command(r, parse_command("MERGE feature"))
        node = result.commit
        self.assertIs(node, r.commits[node.hash])
        self.assertEqual(
            (node.sequence, node.parents, node.author, node.message),
            (4, (m.hash, f.hash), "Alice", 'Merge branch "feature" into "main"'),
        )
        self.assertEqual(result.branch, "main")
        self.assertEqual(
            format_result(result),
            "commit 000004 [main] Alice (2026-10-06T00:00:00.000000Z)\n"
            '    Merge branch "feature" into "main"\n',
        )
        self.assertEqual(dict(r.branches), {"main": node.hash, "feature": f.hash})
        self.assertEqual(
            dict(r.author_index),
            {"Alice": frozenset((a.hash, m.hash, f.hash, node.hash))},
        )
        self.assertEqual(
            dict(r.keyword_index),
            {
                "root": frozenset((a.hash,)),
                "main": frozenset((m.hash,)),
                "feature": frozenset((f.hash,)),
                "merge": frozenset((node.hash,)),
                "branch": frozenset((node.hash,)),
                '"feature"': frozenset((node.hash,)),
                "into": frozenset((node.hash,)),
                '"main"': frozenset((node.hash,)),
            },
        )
        self.assertEqual(
            {h: n.parents for h, n in r.commits.items()},
            {
                a.hash: (),
                m.hash: (a.hash,),
                f.hash: (a.hash,),
                node.hash: (m.hash, f.hash),
            },
        )
        for h, n in old_nodes.items():
            self.assertIs(r.commits[h], n)
        self.assertEqual(
            tuple(x.hash for x in execute_command(r, parse_command("LOG")).commits),
            (a.hash, m.hash, f.hash, node.hash),
        )
        self.assertEqual(
            tuple(
                x.hash
                for x in execute_command(
                    r, parse_command("ANCESTORS " + node.hash)
                ).commits
            ),
            (a.hash, m.hash, f.hash),
        )
        self.assertEqual(
            execute_command(r, parse_command("PATH " + m.hash + " " + f.hash)).path,
            (m.hash, a.hash, f.hash),
        )
        self.assertEqual(
            tuple(
                x.hash
                for x in execute_command(r, parse_command("SEARCH merge")).commits
            ),
            (node.hash,),
        )
        self.assertEqual(before[-1], 4)
        self.assertEqual(r.commit("after").sequence, 5)

    def test_ancestor_relationship_always_two_ordered_parents(self):
        for target_is_ancestor in (True, False):
            r = self.repo()
            r.init("A")
            a = r.commit("a")
            r.branch("other")
            b = r.commit("b")
            if not target_is_ancestor:
                r.switch("other")
            before = full(r)
            node = r.merge("other" if target_is_ancestor else "main")
            self.assertEqual(
                node.parents,
                (b.hash, a.hash) if target_is_ancestor else (a.hash, b.hash),
            )
            self.assertEqual(node.sequence, 3)
            self.assertEqual(before[-1], 3)

    def test_same_branch_same_tip_noop_before_capacity_clock(self):
        clock = Mock(return_value=NOW)
        r = Repository(allocator_start=MAX_SEQUENCE, clock=clock)
        r.init("A")
        r.commit("last")
        r.branch("same")
        clock.reset_mock()
        before = full(r)
        for name in ("main", "same"):
            self.assertEqual(
                format_result(execute_command(r, parse_command("MERGE " + name))),
                "Already up to date\n",
            )
            self.assertEqual(full(r), before)
        clock.assert_not_called()

    def test_unknown_unborn_and_syntax_precedence_no_id_loss(self):
        r = self.repo()
        for line, message in [
            ("MERGE", "Invalid args"),
            ("MERGE x", "Repository not initialized"),
        ]:
            with self.assertRaises(ModelError) as caught:
                execute_command(r, parse_command(line))
            self.assertEqual(str(caught.exception), message)
        r.init("A")
        before = full(r)
        for name, message in [("x", 'Unknown branch: "x"'), ("main", "No commits yet")]:
            with self.assertRaises(ModelError) as caught:
                r.merge(name)
            self.assertEqual(str(caught.exception), message)
            self.assertEqual(full(r), before)
        self.assertEqual(r.commit("a").sequence, 1)

        r.branches["empty"] = None
        before = full(r)
        with self.assertRaisesRegex(ModelError, "No commits yet"):
            r.merge("empty")
        self.assertEqual(full(r), before)

    def test_capacity_and_clock_fault_retry_preserve_full_snapshot(self):
        r = Repository(allocator_start=MAX_SEQUENCE - 1, clock=lambda: NOW)
        r.init("A")
        r.commit("a")
        r.branch("old")
        r.commit("b")
        before = full(r)
        with self.assertRaisesRegex(ModelError, "Hash space exhausted"):
            r.merge("old")
        self.assertEqual(full(r), before)
        clock = Mock(side_effect=[NOW, NOW, OSError("clock"), NOW])
        r = Repository(clock=clock)
        r.init("A")
        r.commit("a")
        r.branch("old")
        r.commit("b")
        before = full(r)
        with self.assertRaisesRegex(OSError, "^clock$"):
            r.merge("old")
        self.assertEqual(full(r), before)
        self.assertEqual(r.merge("old").sequence, 3)

    def test_unicode_quoted_branch_message_and_actual_cli(self):
        r = self.repo()
        r.init("한")
        r.commit("a")
        r.branch(' spaced "한" ')
        r.commit("b")
        node = r.merge(' spaced "한" ')
        self.assertEqual(
            node.message,
            "Merge branch "
            + json.dumps(' spaced "한" ', ensure_ascii=True)
            + ' into "main"',
        )
        proc = subprocess.run(
            [sys.executable, "-m", "main"],
            input="INIT A\nCOMMIT root\nBRANCH f\nCOMMIT main\nMERGE f\nMERGE main\nQUIT\n",
            text=True,
            capture_output=True,
        )
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertRegex(
            proc.stdout,
            r'commit 000003 \[main\] A \([^\n]+\)\n    Merge branch "f" into "main"\n',
        )
        self.assertIn("Already up to date\n", proc.stdout)


class Diff(unittest.TestCase):
    def test_explicit_insertion_duplicate_tie_and_same_nonempty(self):
        self.assertEqual(
            line_diff(["a", "b", "c"], ["a", "x", "b", "c"]),
            (("  ", "a"), ("+ ", "x"), ("  ", "b"), ("  ", "c")),
        )
        self.assertEqual(
            line_diff(["a", "b", "a"], ["a", "a", "b"]),
            (("  ", "a"), ("- ", "b"), ("  ", "a"), ("+ ", "b")),
        )
        self.assertEqual(format_result(DiffResult(line_diff(["a"], ["a"]))), '  "a"\n')
        self.assertEqual(format_result(DiffResult()), "No differences\n")

    def test_exhaustive_independent_recursive_lcs_tie_oracle(self):
        sequences = [tuple(x) for n in range(4) for x in product(("a", "b"), repeat=n)]
        for old in sequences:
            for new in sequences:

                @lru_cache(None)
                def length(i, j):
                    if i == len(old) or j == len(new):
                        return 0
                    if old[i] == new[j]:
                        return 1 + length(i + 1, j + 1)
                    return max(length(i + 1, j), length(i, j + 1))

                i = j = 0
                expected = []
                while i < len(old) or j < len(new):
                    if i == len(old):
                        expected.append(("+ ", new[j]))
                        j += 1
                    elif j == len(new):
                        expected.append(("- ", old[i]))
                        i += 1
                    elif old[i] == new[j]:
                        expected.append(("  ", old[i]))
                        i += 1
                        j += 1
                    elif length(i + 1, j) >= length(i, j + 1):
                        expected.append(("- ", old[i]))
                        i += 1
                    else:
                        expected.append(("+ ", new[j]))
                        j += 1
                self.assertEqual(line_diff(old, new), tuple(expected))

    def test_utf8_bom_newlines_empty_unicode_separator_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "한 file"
            link = Path(tmp) / "link"
            for data, expected in [
                (b"", ()),
                (b"\n", ("",)),
                (b"a", ("a",)),
                (b"a\n", ("a",)),
                (b"a\r\nb\rc\n", ("a", "b", "c")),
                (b"a\n\n", ("a", "")),
                ("\ufeffx\u2028y".encode(), ("\ufeffx\u2028y",)),
            ]:
                p.write_bytes(data)
                self.assertEqual(read_text_lines(str(p)), expected)
            link.symlink_to(p)
            self.assertEqual(read_text_lines(str(link)), ("\ufeffx\u2028y",))

    def test_real_file_errors_and_mocked_permission_open_races(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "file"
            p.write_bytes(b"\xff")
            missing = Path(tmp) / "missing"
            for name, msg in [
                (str(missing), "File not found"),
                (tmp, "Not a file"),
                (str(p), "Invalid UTF-8"),
            ]:
                with self.assertRaises(ModelError) as caught:
                    read_text_lines(name)
                self.assertEqual(str(caught.exception), msg + ": " + json.dumps(name))
            p.write_text("a")
            with patch("mini_git.cli.os.access", return_value=False):
                with self.assertRaisesRegex(ModelError, "Permission denied"):
                    read_text_lines(str(p))
            for error, msg in [
                (FileNotFoundError(), "File not found"),
                (NotADirectoryError(), "File not found"),
                (IsADirectoryError(), "Not a file"),
                (PermissionError(), "Permission denied"),
                (OSError("race"), "Cannot read file"),
            ]:
                with patch("builtins.open", side_effect=error):
                    with self.assertRaises(ModelError) as caught:
                        read_text_lines(str(p))
                    self.assertEqual(
                        str(caught.exception), msg + ": " + json.dumps(str(p))
                    )

    def test_second_file_failure_no_partial_output_state_or_input_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a"
            b = Path(tmp) / "b"
            a.write_text("a\nb")
            b.write_bytes(b"\xff")
            r = Repository()
            before = full(r)
            out = io.StringIO()
            err = io.StringIO()
            source = (
                "DIFF " + json.dumps(str(a)) + " " + json.dumps(str(b)) + "\nQUIT\n"
            )
            self.assertEqual(
                run_repl(
                    stdin=io.StringIO(source), stdout=out, stderr=err, repository=r
                ),
                None,
            )
            self.assertEqual(out.getvalue(), "mini-git> mini-git> ")
            self.assertEqual(
                err.getvalue(), "Invalid UTF-8: " + json.dumps(str(b)) + "\n"
            )
            self.assertEqual(full(r), before)
            self.assertEqual(a.read_bytes(), b"a\nb")
            self.assertEqual(b.read_bytes(), b"\xff")

    def test_cli_diff_context_full_unicode_and_identical(self):
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp) / "old", Path(tmp) / "new"
            lines = [f"공통 {n}" for n in range(20)]
            old = '이전 "값" \\'
            new = "수정\x1b\x85\u202e"
            for dest, text in ((before, old), (after, new)):
                dest.write_text(
                    "\n".join(lines[:9] + [text] + lines[10:]) + "\n", encoding="utf-8"
                )

            paths = f'"{before}" "{after}"'
            compact = format_result(
                execute_command(Repository(), parse_command(f"DIFF {paths}"))
            )
            self.assertEqual(
                compact.splitlines(),
                [
                    "... omitted common lines: 8 ...",
                    '  "공통 8"',
                    '- "이전 \\"값\\" \\\\"',
                    '+ "수정\\u001b\\u0085\\u202e"',
                    '  "공통 10"',
                    "... omitted common lines: 9 ...",
                ],
            )
            full_result = format_result(
                execute_command(Repository(), parse_command(f"DIFF --full {paths}"))
            )
            self.assertEqual(len(full_result.splitlines()), 21)
            self.assertIn('  "공통 0"\n', full_result)
            self.assertIn('  "공통 19"\n', full_result)
            same = format_result(
                execute_command(
                    Repository(), parse_command(f'DIFF "{before}" "{before}"')
                )
            )
            self.assertEqual(same, "No differences\n")
            self.assertEqual(
                parse_command("DIFF --full file").arguments, ("--full", "file")
            )
            with self.assertRaises(ModelError):
                parse_command("DIFF --unknown old new")

    def test_relative_cwd_diff_without_init_and_detached_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "old file"
            b = Path(tmp) / "new"
            a.write_text("a\nb\nc\n")
            b.write_text("a\nx\nb\nc\n")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import os, sys; from mini_git.cli import run_repl; "
                    "os.chdir(sys.argv[1]); run_repl()",
                    tmp,
                ],
                input='DIFF "old file" new\nQUIT\n',
                text=True,
                capture_output=True,
            )
            self.assertEqual(
                (proc.returncode, proc.stderr, proc.stdout),
                (
                    0,
                    "",
                    'mini-git>   "a"\n+ "x"\n  "b"\n... omitted common lines: 1 ...\nmini-git> ',
                ),
            )
        rows = [["+ ", "\n\u2028\ufeff"]]
        result = DiffResult(rows)
        rows[0][1] = "bad"
        rows.clear()
        self.assertEqual(format_result(result), '+ "\\n\\u2028\\ufeff"\n')
        with self.assertRaises(FrozenInstanceError):
            result.rows = ()


class Benchmark(unittest.TestCase):
    def test_protocol_order_fresh_copies_timing_and_medians(self):
        from mini_git.algorithms import insertion_sort, merge_sort

        distribution_order = ("random", "ascending", "descending", "duplicate-heavy")
        round_order = [
            ("merge", "insertion"),
            ("merge", "insertion"),
            ("insertion", "merge"),
            ("merge", "insertion"),
            ("insertion", "merge"),
            ("merge", "insertion"),
        ]
        durations = (11, 12, 7, 2, 9, 4, 3, 8, 5, 10, 1, 6)
        timings = iter(
            t for duration in durations * len(distribution_order) for t in (0, duration)
        )
        events = []
        fresh_inputs = []
        snapshots = []

        def timer():
            events.append("clock")
            return next(timings)

        def wrap(name, algorithm):
            def run(values, **kwargs):
                if kwargs:
                    events.append("check:" + name)
                else:
                    events.append("sort:" + name)
                    fresh_inputs.append(values)
                    snapshots.append(tuple(values))
                return algorithm(values, **kwargs)

            return run

        report = benchmark_sort.run_benchmark(
            sizes=(4,),
            algorithms={
                "merge": wrap("merge", merge_sort),
                "insertion": wrap("insertion", insertion_sort),
            },
            timer=timer,
        )
        self.assertTrue(report["valid"])
        self.assertEqual(report["seed"], 20261006)
        self.assertEqual(
            tuple(row["distribution"] for row in report["datasets"]), distribution_order
        )
        expected_events = [
            event
            for pair in round_order
            for name in pair
            for event in ("clock", "sort:" + name, "clock", "check:" + name)
        ]
        self.assertEqual(events, expected_events * len(distribution_order))
        self.assertEqual(
            len({id(values) for values in fresh_inputs}), len(fresh_inputs)
        )
        for index in range(0, len(snapshots), len(durations)):
            self.assertEqual(
                snapshots[index : index + len(durations)],
                [snapshots[index]] * len(durations),
            )
        for row in report["datasets"]:
            for name, samples, median in (
                ("merge", [7, 4, 3, 10, 1], 4),
                ("insertion", [2, 9, 8, 5, 6], 6),
            ):
                entry = row["algorithms"][name]
                self.assertEqual(entry["raw_ns"], samples)
                self.assertEqual(entry["median_ns"], median)
                self.assertTrue(entry["warmup_correctness"]["pass"])

    def test_invalid_algorithm_invalidates_entire_dataset(self):
        from mini_git.algorithms import merge_sort

        def broken(values, **kwargs):
            return list(reversed(values))

        report = benchmark_sort.run_benchmark(
            sizes=(3,), algorithms={"merge": merge_sort, "insertion": broken}
        )
        self.assertFalse(report["valid"])
        for row in report["datasets"]:
            self.assertFalse(row["valid"])
            self.assertTrue(
                all(x["median_ns"] is None for x in row["algorithms"].values())
            )

    def test_generation_reproducible_and_quiet_import(self):
        self.assertEqual(
            list(benchmark_sort.datasets((4,))), list(benchmark_sort.datasets((4,)))
        )
        proc = subprocess.run(
            [sys.executable, "-c", "import tooling.benchmark_sort"],
            text=True,
            capture_output=True,
        )
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
