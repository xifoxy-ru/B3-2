"""P5 merge, full LCS/file contracts and benchmark protocol tests."""

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
from functools import lru_cache
from itertools import product
from pathlib import Path
from types import MappingProxyType
from unittest.mock import patch

from mini_git.algorithms import line_diff
from mini_git.cli import execute_command, read_text_lines, run_repl
from mini_git.cli_protocol import (
    DiffResult,
    format_result,
    parse_command,
)
from mini_git.repository import MAX_SEQUENCE, ModelError, Repository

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
        before = r.snapshot()
        result = execute_command(r, parse_command("MERGE feature"))
        node = r.commits[result.hash]
        self.assertEqual(
            (node.sequence, node.parents, node.author, node.message),
            (4, (m.hash, f.hash), "Alice", 'Merge branch "feature" into "main"'),
        )
        self.assertEqual(
            (result.hash, result.branch, result.message),
            (node.hash, "main", node.message),
        )
        self.assertEqual(
            format_result(result),
            f'Committed {node.hash} on "main": "Merge branch \\"feature\\" into \\"main\\""\n',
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
        self.assertEqual(before.next_sequence, 4)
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
            before = r.snapshot()
            node = r.merge("other" if target_is_ancestor else "main")
            self.assertEqual(
                node.parents,
                (b.hash, a.hash) if target_is_ancestor else (a.hash, b.hash),
            )
            self.assertEqual(node.sequence, 3)
            self.assertEqual(before.next_sequence, 3)

    def test_same_branch_same_tip_noop_before_capacity_clock(self):
        r = Repository(allocator_start=MAX_SEQUENCE, clock=lambda: NOW)
        r.init("A")
        r.commit("last")
        r.branch("same")
        before = r.snapshot()
        with patch.object(r, "_clock", side_effect=AssertionError("no clock")):
            for name in ("main", "same"):
                self.assertEqual(
                    format_result(execute_command(r, parse_command("MERGE " + name))),
                    "Already up to date\n",
                )
                self.assertIs(r.snapshot(), before)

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
        before = r.snapshot()
        for name, message in [("x", 'Unknown branch: "x"'), ("main", "No commits yet")]:
            with self.assertRaises(ModelError) as caught:
                r.merge(name)
            self.assertEqual(str(caught.exception), message)
            self.assertIs(r.snapshot(), before)
        self.assertEqual(r.commit("a").sequence, 1)

        r._state = replace(
            r.snapshot(),
            branches=MappingProxyType({"main": r.branches["main"], "empty": None}),
        )
        before = r.snapshot()
        with self.assertRaisesRegex(ModelError, "No commits yet"):
            r.merge("empty")
        self.assertIs(r.snapshot(), before)

    def test_capacity_and_clock_fault_retry_preserve_full_snapshot(self):
        r = Repository(allocator_start=MAX_SEQUENCE - 1, clock=lambda: NOW)
        r.init("A")
        r.commit("a")
        r.branch("old")
        r.commit("b")
        before = r.snapshot()
        with self.assertRaisesRegex(ModelError, "Hash space exhausted"):
            r.merge("old")
        self.assertIs(r.snapshot(), before)
        r = self.repo()
        r.init("A")
        r.commit("a")
        r.branch("old")
        r.commit("b")
        before = r.snapshot()
        with patch.object(r, "_clock", side_effect=OSError("clock")):
            with self.assertRaises(OSError):
                r.merge("old")
        self.assertIs(r.snapshot(), before)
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
        path = Path(__file__).resolve().parents[1] / "main.py"
        proc = subprocess.run(
            [sys.executable, str(path)],
            input="INIT A\nCOMMIT root\nBRANCH f\nCOMMIT main\nMERGE f\nMERGE main\nQUIT\n",
            text=True,
            capture_output=True,
        )
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))
        self.assertIn(
            'Committed c0000000000000003 on "main": "Merge branch \\"f\\" into \\"main\\""\n',
            proc.stdout,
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
            before = r.snapshot()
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
            self.assertIs(r.snapshot(), before)
            self.assertEqual(a.read_bytes(), b"a\nb")
            self.assertEqual(b.read_bytes(), b"\xff")

    def test_relative_cwd_diff_without_init_and_detached_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "old file"
            b = Path(tmp) / "new"
            a.write_text("a\nb\nc\n")
            b.write_text("a\nx\nb\nc\n")
            path = Path(__file__).resolve().parents[1] / "main.py"
            proc = subprocess.run(
                [sys.executable, str(path)],
                input='DIFF "old file" new\nQUIT\n',
                cwd=tmp,
                text=True,
                capture_output=True,
            )
            self.assertEqual(
                (proc.returncode, proc.stderr, proc.stdout),
                (0, "", 'mini-git>   "a"\n+ "x"\n  "b"\n  "c"\nmini-git> '),
            )
        rows = [["+ ", "\n\u2028\ufeff"]]
        result = DiffResult(rows)
        rows[0][1] = "bad"
        rows.clear()
        self.assertEqual(format_result(result), '+ "\\n\\u2028\\ufeff"\n')
        with self.assertRaises(FrozenInstanceError):
            result.rows = ()


class Benchmark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "tooling/benchmark_sort.py"
        spec = importlib.util.spec_from_file_location("benchmark_sort", path)
        cls.b = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.b)

    def test_protocol_order_fresh_copies_timing_and_medians(self):
        from mini_git.algorithms import insertion_sort, merge_sort

        calls = []
        timings = iter(range(10000))

        def wrap(name, algorithm):
            def run(values, **kwargs):
                if not kwargs:
                    calls.append((name, id(values), tuple(values)))
                return algorithm(values, **kwargs)

            return run

        report = self.b.run_benchmark(
            sizes=(4,),
            algorithms={
                "merge": wrap("merge", merge_sort),
                "insertion": wrap("insertion", insertion_sort),
            },
            timer=lambda: next(timings),
        )
        self.assertTrue(report["valid"])
        self.assertEqual(report["seed"], 20261006)
        self.assertEqual(
            [x["distribution"] for x in report["datasets"]], list(self.b.DISTRIBUTIONS)
        )
        order = [
            "merge",
            "insertion",
            "merge",
            "insertion",
            "insertion",
            "merge",
            "merge",
            "insertion",
            "insertion",
            "merge",
            "merge",
            "insertion",
        ]
        self.assertEqual([x[0] for x in calls], order * 4)
        for i in range(0, len(calls), 2):
            self.assertEqual(calls[i][2], calls[i + 1][2])
        for row in report["datasets"]:
            for entry in row["algorithms"].values():
                self.assertEqual(entry["raw_ns"], [1] * 5)
                self.assertEqual(entry["median_ns"], 1)
                self.assertTrue(entry["warmup_correctness"]["pass"])

    def test_invalid_algorithm_invalidates_entire_dataset(self):
        from mini_git.algorithms import merge_sort

        def broken(values, **kwargs):
            return list(reversed(values))

        report = self.b.run_benchmark(
            sizes=(3,), algorithms={"merge": merge_sort, "insertion": broken}
        )
        self.assertFalse(report["valid"])
        for row in report["datasets"]:
            self.assertFalse(row["valid"])
            self.assertTrue(
                all(x["median_ns"] is None for x in row["algorithms"].values())
            )

    def test_generation_reproducible_and_quiet_import(self):
        self.assertEqual(list(self.b.datasets((4,))), list(self.b.datasets((4,))))
        path = Path(__file__).resolve().parents[1] / "tooling/benchmark_sort.py"
        code = (
            "import runpy; runpy.run_path("
            + repr(str(path))
            + ', run_name="import_probe")'
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], text=True, capture_output=True
        )
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
