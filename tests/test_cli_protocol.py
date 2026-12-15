"""Public protocol construction, validation and immutable result contracts."""

import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError

from test_model import full

from mini_git import cli, cli_protocol
from mini_git.repository import Commit, ModelError, Repository


class CommandProtocol(unittest.TestCase):
    def test_protocol_import_and_use_are_quiet(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "from mini_git.cli_protocol import parse_command; "
                "assert parse_command('LOG --sort-by=date').arguments == "
                "('--sort-by=date',)",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual((proc.returncode, proc.stdout, proc.stderr), (0, "", ""))

    def test_caller_data_detaches_after_protocol_extraction(self):
        arguments = ["message"]
        rows = [["+ ", "line"]]
        command = cli_protocol.Command("COMMIT", arguments)
        result = cli_protocol.DiffResult(rows)
        arguments[0] = "changed"
        rows[0][1] = "changed"
        self.assertEqual(command.arguments, ("message",))
        self.assertEqual(result.rows, (("+ ", "line"),))


class SemanticResults(unittest.TestCase):
    def test_results_are_immutable_and_distinguish_meaning(self):
        node = Commit("hash", "message", "A", "timestamp", (), 1)
        values = (
            (cli_protocol.InitResult("A"), "user"),
            (cli_protocol.BranchResult("BRANCH", "dev"), "branch"),
            (cli_protocol.CommitResult(node, "main"), "commit"),
            (cli_protocol.CommitListResult("LOG"), "commits"),
            (cli_protocol.PathResult(["a", "b"]), "path"),
        )
        for value, attribute in values:
            with self.subTest(value=value), self.assertRaises(FrozenInstanceError):
                setattr(value, attribute, None)
        self.assertNotEqual(
            cli_protocol.BranchResult("BRANCH", "dev"),
            cli_protocol.BranchResult("SWITCH", "dev"),
        )
        self.assertNotEqual(
            cli_protocol.CommitResult(node, "main"),
            cli_protocol.CommitResult(None, "main"),
        )
        self.assertEqual(cli_protocol.format_result(None), "")

    def test_direct_invalid_inputs_and_detachment(self):
        repo = Repository()
        repo.init("A")
        node = repo.commit("message")
        rows = [node]
        path = [node.hash]
        commits = cli_protocol.CommitListResult("LOG", rows)
        route = cli_protocol.PathResult(path)
        rows.clear()
        path.clear()
        self.assertEqual(commits.commits, (node,))
        self.assertEqual(route.path, (node.hash,))
        for invalid in (None, "", " ", 1, [], "bad\x00"):
            for factory in (
                lambda: cli_protocol.InitResult(invalid),
                lambda: cli_protocol.BranchResult("BRANCH", invalid),
                lambda: cli_protocol.CommitResult(node, invalid),
            ):
                with self.subTest(invalid=invalid, factory=factory):
                    with self.assertRaises(ModelError):
                        factory()
        for factory in (
            lambda: cli_protocol.CommitResult("hash", "main"),
            lambda: cli_protocol.BranchResult("COMMIT", "main"),
            lambda: cli_protocol.BranchResult([], "main"),
            lambda: cli_protocol.CommitListResult("PATH"),
            lambda: cli_protocol.CommitListResult([], []),
            lambda: cli_protocol.CommitListResult("LOG", None),
            lambda: cli_protocol.CommitListResult("LOG", ["hash"]),
            lambda: cli_protocol.PathResult([]),
            lambda: cli_protocol.PathResult("hash"),
            lambda: cli_protocol.PathResult([""]),
            lambda: cli_protocol.PathResult([node]),
        ):
            with self.assertRaises(ModelError):
                factory()
        with self.assertRaises(TypeError):
            cli_protocol.CommitListResult("LOG", path=["hash"])
        with self.assertRaises(TypeError):
            cli_protocol.PathResult(["hash"], commits=[node])

    def test_commit_and_merge_reuse_the_published_node(self):
        repo = Repository()
        repo.init("A")
        created = cli.execute_command(repo, cli_protocol.Command("COMMIT", ["seed"]))
        self.assertIs(created.commit, repo.commits[created.commit.hash])
        repo.branch("other")
        repo.commit("main")
        before = full(repo)
        unchanged = cli.execute_command(repo, cli_protocol.Command("MERGE", ["main"]))
        self.assertEqual(unchanged, cli_protocol.CommitResult(None, "main"))
        self.assertEqual(full(repo), before)
        self.assertEqual(cli_protocol.format_result(unchanged), "Already up to date\n")
        merged = cli.execute_command(repo, cli_protocol.Command("MERGE", ["other"]))
        self.assertIs(merged.commit, repo.commits[merged.commit.hash])
        self.assertEqual(merged.branch, "main")
        for verb in ("EXIT", "QUIT"):
            self.assertIsNone(cli.execute_command(repo, cli_protocol.Command(verb)))


class SearchLiteralGrammar(unittest.TestCase):
    def test_delimiter_retains_verbatim_query_and_constructor_inputs(self):
        for query in ("--fix", "--author=Bob", "--", " PAYMENT login "):
            with self.subTest(query=query):
                expected = cli_protocol.Command("SEARCH", ("--", query))
                self.assertEqual(
                    cli_protocol.parse_command('search -- "' + query + '"'), expected
                )
                self.assertEqual(expected.arguments, ("--", query))
                self.assertEqual(expected.search_query, ("keyword", query))

    def test_author_and_keyword_query_modes(self):
        for raw, query in (
            ('SEARCH --author=" Alice Kim "', ("author", " Alice Kim ")),
            ("SEARCH -- --author=Bob", ("keyword", "--author=Bob")),
            ('SEARCH " payment login "', ("keyword", " payment login ")),
        ):
            with self.subTest(raw=raw):
                command = cli_protocol.parse_command(raw)
                self.assertEqual(command.search_query, query)
        self.assertIsNone(cli_protocol.parse_command("LOG").search_query)

    def test_bad_literal_arity_values_and_quotes_precede_repository_checks(self):
        for source in (
            "SEARCH",
            "SEARCH --",
            'SEARCH -- ""',
            'SEARCH -- " "',
            "SEARCH -- a b",
            "SEARCH -- -- --",
            "SEARCH --fix query",
            "SEARCH --author=Bob query",
            "SEARCH -- 'bad",
            "SEARCH -- bad\\",
            "LOG -- date",
            "COMMIT -- value",
        ):
            with (
                self.subTest(source=source),
                self.assertRaisesRegex(ModelError, "^Invalid args$"),
            ):
                cli.execute_command(Repository(), cli_protocol.parse_command(source))
        for args in (
            ("--",),
            ("--", ""),
            ("--", " "),
            ("--", "a", "b"),
            ("a", "b"),
            ("--fix", "query"),
        ):
            with (
                self.subTest(args=args),
                self.assertRaisesRegex(ModelError, "^Invalid args$"),
            ):
                cli_protocol.Command("SEARCH", args)
