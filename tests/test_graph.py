"""P3 external immutable graph fixtures and direct graph query acceptance."""

import io
import random
import unittest
from collections import deque
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from itertools import combinations
from types import MappingProxyType
from unittest.mock import patch

from test_model import full

from mini_git.algorithms import (
    ancestors,
    creation_order,
    shortest_path,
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


def commit_id(sequence):
    return f"c{sequence:016x}"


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
    def test_roots_chain_branch_diamond_disconnected_same(self):
        root, left, right, merge, isolated = map(commit_id, range(1, 6))
        g = view(
            [
                (root, (), 1),
                (left, (root,), 2),
                (right, (root,), 3),
                (merge, (left, right), 4),
                (isolated, (), 5),
            ]
        )
        self.assertEqual(
            tuple(c.hash for c in ancestors(g, merge)), (root, left, right)
        )
        self.assertEqual(ancestors(g, root), ())
        self.assertEqual(shortest_path(g, left, right), (left, root, right))
        self.assertEqual(shortest_path(g, root, root), (root,))
        self.assertIsNone(shortest_path(g, merge, isolated))

    def test_candidate_mode_no_whole_scan(self):
        class Limited(dict):
            def __iter__(self):
                raise AssertionError("whole scan")

            def items(self):
                raise AssertionError("whole scan")

            def values(self):
                raise AssertionError("whole scan")

        g = Limited(view([("r", (), 1), ("a", ("r",), 2), ("b", (), 3)]))
        self.assertEqual(creation_order(g, ("b", "a")), (g["a"], g["b"]))
        self.assertEqual(creation_order(g, ()), ())

    def test_path_chooses_the_lowest_id_in_the_shortest_layer(self):
        root, low, high, merge, tip = map(commit_id, (1, 10, 16, 255, 256))
        g = view(
            [
                (root, (), 1),
                (low, (root,), 10),
                (high, (root,), 16),
                (merge, (high, low), 255),
                (tip, (merge,), 256),
            ]
        )
        self.assertEqual(shortest_path(g, tip, root), (tip, merge, low, root))
        self.assertEqual(shortest_path(g, root, tip), (root, low, merge, tip))

    def test_long_chain_is_iterative_in_both_directions(self):
        hashes = tuple(map(commit_id, range(1, 2501)))
        g = view(
            [(h, (hashes[i - 1],) if i else (), i + 1) for i, h in enumerate(hashes)]
        )
        self.assertEqual(shortest_path(g, hashes[0], hashes[-1]), hashes)
        self.assertEqual(shortest_path(g, hashes[-1], hashes[0]), hashes[::-1])

    def test_path_stops_bfs_when_the_start_is_discovered(self):
        root, first, tail, tip = map(commit_id, range(1, 5))
        g = view(
            [
                (root, (), 1),
                (first, (root,), 2),
                (tail, (root,), 3),
                (tip, (tail,), 4),
            ]
        )
        visited = []

        class RecordingQueue(deque):
            def popleft(self):
                node = super().popleft()
                visited.append(node)
                return node

        with patch("mini_git.algorithms.deque", RecordingQueue):
            self.assertEqual(shortest_path(g, first, root), (first, root))
        self.assertEqual(visited, [root])

    def test_exhaustive_64_small_dags_all_1024_pairs(self):
        hashes = tuple(map(commit_id, range(1, 5)))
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

    def test_three_parents_and_edge_permutations(self):
        root, left, right, other, merge = map(commit_id, range(1, 6))
        entries = [
            (root, (), 1),
            (left, (root,), 2),
            (right, (root,), 3),
            (other, (), 4),
            (merge, (left, right, other), 5),
        ]
        g = view(entries)
        reversed_g = view(
            list(reversed([(h, tuple(reversed(p)), n) for h, p, n in entries]))
        )
        self.assertEqual(
            tuple(c.hash for c in ancestors(g, merge)), (root, left, right, other)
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
        r.switch("main")
        d = r.merge("dev")
        self.assertEqual(d.parents, (a.hash, b.hash))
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
            for _ in range(40):
                subset = frozenset(h for h in hashes if rng.randrange(2))
                expected = tuple(node for node in graph.values() if node.hash in subset)
                self.assertEqual(creation_order(graph, subset), expected)
            before = full(repo)
            self.assertEqual(
                execute_command(repo, parse_command("LOG")).commits,
                tuple(graph.values()),
            )
            for h in hashes:
                reachable = set(graph[h].parents)
                for node in reversed(tuple(graph.values())):
                    if node.hash in reachable:
                        reachable.update(node.parents)
                expected = tuple(
                    node for node in graph.values() if node.hash in reachable
                )
                self.assertEqual(
                    execute_command(repo, parse_command("ANCESTORS " + h)).commits,
                    expected,
                )
            for source, subset in [
                ("SEARCH match", repo.keyword_index["match"]),
                ("SEARCH --author=A", repo.author_index["A"]),
            ]:
                expected = tuple(node for node in graph.values() if node.hash in subset)
                self.assertEqual(
                    execute_command(repo, parse_command(source)).commits, expected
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
            + f'Committed {h[-6:]} on "main": "seed"\n'
            + p
            + "No ancestors\n"
            + p
            + f"Path: {h[-6:]}\n"
            + p
            + f'commit {h[-6:]} author="A" branch="main" timestamp={T} message="seed"\n'
            + p * 4
            + f'commit {h[-6:]} author="A" branch="main" timestamp={T} message="seed"\n'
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
