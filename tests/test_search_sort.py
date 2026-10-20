"""P4 indexed query, stable sorting and integrated read-only CLI contracts."""

import io
import subprocess
import sys
import unittest
from collections.abc import Mapping
from dataclasses import FrozenInstanceError, dataclass
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

from mini_git.algorithms import (
    creation_order,
    insertion_sort,
    merge_sort,
    search_author,
    search_keywords,
)
from mini_git.cli import execute_command, run_repl
from mini_git.cli_protocol import (
    CommitListResult,
    format_result,
    parse_command,
)
from mini_git.repository import Commit, ModelError, Repository

T = "2026-10-06T00:00:00.000000Z"


def fixtures():
    nodes = [
        Commit("s1", "Login login, LOGIN", "Alice", T, (), 1),
        Commit("s2", "login payment", "Bob", T, ("s1",), 2),
        Commit("s3", "payment login", "Alice", T, (), 3),
        Commit("s4", "catalogin", "alice", T, (), 4),
    ]
    commits = MappingProxyType({node.hash: node for node in nodes})

    keywords = MappingProxyType(
        {
            "login": frozenset(("s1", "s2", "s3")),
            "login,": frozenset(("s1",)),
            "payment": frozenset(("s2", "s3")),
            "catalogin": frozenset(("s4",)),
        }
    )
    authors = MappingProxyType(
        {
            "Alice": frozenset(("s1", "s3")),
            "Bob": frozenset(("s2",)),
            "alice": frozenset(("s4",)),
        }
    )
    return commits, keywords, authors


class NoScan(Mapping):
    """Even len/iteration/items/values are fatal; candidate ID access only."""

    def __init__(self, data, allowed):
        self.data = data
        self.allowed = allowed
        self.lookups = []

    def __getitem__(self, name):
        if name not in self.allowed:
            raise AssertionError("noncandidate lookup: " + name)
        self.lookups.append(name)
        return self.data[name]

    def __iter__(self):
        raise AssertionError("whole-store iteration")

    def __len__(self):
        raise AssertionError("whole-store length")

    def items(self):
        raise AssertionError("whole-store items")

    def values(self):
        raise AssertionError("whole-store values")


def ids(rows):
    return tuple(node.hash for node in rows)


