"""P3 external immutable graph fixtures and direct graph query acceptance."""

import io
import random
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from itertools import combinations, permutations
from types import MappingProxyType
from unittest.mock import patch

from test_model import full

from mini_git.algorithms import (
    ancestors,
    creation_order,
    shortest_path,
    topological_order,
)
from mini_git.cli import execute_command, run_repl
from mini_git.cli_protocol import (
    CommitListResult,
    PathResult,
    format_result,
    parse_command,
)
from mini_git.repository import Commit, ModelError, Repository

T = "2026-10-06T00:00:00.000000Z"


def view(entries):
    return MappingProxyType(
        {
            h: Commit(h, "msg " + h, "한 글" if n % 2 else "Z", T, p, n)
            for h, p, n in entries
        }
    )


def oracle(g, start, end):
    edges = {h: set() for h in g}
    for h, c in g.items():
        for p in c.parents:
            edges[h].add(p)
            edges[p].add(h)
    paths = []

    def visit(path):
        if path[-1] == end:
            paths.append(tuple(path))
            return
        for nxt in edges[path[-1]]:
            if nxt not in path:
                visit(path + [nxt])

    visit([start])
    return min(paths, key=lambda p: (len(p), "->".join(p))) if paths else None


class Graph(unittest.TestCase):
    def test_generic_ready_min_against_direct_parent_reference(self):
        def reference(graph, candidates):
            remaining = set(candidates)
            emitted = set()
            output = []
            while remaining:
                ready = [
                    h
                    for h in remaining
                    if all(
                        p not in candidates or p in emitted for p in graph[h].parents
                    )
                ]
                if not ready:
                    raise ValueError("Graph must be acyclic")
                chosen = min(ready, key=lambda h: (graph[h].sequence, h))
                output.append(graph[chosen])
                remaining.remove(chosen)
                emitted.add(chosen)
            return tuple(output)

        dynamic = view(
            [
                ("z", (), 9),
                ("a", ("z",), 1),
                ("a!", (), 4),
                ("aa", ("a",), 2),
                ("한", (), 4),
            ]
        )
        for candidates in permutations(("a", "aa", "a!", "한")):
            actual = topological_order(dynamic, candidates)
            self.assertEqual(actual, reference(dynamic, set(candidates)))
            self.assertTrue(all(c is dynamic[c.hash] for c in actual))
        for seed in range(10):
            rng = random.Random(seed)
            hashes = tuple(f"n{i}" for i in range(80))
            graph = view(
                [
                    (
                        h,
                        tuple(p for p in hashes[:i] if rng.randrange(20) == 0),
                        rng.randrange(1, 12),
                    )
                    for i, h in enumerate(hashes)
                ]
            )
            for candidates in (hashes, hashes[::-1], hashes[::2], ()):
                self.assertEqual(
                    topological_order(graph, candidates),
                    reference(graph, set(candidates)),
                )
            self.assertEqual(topological_order(graph), reference(graph, set(hashes)))
        wide = view(
            [
                (h, (), 1)
                for h in ("a", "a!", "aa", "한") + tuple(f"w{i}" for i in range(256))
            ]
        )
        self.assertEqual(topological_order(wide), reference(wide, set(wide)))

    def test_empty_cycles_induced_edges_and_missing_candidates(self):
        self.assertEqual(topological_order(view([])), ())
        graph = view([("x", ("y",), 1), ("y", ("x",), 2), ("ok", (), 3)])
        for candidates in (None, ("x", "y"), ("ok", "x", "y")):
            with self.assertRaises(ValueError) as caught:
                topological_order(graph, candidates)
            self.assertEqual(str(caught.exception), "Graph must be acyclic")
        self.assertEqual(topological_order(graph, ("x",)), (graph["x"],))
        self.assertEqual(topological_order(graph, ()), ())
        with self.assertRaises(KeyError) as caught:
            topological_order(graph, ("missing",))
        self.assertEqual(caught.exception.args, ("missing",))
        absent_parent = view([("child", ("outside",), 1)])
        self.assertEqual(topological_order(absent_parent), (absent_parent["child"],))

    def test_roots_chain_branch_diamond_disconnected_same(self):
        g = view(
            [
                ("r", (), 1),
                ("a", ("r",), 2),
                ("b", ("r",), 3),
                ("d", ("a", "b"), 4),
                ("isolated", (), 5),
            ]
        )
        self.assertEqual(
            tuple(c.hash for c in topological_order(g)),
            ("r", "a", "b", "d", "isolated"),
        )
        self.assertEqual(tuple(c.hash for c in ancestors(g, "d")), ("r", "a", "b"))
        self.assertEqual(ancestors(g, "r"), ())
        self.assertEqual(shortest_path(g, "a", "b"), ("a", "d", "b"))
        self.assertEqual(shortest_path(g, "r", "r"), ("r",))
        self.assertIsNone(shortest_path(g, "d", "isolated"))

    def test_availability_induced_order_and_sequence_ties(self):
        g = view([("r", (), 9), ("a", ("r",), 1), ("b", (), 4), ("c", ("a",), 2)])
        self.assertEqual(
            tuple(c.hash for c in topological_order(g)), ("b", "r", "a", "c")
        )
        self.assertEqual(
            tuple(c.hash for c in topological_order(g, ("c", "a", "b"))),
            ("a", "c", "b"),
        )
        self.assertEqual(tuple(c.hash for c in ancestors(g, "c")), ("r", "a"))
        equal = view([("z", (), 1), ("a", (), 1), ("c", ("a", "z"), 1)])
        self.assertEqual(
            tuple(c.hash for c in topological_order(equal)), ("a", "z", "c")
        )

    def test_candidate_mode_no_whole_scan(self):
        class Limited(dict):
            def __iter__(self):
                raise AssertionError("whole scan")

            def items(self):
                raise AssertionError("whole scan")

            def values(self):
                raise AssertionError("whole scan")

        g = Limited(view([("r", (), 1), ("a", ("r",), 2), ("b", (), 3)]))
        self.assertEqual(tuple(c.hash for c in topological_order(g, ("a",))), ("a",))

    def test_full_string_prefix_counterexamples(self):
        for alternative, expected in [("a0", "a"), ("a!", "a!")]:
            g = view(
                [
                    ("s", (), 1),
                    (alternative, ("s",), 2),
                    ("a", ("s",), 3),
                    ("t", (alternative, "a"), 4),
                ]
            )
            self.assertEqual(shortest_path(g, "s", "t"), ("s", expected, "t"))
        self.assertLess("s->a->t", "s->a0->t")
        self.assertLess("a", "a!")
        self.assertLess("s->a!->t", "s->a->t")
        g = view(
            [
                ("s", (), 1),
                ("a->x", ("s",), 2),
                ("a", ("s",), 3),
                ("x", ("a",), 4),
                ("t", ("a->x", "x"), 5),
            ]
        )
        self.assertEqual(shortest_path(g, "s", "t"), oracle(g, "s", "t"))

    def test_long_chain_is_iterative_in_both_directions(self):
        hashes = tuple(f"node{i}" for i in range(2500))
        g = view(
            [(h, (hashes[i - 1],) if i else (), i + 1) for i, h in enumerate(hashes)]
        )
        self.assertEqual(shortest_path(g, hashes[0], hashes[-1]), hashes)
        self.assertEqual(shortest_path(g, hashes[-1], hashes[0]), hashes[::-1])

    def test_embedded_separator_candidates_match_full_path_oracle(self):
        entries = [
            ("s", (), 1),
            ("a->x", ("s",), 2),
            ("a", ("s",), 3),
            ("a!", ("s",), 4),
            ("한", ("s",), 5),
            ("t", ("a->x", "a", "a!", "한"), 6),
            ("isolated", (), 7),
        ]
        for ordered in (entries, list(reversed(entries))):
            g = view([(h, tuple(reversed(p)), n) for h, p, n in ordered])
            for start in g:
                for end in g:
                    self.assertEqual(
                        shortest_path(g, start, end), oracle(g, start, end)
                    )

    def test_exhaustive_64_small_dags_all_1024_pairs(self):
        hashes = ("s", "a", "a!", "t")
        possible = tuple(combinations(range(4), 2))
        for mask in range(64):
            parents = [[] for _ in hashes]
            for bit, (parent, child) in enumerate(possible):
                if mask & (1 << bit):
                    parents[child].append(hashes[parent])
            g = view([(h, tuple(parents[i]), i + 1) for i, h in enumerate(hashes)])
            for start in hashes:
                for end in hashes:
                    self.assertEqual(
                        shortest_path(g, start, end),
                        oracle(g, start, end),
                        (mask, start, end),
                    )

    def test_three_parents_unicode_and_edge_permutations(self):
        entries = [
            ("s", (), 1),
            ("a", ("s",), 2),
            ("aa", ("s",), 3),
            ("한", ("s",), 4),
            ("t", ("a", "aa", "한"), 5),
        ]
        g = view(entries)
        reversed_g = view(
            list(reversed([(h, tuple(reversed(p)), n) for h, p, n in entries]))
        )
        self.assertEqual(
            tuple(c.hash for c in ancestors(g, "t")), ("s", "a", "aa", "한")
        )
        self.assertEqual(
            tuple(c.hash for c in topological_order(g)),
            tuple(c.hash for c in topological_order(reversed_g)),
        )
        for start in g:
            for end in g:
                self.assertEqual(shortest_path(g, start, end), oracle(g, start, end))
                self.assertEqual(
                    shortest_path(g, start, end), shortest_path(reversed_g, start, end)
                )

    def test_unknown_exact_order_and_syntax(self):
        g = view([("long", (), 1)])
        for a, b, expected in [
            ("missing", "other", "missing"),
            ("long", "other", "other"),
            ("lo", "long", "lo"),
        ]:
            with self.assertRaises(ModelError) as caught:
                shortest_path(g, a, b)
            self.assertEqual(
                str(caught.exception), 'Unknown commit: "' + expected + '"'
            )
        with self.assertRaisesRegex(ModelError, 'Unknown commit: "missing"'):
            ancestors(g, "missing")
        for invalid in ("", " ", "bad\x00", None, [], 1, True):
            for first, second in (("missing", invalid), (invalid, "missing")):
                with self.subTest(first=first, second=second):
                    with self.assertRaises(ModelError) as caught:
                        shortest_path(g, first, second)
                    self.assertEqual(str(caught.exception), "Invalid args")

    def test_normal_multi_parent_state_and_next_id(self):
        r = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
        r.init("A")
        root = r.commit("root")
        r.branch("dev")
        a = r.commit("a")
        r.switch("dev")
        b = r.commit("b")
        d = r._create_node("d", (a.hash, b.hash))
        before = full(r)
        for source in ("LOG", "ANCESTORS " + d.hash, "PATH " + a.hash + " " + b.hash):
            self.assertIsInstance(
                execute_command(r, parse_command(source)),
                (CommitListResult, PathResult),
            )
            self.assertEqual(full(r), before)
        self.assertEqual(
            tuple(c.hash for c in execute_command(r, parse_command("LOG")).commits),
            (root.hash, a.hash, b.hash, d.hash),
        )
        for source in (
            "PATH missing other",
            "PATH " + root.hash + " missing",
            "ANCESTORS missing",
        ):
            with self.assertRaises(ModelError):
                execute_command(r, parse_command(source))
            self.assertEqual(full(r), before)
        self.assertEqual(r.commit("next").hash, "c0000000000000005")
        self.assertEqual(before[-1], 5)

    def test_normal_generated_branches_merges_and_induced_subsets(self):
        for seed in range(8):
            rng = random.Random(seed)
            repo = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
            repo.init("A")
            repo.commit("match root")
            repo.branch("left")
            repo.branch("right")
            for i in range(15):
                repo.switch(rng.choice(("main", "left", "right")))
                if i % 3 == 0:
                    repo.merge(rng.choice(("main", "left", "right")))
                else:
                    repo.commit("match" if i % 2 else "other")
            graph = repo.commits
            hashes = tuple(graph)
            self.assertEqual(tuple(graph.values()), topological_order(graph))
            for _ in range(40):
                subset = frozenset(h for h in hashes if rng.randrange(2))
                self.assertEqual(
                    creation_order(graph, subset), topological_order(graph, subset)
                )
            expected_ancestors = {h: ancestors(graph, h) for h in hashes}
            before = full(repo)
            with (
                patch(
                    "mini_git.algorithms.topological_order",
                    side_effect=AssertionError("Kahn"),
                ),
                patch(
                    "mini_git.cli.topological_order", side_effect=AssertionError("Kahn")
                ),
            ):
                self.assertEqual(
                    execute_command(repo, parse_command("LOG")).commits,
                    tuple(graph.values()),
                )
                for h in hashes:
                    self.assertEqual(
                        execute_command(repo, parse_command("ANCESTORS " + h)).commits,
                        expected_ancestors[h],
                    )
                for source, subset in [
                    ("SEARCH match", repo.keyword_index["match"]),
                    ("SEARCH --author=A", repo.author_index["A"]),
                ]:
                    self.assertEqual(
                        execute_command(repo, parse_command(source)).commits,
                        creation_order(graph, subset),
                    )
            self.assertEqual(full(repo), before)

    def test_immutable_results_views_and_exact_unicode_rows(self):
        g = view([("root", (), 1)])
        rows = [g["root"]]
        result = CommitListResult("LOG", rows)
        rows.clear()
        self.assertEqual(result.commits, (g["root"],))
        path = ["root"]
        query = PathResult(path)
        path.append("other")
        self.assertEqual(query.path, ("root",))
        with self.assertRaises(FrozenInstanceError):
            result.verb = "PATH"
        with self.assertRaises(TypeError):
            g["x"] = g["root"]
        with self.assertRaises(FrozenInstanceError):
            g["root"].author = "other"
        self.assertEqual(
            format_result(result),
            'commit root author="\\ud55c \\uae00" timestamp='
            + T
            + ' message="msg root"\n',
        )
        for f in (
            lambda: CommitListResult("MERGE"),
            lambda: CommitListResult("PATH"),
            lambda: PathResult(()),
            lambda: CommitListResult("LOG", ("x",)),
        ):
            with self.assertRaises(ModelError):
                f()

    def test_empty_and_error_order_repl_exact_transcript(self):
        r = Repository(clock=lambda: datetime(2026, 10, 6, tzinfo=timezone.utc))
        out = io.StringIO()
        err = io.StringIO()
        h = "c0000000000000001"
        p = "mini-git> "
        source = (
            "PATH x\nLOG\nINIT A\nLOG\nPATH x y\nCOMMIT seed\nANCESTORS "
            + h
            + "\nPATH "
            + h
            + " "
            + h
            + "\nLOG\nPATH x y\nPATH "
            + h
            + " y\nANCESTORS x\nLOG --sort-by=date\nQUIT\n"
        )
        code = run_repl(stdin=io.StringIO(source), stdout=out, stderr=err, repository=r)
        expected = (
            p * 3
            + 'Initialized repository.\nCurrent branch: "main"\nCurrent user: "A"\n'
            + p
            + "No commits\n"
            + p * 2
            + f'Committed {h} on "main": "seed"\n'
            + p
            + "No ancestors\n"
            + p
            + f"Path: {h}\n"
            + p
            + f'commit {h} author="A" timestamp={T} message="seed"\n'
            + p * 4
            + f'commit {h} author="A" timestamp={T} message="seed"\n'
            + p
        )
        self.assertEqual(
            (code, out.getvalue(), err.getvalue()),
            (
                None,
                expected,
                'Invalid args\nRepository not initialized\nUnknown commit: "x"\nUnknown commit: "x"\n'
                'Unknown commit: "y"\nUnknown commit: "x"\n',
            ),
        )
        self.assertEqual(r.next_sequence, 2)


if __name__ == "__main__":
    unittest.main()
