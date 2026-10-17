"""Compatibility at the extracted protocol and legacy CLI import boundary."""

import inspect
import pickle
import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError, fields

import cli
import cli_protocol


class ProtocolCompatibility(unittest.TestCase):
    def test_legacy_exports_and_pickle_global_identity(self):
        objects = (
            cli.Command("COMMIT", ["message"]),
            cli.DiffResult([["+ ", "line"]]),
        )
        for value in objects:
            with self.subTest(name=type(value).__name__):
                kind = type(value)
                self.assertIs(getattr(cli_protocol, kind.__name__), kind)
                self.assertEqual(kind.__module__, "cli")
                self.assertEqual(pickle.loads(pickle.dumps(value)), value)
                self.assertIn(b"cli", pickle.dumps(value))
                with self.assertRaises(FrozenInstanceError):
                    setattr(value, fields(value)[0].name, None)
        for name in ("parse_command", "format_result"):
            function = getattr(cli, name)
            self.assertIs(function, getattr(cli_protocol, name))
            self.assertEqual(function.__module__, "cli")
            self.assertIs(pickle.loads(pickle.dumps(function)), function)
        self.assertEqual(
            str(inspect.signature(cli.Command)),
            "(verb: str, arguments: tuple[str, ...] = ()) -> None",
        )

    def test_protocol_first_import_is_quiet_and_legacy_pickle_resolves(self):
        script = """
import sys
import cli_protocol
assert 'cli' not in sys.modules
import pickle
value = cli_protocol.Command('LOG', ['--sort-by=date'])
assert pickle.loads(pickle.dumps(value)) == value
import cli
assert cli.Command is cli_protocol.Command
"""
        completed = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        self.assertEqual(
            (completed.returncode, completed.stdout, completed.stderr), (0, "", "")
        )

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
    def test_current_types_import_pickle_frozen_and_equality(self):
        values = (
            cli.InitResult("A"),
            cli.BranchResult("BRANCH", "dev"),
            cli.BranchResult("SWITCH", "dev"),
            cli.CommitResult("hash", "main", "message"),
            cli.MergeUnchangedResult(),
            cli.CommitListResult("LOG"),
            cli.CommitListResult("SEARCH"),
            cli.CommitListResult("ANCESTORS"),
            cli.PathResult(["a", "b"]),
            cli.PathResult(None),
        )
        for value in values:
            with self.subTest(value=value):
                kind = type(value)
                self.assertIs(getattr(cli_protocol, kind.__name__), kind)
                self.assertEqual(kind.__module__, "cli_protocol")
                self.assertEqual(pickle.loads(pickle.dumps(value)), value)
                self.assertFalse(hasattr(value, "__dict__"))
                for field in fields(value):
                    with self.assertRaises(FrozenInstanceError):
                        setattr(value, field.name, None)
        self.assertNotEqual(
            cli.BranchResult("BRANCH", "dev"), cli.BranchResult("SWITCH", "dev")
        )
        self.assertEqual(cli.MergeUnchangedResult(), cli.MergeUnchangedResult())
        self.assertFalse(hasattr(cli, "CommandResult"))
        self.assertFalse(hasattr(cli_protocol, "GraphResult"))
        self.assertEqual(cli.format_result(None), "")

    def test_direct_invalid_inputs_and_detachment(self):
        from repository import ModelError, Repository

        repo = Repository()
        repo.init("A")
        node = repo.commit("message")
        rows = [node]
        path = [node.hash]
        commits = cli.CommitListResult("LOG", rows)
        route = cli.PathResult(path)
        rows.clear()
        path.clear()
        self.assertEqual(commits.commits, (node,))
        self.assertEqual(route.path, (node.hash,))
        for invalid in (None, "", " ", 1, [], "bad\x00"):
            for factory in (
                lambda: cli.InitResult(invalid),
                lambda: cli.BranchResult("BRANCH", invalid),
                lambda: cli.CommitResult(invalid, "main", "message"),
                lambda: cli.CommitResult("hash", invalid, "message"),
                lambda: cli.CommitResult("hash", "main", invalid),
            ):
                with self.subTest(invalid=invalid, factory=factory):
                    with self.assertRaises(ModelError):
                        factory()
        for factory in (
            lambda: cli.BranchResult("COMMIT", "main"),
            lambda: cli.BranchResult([], "main"),
            lambda: cli.CommitListResult("PATH"),
            lambda: cli.CommitListResult([], []),
            lambda: cli.CommitListResult("LOG", None),
            lambda: cli.CommitListResult("LOG", ["hash"]),
            lambda: cli.PathResult([]),
            lambda: cli.PathResult("hash"),
            lambda: cli.PathResult([""]),
            lambda: cli.PathResult([node]),
        ):
            with self.assertRaises(ModelError):
                factory()
        with self.assertRaises(TypeError):
            cli.CommitListResult("LOG", path=["hash"])
        with self.assertRaises(TypeError):
            cli.PathResult(["hash"], commits=[node])

    def test_explicit_merge_outcome_and_exit(self):
        from repository import Repository

        repo = Repository()
        repo.init("A")
        repo.commit("seed")
        before = repo.snapshot()
        result = cli.execute_command(repo, cli.Command("MERGE", ["main"]))
        self.assertIsInstance(result, cli.MergeUnchangedResult)
        self.assertIs(repo.snapshot(), before)
        self.assertEqual(cli.format_result(result), "Already up to date\n")
        for verb in ("EXIT", "QUIT"):
            self.assertIsNone(cli.execute_command(repo, cli.Command(verb)))