class IndexedSearch(unittest.TestCase):
    def test_exact_keyword_and_author_frozen_examples(self):
        commits, keywords, authors = fixtures()
        for query, expected in [
            ("LOGIN", ("s1", "s2", "s3")),
            ("login,", ("s1",)),
            ("login payment", ("s2", "s3")),
            ("payment login login", ("s2", "s3")),
            ("cat", ()),
            ("login missing", ()),
        ]:
            self.assertEqual(ids(search_keywords(commits, keywords, query)), expected)
        for name, expected in [
            ("Alice", ("s1", "s3")),
            ("alice", ("s4",)),
            ("ALICE", ()),
            (" Alice ", ()),
            ("Nobody", ()),
        ]:
            self.assertEqual(ids(search_author(commits, authors, name)), expected)

    def test_no_store_scan_or_noncandidate_scaling_and_parent_gaps(self):
        commits, keywords, authors = fixtures()
        for hidden_count in (0, 10000):
            data = dict(commits)

            data.update(
                {
                    f"hidden{i}": Commit(f"hidden{i}", "other", "Other", T, (), 5 + i)
                    for i in range(hidden_count)
                }
            )
            limited = NoScan(data, frozenset(("s2", "s3")))
            self.assertEqual(
                ids(search_keywords(limited, keywords, "PAYMENT login")), ("s2", "s3")
            )
            self.assertEqual(set(limited.lookups), {"s2", "s3"})
            self.assertLessEqual(len(limited.lookups), 3 * len(limited.allowed))
            output_view = NoScan(data, frozenset(("s2", "s3")))
            fake = SimpleNamespace(
                commits=output_view,
                keyword_index=keywords,
                author_index=authors,
                _require_init=lambda: None,
            )
            rendered = format_result(
                execute_command(fake, parse_command('SEARCH "payment login"'))
            )
            self.assertEqual(
                rendered,
                f'commit s2 author="Bob" timestamp={T} message="login payment"\n'
                f'commit s3 author="Alice" timestamp={T} message="payment login"\n',
            )
            self.assertEqual(set(output_view.lookups), {"s2", "s3"})
            self.assertLessEqual(len(output_view.lookups), 3 * len(output_view.allowed))
            author_view = NoScan(data, frozenset(("s1", "s3")))
            self.assertEqual(
                ids(search_author(author_view, authors, "Alice")), ("s1", "s3")
            )
            absent = NoScan(data, frozenset())
            self.assertEqual(search_keywords(absent, keywords, "missing login"), ())
            self.assertEqual(search_author(absent, authors, "Nobody"), ())
            self.assertEqual(absent.lookups, [])

    def test_normal_candidate_order_no_kahn_or_store_scan(self):
        commits, keywords, authors = fixtures()

        class NormalView(Repository):
            @property
            def commits(self):
                return self.query_view

            @property
            def keyword_index(self):
                return keywords

            @property
            def author_index(self):
                return authors

        for hidden_count in (0, 10000):
            data = dict(commits)
            data.update(
                {
                    f"hidden{i}": Commit(f"hidden{i}", "other", "Other", T, (), 5 + i)
                    for i in range(hidden_count)
                }
            )
            repo = NormalView()
            repo.init("A")
            with patch(
                "mini_git.algorithms.topological_order",
                side_effect=AssertionError("Kahn"),
            ):
                for line, allowed, expected in [
                    ('SEARCH "payment login"', ("s2", "s3"), ("s2", "s3")),
                    ("SEARCH --author=Alice", ("s1", "s3"), ("s1", "s3")),
                    ("SEARCH missing", (), ()),
                    ("SEARCH --author=Nobody", (), ()),
                ]:
                    repo.query_view = NoScan(data, frozenset(allowed))
                    self.assertEqual(
                        ids(execute_command(repo, parse_command(line)).commits),
                        expected,
                    )
                    self.assertEqual(set(repo.query_view.lookups), set(allowed))

                    self.assertLessEqual(len(repo.query_view.lookups), len(allowed))
            direct = NoScan(data, frozenset(("s2", "s3")))
            self.assertEqual(
                ids(search_keywords(direct, keywords, "payment", order=creation_order)),
                ("s2", "s3"),
            )
            self.assertLessEqual(len(direct.lookups), 2)

    def test_generic_search_keeps_inverse_equal_and_variable_hash_order(self):
        nodes = [
            Commit("long-parent", "x", "A", T, (), 9),
            Commit("a!", "x", "A", T, ("long-parent",), 1),
            Commit("a", "x", "A", T, (), 1),
            Commit("a->x", "x", "A", T, ("a!",), 2),
        ]
        graph = MappingProxyType({node.hash: node for node in reversed(nodes)})
        posting = frozenset(graph)
        expected = ("a", "long-parent", "a!", "a->x")
        self.assertEqual(ids(search_keywords(graph, {"x": posting}, "x")), expected)
        self.assertEqual(ids(search_author(graph, {"A": posting}, "A")), expected)
        fake = SimpleNamespace(
            commits=graph,
            keyword_index={"x": posting},
            author_index={"A": posting},
            _require_init=lambda: None,
        )
        for line in ("LOG", "SEARCH x", "SEARCH --author=A"):
            self.assertEqual(
                ids(execute_command(fake, parse_command(line)).commits), expected
            )

    def test_unicode_lower_is_not_casefold_or_normalization(self):
        r = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
        r.init(" 한 글 ")
        a = r.commit("Straße STRASSE café cafe\u0301 I İ")
        self.assertEqual(
            set(r.keyword_index),
            {"straße", "strasse", "café", "cafe\u0301", "i", "i\u0307"},
        )
        self.assertEqual(
            ids(search_keywords(r.commits, r.keyword_index, "STRAẞE")), (a.hash,)
        )
        self.assertEqual(search_author(r.commits, r.author_index, "한 글"), ())
        self.assertEqual(
            ids(search_author(r.commits, r.author_index, " 한 글 ")), (a.hash,)
        )
        self.assertEqual(search_keywords(r.commits, r.keyword_index, "strass"), ())

    def test_postings_multi_parent_creation_and_readonly_state(self):
        r = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
        r.init("A")
        a = r.commit("x x Y")
        r.branch("feature")
        b = r.commit("x z")
        r.switch("feature")
        c = r.commit("y")
        d = r._create_node("X y x", (b.hash, c.hash))
        self.assertEqual(
            dict(r.keyword_index),
            {
                "x": frozenset((a.hash, b.hash, d.hash)),
                "y": frozenset((a.hash, c.hash, d.hash)),
                "z": frozenset((b.hash,)),
            },
        )
        self.assertEqual(
            dict(r.author_index), {"A": frozenset((a.hash, b.hash, c.hash, d.hash))}
        )
        before = r.snapshot()
        self.assertEqual(
            ids(search_keywords(r.commits, r.keyword_index, "y x")), (a.hash, d.hash)
        )
        for line in [
            "SEARCH x",
            "SEARCH missing",
            "SEARCH --author=A",
            "LOG --sort-by=date",
            "LOG --sort-by=author",
        ]:
            execute_command(r, parse_command(line))
            self.assertIs(r.snapshot(), before)
        with self.assertRaises(TypeError):
            r.keyword_index["x"] = frozenset()
        with self.assertRaises(AttributeError):
            r.keyword_index["x"].add("new")
        self.assertEqual(r.commit("next").sequence, 5)

    def test_invalid_query_api_and_detached_immutable_search_result(self):
        commits, keywords, authors = fixtures()
        for value in ("", " ", "\t", "a\x00", None):
            with self.assertRaises(ModelError):
                search_keywords(commits, keywords, value)
            with self.assertRaises(ModelError):
                search_author(commits, authors, value)
        rows = [commits["s1"]]
        result = CommitListResult("SEARCH", rows)
        rows.clear()
        self.assertEqual(result.commits, (commits["s1"],))
        with self.assertRaises(FrozenInstanceError):
            result.verb = "LOG"
        with self.assertRaises(ModelError):
            CommitListResult("PATH", (commits["s1"],))
        self.assertEqual(format_result(CommitListResult("SEARCH")), "No matches\n")


