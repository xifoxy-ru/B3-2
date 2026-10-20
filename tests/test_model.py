"""P1 contract tests: independent expected metadata and full-state preservation."""

import json
import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from mini_git.repository import (
    MAX_SEQUENCE,
    Commit,
    ModelError,
    Repository,
)

T = datetime(2026, 10, 6, 1, 2, 3, 456, timezone.utc)
TS = "2026-10-06T01:02:03.000456Z"
H1, H2, H3, H4 = (
    "c0000000000000001",
    "c0000000000000002",
    "c0000000000000003",
    "c0000000000000004",
)


def full(repo):
    """Detach every observable field for rejection comparisons and explicit oracles."""
    return snapshot_values(repo)


def snapshot_values(s):
    """Detach current fields, including postings and immutable node metadata."""
    return (
        s.user,
        s.head,
        dict(s.branches),
        {
            key: (c.hash, c.message, c.author, c.timestamp, c.parents, c.sequence)
            for key, c in s.commits.items()
        },
        {k: frozenset(v) for k, v in s.keyword_index.items()},
        {k: frozenset(v) for k, v in s.author_index.items()},
        s.next_sequence,
    )


class ModelTests(unittest.TestCase):
    def repo(self, author="Alice", **kwargs):
        r = Repository(clock=lambda: T, **kwargs)
        r.init(author)
        return r

    def reject(self, repo, text, operation, *args, exception=ModelError):
        before = full(repo)
        with self.assertRaises(exception) as caught:
            operation(*args)
        self.assertEqual(str(caught.exception), text)
        self.assertEqual(full(repo), before)

    def test_uninitialized_and_value_precedence(self):
        r = Repository(clock=lambda: T)
        self.assertEqual(full(r), (None, None, {}, {}, {}, {}, 1))
        for op in (r.commit, r.branch, r.switch):
            self.reject(r, "Repository not initialized", op, "x")
            self.reject(r, "Invalid args", op, "")
        self.reject(r, "Invalid args", r._create_node, "m", [None])
        self.reject(r, "Repository not initialized", r._create_node, "m", ["missing"])
        self.assertEqual(r.next_sequence, 1)

    def test_init_unborn_and_reinit(self):
        r = self.repo(" Alice 한 글 ")
        self.assertEqual(
            full(r), (" Alice 한 글 ", "main", {"main": None}, {}, {}, {}, 1)
        )
        self.reject(r, "Repository already initialized", r.init, "Bob")
        self.reject(r, "Invalid args", r.init, "\t")
        self.reject(r, 'Branch already exists: "main"', r.branch, "main")
        self.reject(r, "No commits yet", r.branch, "feature")
        before = full(r)
        r.switch("main")
        self.assertEqual(full(r), before)
        self.assertEqual(r.commit("seed").hash, H1)

    def test_root_chain_and_complete_expected_state(self):
        r = self.repo()
        a = r.commit("Login login, LOGIN")
        b = r.commit("login payment")
        self.assertEqual(
            full(r),
            (
                "Alice",
                "main",
                {"main": H2},
                {
                    H1: (H1, "Login login, LOGIN", "Alice", TS, (), 1),
                    H2: (H2, "login payment", "Alice", TS, (H1,), 2),
                },
                {
                    "login": frozenset({H1, H2}),
                    "login,": frozenset({H1}),
                    "payment": frozenset({H2}),
                },
                {"Alice": frozenset({H1, H2})},
                3,
            ),
        )
        self.assertEqual(a.parents, ())
        self.assertEqual(b.parents, (H1,))

    def test_divergent_branches_and_case_sensitive_names(self):
        r = self.repo()
        root = r.commit("root")
        old_values = full(r)
        for branch in ("Feature", "feature", "--author=x"):
            r.branch(branch)
        r.switch("Feature")
        feature = r.commit("feature")
        r.switch("main")
        main = r.commit("main")
        self.assertEqual(
            dict(r.branches),
            {"main": H3, "Feature": H2, "feature": H1, "--author=x": H1},
        )
        self.assertEqual(feature.parents, (H1,))
        self.assertEqual(main.parents, (H1,))
        self.assertEqual(r.commits[H1].parents, ())
        self.assertEqual(root, r.commits[H1])
        self.assertEqual(old_values[2], {"main": H1})
        self.assertEqual(set(old_values[3]), {H1})
        self.assertEqual(old_values[3][H1][4], ())
        before = full(r)
        r.switch("main")
        self.assertEqual(full(r), before)
        self.reject(r, 'Unknown branch: "MAIN"', r.switch, "MAIN")
        self.reject(r, 'Branch already exists: "Feature"', r.branch, "Feature")
        self.assertEqual(r.commit("next").hash, H4)

    def test_general_creation_zero_one_three_parents_and_dag(self):
        r = self.repo()
        a = r._create_node("a", [])
        b = r._create_node("b", [a.hash])
        c = r._create_node("c", [])
        supplied = [c.hash, a.hash, b.hash]
        d = r._create_node("d", supplied)
        supplied.clear()
        self.assertEqual(d.parents, (H3, H1, H2))
        self.assertEqual(
            {h: node.parents for h, node in r.commits.items()},
            {H1: (), H2: (H1,), H3: (), H4: (H3, H1, H2)},
        )
        for node in r.commits.values():
            for parent in node.parents:
                self.assertIn(parent, r.commits)
                self.assertLess(r.commits[parent].sequence, node.sequence)

    def test_unknown_duplicate_parent_errors_and_continuation(self):
        r = self.repo()
        r.commit("a")
        self.reject(r, 'Unknown commit: "missing"', r._create_node, "bad", ["missing"])
        self.reject(r, "Invalid args", r._create_node, "bad", [H1, H1])
        self.reject(r, "Invalid args", r._create_node, "bad", H1)
        self.reject(
            r,
            "Unknown commit: " + json.dumps('한 "x"', ensure_ascii=True),
            r._create_node,
            "bad",
            ['한 "x"'],
        )
        self.assertEqual(r.commit("good").hash, H2)

    def test_immutable_commit_and_live_repository_collections(self):
        supplied = ["p"]
        node = Commit("fixture", "m", "A", TS, supplied, 1)
        supplied.clear()
        self.assertEqual(node.parents, ("p",))
        with self.assertRaises(FrozenInstanceError):
            node.message = "changed"
        with self.assertRaises(TypeError):
            node.parents[0] = "changed"
        r = self.repo()
        first = r.commit("token")
        branches, commits = r.branches, r.commits
        keywords, authors = r.keyword_index, r.author_index
        posting, author_posting = keywords["token"], authors["Alice"]
        detached = full(r)
        r.branch("other")
        r.switch("other")
        second = r.commit("token new")
        self.assertIs(r.branches, branches)
        self.assertIs(r.commits, commits)
        self.assertIs(r.keyword_index, keywords)
        self.assertIs(r.author_index, authors)
        self.assertIs(keywords["token"], posting)
        self.assertIs(authors["Alice"], author_posting)
        self.assertEqual(posting, {first.hash, second.hash})
        self.assertEqual(author_posting, {first.hash, second.hash})
        self.assertEqual(branches, {"main": first.hash, "other": second.hash})
        self.assertEqual(detached[2], {"main": first.hash})
        self.assertEqual(detached[4], {"token": frozenset({first.hash})})
        with self.assertRaises(FrozenInstanceError):
            commits[first.hash].author = "Bob"

    def test_preparation_token_failure_preserves_commit_and_merge_state(self):
        for merging in (False, True):
            with self.subTest(merging=merging):
                r = self.repo()
                r.commit("seed")
                r.branch("other")
                r.commit("main")
                r.switch("other")
                r.commit("other")
                r.switch("main")
                operation = (
                    (lambda: r.merge("other"))
                    if merging
                    else (lambda: r.commit("new token"))
                )
                with patch(
                    "mini_git.repository.message_tokens",
                    side_effect=RuntimeError("tokens broke"),
                ):
                    self.reject(r, "tokens broke", operation, exception=RuntimeError)
                node = operation()
                self.assertEqual(
                    (node.hash, node.sequence, r.next_sequence), (H4, 4, 5)
                )
                self.assertEqual(node.parents, (H2, H3) if merging else (H2,))

    def test_exact_author_postings_and_token_punctuation(self):
        for author in ("Alice", "alice", " Alice ", "한 글"):
            r = self.repo(author)
            r.commit("A a A a, a,")
            self.assertEqual(dict(r.author_index), {author: frozenset({H1})})
            self.assertEqual(
                dict(r.keyword_index), {"a": frozenset({H1}), "a,": frozenset({H1})}
            )
            self.assertEqual(r.commits[H1].author, author)

    def test_invalid_values_and_escaped_names_preserved(self):
        r = self.repo()
        for invalid in (None, 4, True, [], "", "  ", "\x00x", "x\x7f", "x\x85", "x\t"):
            for op in (r.init, r.branch, r.switch, r.commit):
                self.reject(r, "Invalid args", op, invalid)
        r.commit("seed")
        name = ' 한 글 " \\ Name '
        r.branch(name)
        r.switch(name)
        self.assertEqual(r.head, name)
        self.reject(
            r,
            "Branch already exists: " + json.dumps(name, ensure_ascii=True),
            r.branch,
            name,
        )
        self.reject(
            r,
            "Unknown branch: " + json.dumps('없는 "\\', ensure_ascii=True),
            r.switch,
            '없는 "\\',
        )
        self.assertEqual(r.commit("  Keep CASE  ").message, "  Keep CASE  ")

    def test_exhaustion_boundary_and_target_precedence(self):
        r = self.repo(allocator_start=MAX_SEQUENCE)
        last = r.commit("last")
        self.assertEqual(last.hash, "cffffffffffffffff")
        self.assertEqual(last.sequence, MAX_SEQUENCE)
        self.assertEqual(r.next_sequence, MAX_SEQUENCE + 1)
        self.reject(r, "Hash space exhausted", r.commit, "extra")
        self.reject(
            r, 'Unknown commit: "missing"', r._create_node, "extra", ["missing"]
        )
        self.reject(r, "Invalid args", r._create_node, "extra", [last.hash, last.hash])
        r.branch("tip")
        before = full(r)
        r.switch("main")
        self.assertEqual(full(r), before)
        for start in (0, -1, True, 1.0, MAX_SEQUENCE + 2):
            with self.assertRaises(ModelError):
                Repository(allocator_start=start)

    def test_clock_duplicate_retrograde_and_timezone_normalization(self):
        times = iter(
            [T, T, T - timedelta(days=1), T.astimezone(timezone(timedelta(hours=9)))]
        )
        r = Repository(clock=lambda: next(times))
        r.init("A")
        nodes = [r.commit("m") for _ in range(4)]
        self.assertEqual([c.sequence for c in nodes], [1, 2, 3, 4])
        self.assertEqual(
            [c.timestamp for c in nodes], [TS, TS, "2026-10-05T01:02:03.000456Z", TS]
        )

    def test_clock_failure_has_no_publication_or_id_loss(self):
        outcomes = iter(
            [T, RuntimeError("clock broke"), datetime(2026, 1, 1), "bad", T]
        )

        def clock():
            result = next(outcomes)
            if isinstance(result, Exception):
                raise result
            return result

        r = Repository(clock=clock)
        r.init("A")
        r.commit("seed")
        self.reject(r, "clock broke", r.commit, "new token", exception=RuntimeError)
        for _ in range(2):
            self.reject(
                r,
                "Clock must return a timezone-aware datetime",
                r.commit,
                "new token",
                exception=ValueError,
            )
        self.assertEqual(r.commit("good").hash, H2)
        self.assertNotIn("new", r.keyword_index)

    def test_staging_failure_keeps_all_state_and_identifier(self):
        r = self.repo()
        r.commit("seed")
        with patch(
            "mini_git.repository.message_tokens",
            side_effect=RuntimeError("staging broke"),
        ):
            self.reject(
                r, "staging broke", r.commit, "unpublished", exception=RuntimeError
            )
        self.assertEqual(r.commit("published").hash, H2)
        self.assertNotIn("unpublished", r.keyword_index)

    def test_rejected_targets_do_not_consume_clock(self):
        calls = []

        def clock():
            calls.append(1)
            return T

        r = Repository(clock=clock, allocator_start=MAX_SEQUENCE + 1)
        r.init("A")
        self.reject(r, "Hash space exhausted", r.commit, "x")
        self.reject(r, 'Unknown commit: "unknown"', r._create_node, "x", ["unknown"])
        self.assertEqual(calls, [])

    def test_quiet_import_without_state_instantiation_or_stdin(self):
        program = """import sys, builtins
class Guard:
    def __getattr__(self, name): raise AssertionError("stdin accessed")
sys.stdin = Guard()
import main
from mini_git import cli, algorithms, repository
assert not any(isinstance(value, repository.Repository) for module in (main, cli, algorithms, repository) for value in vars(module).values())
"""
        result = subprocess.run(
            [sys.executable, "-c", program], capture_output=True, text=True
        )
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
