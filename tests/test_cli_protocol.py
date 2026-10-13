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
            cli.CommandResult("COMMIT", ["hash", "main", "message"]),
            cli.GraphResult("PATH", path=["hash"]),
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