@dataclass(frozen=True)
class Opaque:
    rank: int
    tag: int


class StableSort(unittest.TestCase):
    def test_exhaustive_small_opaque_keys_stability_and_identity(self):
        for size in range(6):
            for ranks in product(range(3), repeat=size):
                values = [Opaque(rank, i) for i, rank in enumerate(ranks)]

                expected = [x for rank in range(3) for x in values if x.rank == rank]
                before = list(values)
                for algorithm in (merge_sort, insertion_sort):
                    actual = algorithm(values, key=lambda x: x.rank)
                    self.assertEqual(actual, expected)
                    self.assertEqual(values, before)
                    self.assertTrue(all(a is b for a, b in zip(actual, expected)))
                    self.assertIsNot(actual, values)

    def test_empty_single_sorted_reverse_duplicates_and_unicode(self):
        for values, expected in [
            ([], []),
            ([1], [1]),
            ([1, 2, 3], [1, 2, 3]),
            ([3, 2, 1], [1, 2, 3]),
            ([2, 1, 2, 1], [1, 1, 2, 2]),
            (["한", "a", "A", "é", "a"], ["A", "a", "a", "é", "한"]),
        ]:
            for algorithm in (merge_sort, insertion_sort):
                self.assertEqual(algorithm(values), expected)

    def test_key_only_less_than_and_merge_key_evaluation_once(self):
        class Key:
            def __init__(self, value):
                self.value = value

            def __lt__(self, other):
                return self.value < other.value

            def __le__(self, other):
                raise AssertionError("key <= not needed")

        values = [Opaque(2, 0), Opaque(1, 1), Opaque(2, 2), Opaque(1, 3)]
        calls = []

        def key(x):
            calls.append(x.tag)
            return Key(x.rank)

        self.assertEqual([x.tag for x in merge_sort(values, key=key)], [1, 3, 0, 2])
        self.assertEqual(calls, [0, 1, 2, 3])
        self.assertEqual([x.tag for x in insertion_sort(values, key=key)], [1, 3, 0, 2])

    def test_sorted_log_pure_keys_override_parent_precedence(self):
        nodes = [
            Commit("parent", "p", "Z", "2026-10-07T00:00:00.000000Z", (), 1),
            Commit("child", "c", "A", T, ("parent",), 2),
            Commit("root", "r", "A", T, (), 3),
            Commit("unicode", "u", "한", T, (), 4),
        ]
        fake = SimpleNamespace(
            commits=MappingProxyType({n.hash: n for n in nodes}),
            _require_init=lambda: None,
        )
        self.assertEqual(
            ids(execute_command(fake, parse_command("LOG")).commits),
            ("parent", "child", "root", "unicode"),
        )
        self.assertEqual(
            ids(execute_command(fake, parse_command("LOG --sort-by=date")).commits),
            ("child", "root", "unicode", "parent"),
        )
        self.assertEqual(
            ids(execute_command(fake, parse_command("LOG --sort-by=author")).commits),
            ("child", "root", "parent", "unicode"),
        )

    def test_actual_reverse_equal_clock_and_cross_branch_log(self):
        ticks = iter(
            [
                datetime(2026, 10, 8, tzinfo=timezone.utc),
                datetime(2026, 10, 6, tzinfo=timezone.utc),
                datetime(2026, 10, 6, tzinfo=timezone.utc),
            ]
        )
        r = Repository(clock=lambda: next(ticks))
        r.init("A")
        a = r.commit("root")
        r.branch("other")
        b = r.commit("child")
        r.switch("other")
        c = r.commit("branch")
        before = r.snapshot()
        self.assertEqual(
            ids(execute_command(r, parse_command("LOG --sort-by=date")).commits),
            (b.hash, c.hash, a.hash),
        )
        self.assertEqual(
            ids(execute_command(r, parse_command("LOG --sort-by=author")).commits),
            (a.hash, b.hash, c.hash),
        )
        self.assertIs(r.snapshot(), before)


class IntegratedP4(unittest.TestCase):
    def test_empty_syntax_gate_and_future_guards_keep_allocator(self):
        r = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
        for source, expected in [
            ("SEARCH --Author=A", "Invalid args"),
            ("LOG --sort-by=Date", "Invalid args"),
            ("SEARCH x", "Repository not initialized"),
            ("LOG --sort-by=date", "Repository not initialized"),
            ("DIFF x y", 'File not found: "x"'),
        ]:
            with self.assertRaises(ModelError) as caught:
                execute_command(r, parse_command(source))
            self.assertEqual(str(caught.exception), expected)
        r.init("A")
        before = r.snapshot()
        for source, expected in [
            ("SEARCH x", "No matches\n"),
            ("SEARCH --author=A", "No matches\n"),
            ("LOG --sort-by=date", "No commits\n"),
            ("LOG --sort-by=author", "No commits\n"),
        ]:
            self.assertEqual(
                format_result(execute_command(r, parse_command(source))), expected
            )
            self.assertIs(r.snapshot(), before)
        self.assertEqual(r.commit("next").sequence, 1)

    def test_exact_unicode_query_transcript_and_next_commit(self):
        r = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
        out = io.StringIO()
        err = io.StringIO()
        h = "c0000000000000001"
        p = "mini-git> "
        source = 'SEARCH --Author=A\nINIT "한 글"\nSEARCH x\nCOMMIT "Login login, 한"\nSEARCH LOGIN\nSEARCH "LOGIN 한 LOGIN"\nSEARCH --author="한 글"\nSEARCH --author=" 한 글 "\nLOG --sort-by=date\nEXIT\n'
        row = f'commit {h} author="\\ud55c \\uae00" timestamp={T} message="Login login, \\ud55c"\n'
        expected = (
            p * 2
            + 'Initialized repository.\nCurrent branch: "main"\nCurrent user: "\\ud55c \\uae00"\n'
            + p
            + "No matches\n"
            + p
            + f'Committed {h} on "main": "Login login, \\ud55c"\n'
            + (p + row) * 3
            + p
            + "No matches\n"
            + p
            + row
            + p
        )
        self.assertEqual(
            run_repl(stdin=io.StringIO(source), stdout=out, stderr=err, repository=r),
            None,
        )
        self.assertEqual(out.getvalue(), expected)
        self.assertEqual(err.getvalue(), "Invalid args\n")
        self.assertEqual(r.commit("after").sequence, 2)

    def test_actual_process_ascii_rows_and_quiet_import(self):
        path = Path(__file__).resolve().parents[1] / "main.py"
        result = subprocess.run(
            [sys.executable, str(path)],
            input="INIT A\nSEARCH x\nLOG --sort-by=author\nCOMMIT x\nSEARCH X\nQUIT\n",
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertIn("No matches\nmini-git> No commits\n", result.stdout)
        self.assertIn('commit c0000000000000001 author="A" timestamp=', result.stdout)
        quiet = subprocess.run(
            [sys.executable, "-c", "import main"],
            text=True,
            capture_output=True,
            cwd=path.parent,
        )
        self.assertEqual((quiet.returncode, quiet.stdout, quiet.stderr), (0, "", ""))


class LiteralIndexedSearch(unittest.TestCase):
    def test_literal_queries_use_keyword_postings_and_preserve_and_lower(self):
        repo = Repository()
        repo.init("Alice")
        first = repo.commit("--fix --author=Bob -- PAYMENT login")
        second = repo.commit("--fix payment")
        before = repo.snapshot()
        for query, expected in (
            ("--fix", (first.hash, second.hash)),
            ("--author=Bob", (first.hash,)),
            ("--", (first.hash,)),
            ("--FIX PAYMENT payment LOGIN", (first.hash,)),
            ("--fix missing", ()),
        ):
            with self.subTest(query=query):
                result = execute_command(
                    repo, parse_command('SEARCH -- "' + query + '"')
                )
                self.assertIsInstance(result, CommitListResult)
                self.assertEqual(ids(result.commits), expected)
                self.assertIs(repo.snapshot(), before)
        self.assertEqual(
            ids(execute_command(repo, parse_command("SEARCH --author=Bob")).commits),
            (),
        )

    def test_literal_search_never_scans_or_reads_non_candidates(self):
        node = Commit("hit", "--author=Bob", "Alice", T, (), 1)
        view = NoScan({"hit": node}, {"hit"})
        repo = SimpleNamespace(
            commits=view,
            keyword_index={"--author=bob": frozenset(("hit",))},
            _require_init=lambda: None,
        )
        result = execute_command(repo, parse_command("SEARCH -- --author=Bob"))
        self.assertEqual(ids(result.commits), ("hit",))
        self.assertEqual(set(view.lookups), {"hit"})


if __name__ == "__main__":
    unittest.main()
