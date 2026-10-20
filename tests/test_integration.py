"""Integrated metadata, graph, search, file and portable REPL workflows."""

import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mini_git.cli import execute_command, run_repl
from mini_git.cli_protocol import parse_command
from mini_git.repository import ModelError, Repository

ROOT = Path(__file__).resolve().parents[1]
PROMPT = "mini-git> "
IDS = tuple(f"c{i:016x}" for i in range(1, 6))
BASE_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
AUTHOR = "한 글"


def quoted(value):
    return json.dumps(value, ensure_ascii=True)


def commit_row(identifier, timestamp, message):
    return f"commit {identifier} author={quoted(AUTHOR)} timestamp={timestamp} message={quoted(message)}\n"


def full_state(repo):
    state = repo.snapshot()
    return (
        state.user,
        state.head,
        dict(state.branches),
        {
            h: (c.hash, c.message, c.author, c.timestamp, c.parents, c.sequence)
            for h, c in state.commits.items()
        },
        dict(state.keyword_index),
        dict(state.author_index),
        state.next_sequence,
    )


class IntegratedWorkflows(unittest.TestCase):
    def test_fixed_clock_repl_divergence_queries_diff_and_recovery(self):
        h1, h2, h3, h4, h5 = IDS
        offsets = (0, 2, 1, 3, 4)
        clock = iter(BASE_TIME + timedelta(seconds=n) for n in offsets)
        repo = Repository(clock=lambda: next(clock))
        times = tuple(
            (BASE_TIME + timedelta(seconds=n)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            for n in offsets
        )
        messages = (
            "ROOT login payment",
            "login payment main",
            "payment login feature",
            'Merge branch "feature" into "main"',
            "after error",
        )
        rows = tuple(commit_row(h, t, m) for h, t, m in zip(IDS, times, messages))
        with tempfile.TemporaryDirectory() as directory:
            old, new = Path(directory) / "old file", Path(directory) / "new file"
            old.write_bytes(b"a\r\nb\n")
            new.write_bytes(b"a\nx\nb\n")
            commands = [
                'iNiT "한 글"',
                'COMMIT "ROOT login payment"',
                "BRANCH feature",
                'COMMIT "login payment main"',
                "SWITCH feature",
                'COMMIT "payment login feature"',
                "SWITCH main",
                "MERGE feature",
                "LOG",
                f"PATH {h2} {h3}",
                f"ANCESTORS {h4}",
                'SEARCH "PAYMENT login login"',
                'SEARCH --author="한 글"',
                "LOG --sort-by=date",
                "LOG --sort-by=author",
                f"DIFF {quoted(str(old))} {quoted(str(new))}",
                "WHAT",
                'COMMIT ""',
                "MERGE main",
                'COMMIT "after error"',
                "EXIT",
            ]
            results = [
                'Initialized repository.\nCurrent branch: "main"\nCurrent user: '
                + quoted(AUTHOR)
                + "\n",
                f'Committed {h1} on "main": ' + quoted(messages[0]) + "\n",
                'Created branch: "feature"\n',
                f'Committed {h2} on "main": ' + quoted(messages[1]) + "\n",
                'Switched to branch: "feature"\n',
                f'Committed {h3} on "feature": ' + quoted(messages[2]) + "\n",
                'Switched to branch: "main"\n',
                f'Committed {h4} on "main": ' + quoted(messages[3]) + "\n",
                "".join(rows[:4]),
                f"Path: {h2}->{h1}->{h3}\n",
                "".join(rows[:3]),
                "".join(rows[:3]),
                "".join(rows[:4]),
                rows[0] + rows[2] + rows[1] + rows[3],
                "".join(rows[:4]),
                '  "a"\n+ "x"\n  "b"\n',
                "",
                "",
                "Already up to date\n",
                f'Committed {h5} on "main": ' + quoted(messages[4]) + "\n",
                "",
            ]
            out, err = io.StringIO(), io.StringIO()
            code = run_repl(
                stdin=io.StringIO("\n".join(commands) + "\n"),
                stdout=out,
                stderr=err,
                repository=repo,
            )
            self.assertEqual(
                (code, out.getvalue(), err.getvalue()),
                (
                    None,
                    "".join(PROMPT + r for r in results),
                    'Unknown command: "WHAT"\nInvalid args\n',
                ),
            )
            self.assertEqual(
                (old.read_bytes(), new.read_bytes()), (b"a\r\nb\n", b"a\nx\nb\n")
            )
        parents = {h1: (), h2: (h1,), h3: (h1,), h4: (h2, h3), h5: (h4,)}
        keywords = {
            "root": frozenset((h1,)),
            "login": frozenset((h1, h2, h3)),
            "payment": frozenset((h1, h2, h3)),
            "main": frozenset((h2,)),
            "feature": frozenset((h3,)),
            "merge": frozenset((h4,)),
            "branch": frozenset((h4,)),
            '"feature"': frozenset((h4,)),
            "into": frozenset((h4,)),
            '"main"': frozenset((h4,)),
            "after": frozenset((h5,)),
            "error": frozenset((h5,)),
        }
        expected_nodes = {
            h: (h, m, AUTHOR, t, parents[h], n)
            for n, (h, m, t) in enumerate(zip(IDS, messages, times), 1)
        }
        self.assertEqual(
            full_state(repo),
            (
                AUTHOR,
                "main",
                {"main": h5, "feature": h3},
                expected_nodes,
                keywords,
                {AUTHOR: frozenset(IDS)},
                6,
            ),
        )

    def test_rejections_reads_noops_preserve_all_state_then_allocate(self):
        repo = Repository(clock=lambda: BASE_TIME)

        def perform(source):
            return execute_command(repo, parse_command(source))

        for source in ("LOG", 'COMMIT ""', "missing"):
            before = repo.snapshot(), full_state(repo)
            with self.assertRaises(ModelError):
                perform(source)
            self.assertIs(repo.snapshot(), before[0])
            self.assertEqual(full_state(repo), before[1])
        perform('INIT "한 글"')
        before = full_state(repo)
        with self.assertRaisesRegex(ModelError, "No commits yet"):
            perform("MERGE main")
        self.assertEqual(full_state(repo), before)
        perform('COMMIT "login root"')
        perform("BRANCH old")
        perform('COMMIT "login next"')
        h1, h2, h3, h4, _ = IDS
        old_nodes = dict(repo.commits)
        for source in (
            "INIT Other",
            "BRANCH old",
            "SWITCH absent",
            "PATH missing " + h1,
            "SEARCH --author=",
            "LOG --sort-by=DATE",
            "MERGE missing",
        ):
            before = repo.snapshot(), full_state(repo)
            with self.assertRaises(ModelError):
                perform(source)
            self.assertIs(repo.snapshot(), before[0])
            self.assertEqual(full_state(repo), before[1])
        for source in (
            "SWITCH main",
            "MERGE main",
            "LOG",
            "PATH " + h1 + " " + h2,
            "ANCESTORS " + h2,
            "SEARCH LOGIN",
            'SEARCH --author="한 글"',
        ):
            before = repo.snapshot(), full_state(repo)
            perform(source)
            self.assertIs(repo.snapshot(), before[0])
            self.assertEqual(full_state(repo), before[1])
        perform('COMMIT "continue login"')
        self.assertEqual(
            (repo.branches["main"], repo.next_sequence, repo.commits[h3].parents),
            (h3, 4, (h2,)),
        )
        perform("MERGE old")
        self.assertEqual((repo.commits[h4].parents, repo.next_sequence), ((h3, h1), 5))
        self.assertEqual(
            tuple(c.hash for c in perform("SEARCH login").commits), (h1, h2, h3)
        )
        self.assertEqual(tuple(c.hash for c in perform("SEARCH merge").commits), (h4,))
        for h, node in old_nodes.items():
            self.assertIs(repo.commits[h], node)

    def test_actual_root_cli_utf8_diff_failure_recovery_quit_and_eof(self):
        h1, h2, _, _, _ = IDS
        with tempfile.TemporaryDirectory() as directory:
            old, bad, new = (
                Path(directory) / name for name in ("old file", "bad", "new")
            )
            old.write_bytes(b"alpha\nbeta\n")
            bad.write_bytes(b"\xff")
            new.write_bytes(b"alpha\nadded\nbeta")
            commands = [
                "\n",
                "WHAT\n",
                'iNiT "한 글"\n',
                'COMMIT ""\n',
                'COMMIT "login payment"\n',
                f"DIFF {quoted(str(old))} {quoted(str(bad))}\n",
                f"DIFF {quoted(str(old))} {quoted(str(new))}\n",
                'COMMIT "after error"\n',
                'SEARCH --author="한 글"\n',
                'SEARCH "LOGIN payment"\n',
                "SEARCH absent\n",
                "LOG\n",
            ]
            init = (
                'Initialized repository.\nCurrent branch: "main"\nCurrent user: '
                + quoted(AUTHOR)
                + "\n"
            )
            row1 = commit_row(h1, "<UTC>", "login payment")
            row2 = commit_row(h2, "<UTC>", "after error")
            results = [
                "",
                "",
                init,
                "",
                f'Committed {h1} on "main": "login payment"\n',
                "",
                '  "alpha"\n+ "added"\n  "beta"\n',
                f'Committed {h2} on "main": "after error"\n',
                row1 + row2,
                row1,
                "No matches\n",
                row1 + row2,
            ]
            expected = "".join(PROMPT + r for r in results) + PROMPT
            for ending in ("QUIT\n", ""):
                with self.subTest(ending=ending):
                    proc = subprocess.run(
                        [sys.executable, "main.py"],
                        cwd=ROOT,
                        input="".join(commands) + ending,
                        text=True,
                        capture_output=True,
                    )
                    timestamps = re.findall(
                        r"timestamp=(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z)",
                        proc.stdout,
                    )
                    self.assertEqual(len(timestamps), 5)
                    for value in timestamps:
                        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
                    normalized = re.sub(
                        r"timestamp=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z",
                        "timestamp=<UTC>",
                        proc.stdout,
                    )
                    self.assertEqual(
                        (proc.returncode, normalized, proc.stderr),
                        (
                            0,
                            expected,
                            'Unknown command: "WHAT"\nInvalid args\nInvalid UTF-8: '
                            + quoted(str(bad))
                            + "\n",
                        ),
                    )
                    self.assertNotIn('iNiT "한 글"', proc.stdout)
            self.assertEqual(
                (old.read_bytes(), bad.read_bytes(), new.read_bytes()),
                (b"alpha\nbeta\n", b"\xff", b"alpha\nadded\nbeta"),
            )


class SearchLiteralRepl(unittest.TestCase):
    def test_literal_output_and_syntax_order_before_and_after_init(self):
        repo = Repository(clock=lambda: BASE_TIME)
        output, errors = io.StringIO(), io.StringIO()
        run_repl(
            stdin=io.StringIO(
                'SEARCH --\nSEARCH -- ""\nSEARCH -- a b\nSEARCH -- "bad\n'
                "SEARCH -- --fix\nINIT Alice\n"
                'COMMIT "--fix --author=Bob --"\n'
                "SEARCH -- --fix\nSEARCH -- --author=Bob\nSEARCH -- --\n"
                "SEARCH --author=Bob\nSEARCH -- absent\nEXIT\n"
            ),
            stdout=output,
            stderr=errors,
            repository=repo,
        )
        self.assertEqual(
            errors.getvalue(), "Invalid args\n" * 4 + "Repository not initialized\n"
        )
        node = next(iter(repo.commits.values()))
        row = (
            f'commit {node.hash} author="Alice" timestamp={node.timestamp} '
            'message="--fix --author=Bob --"\n'
        )
        self.assertEqual(output.getvalue().count(row), 3)
        self.assertEqual(output.getvalue().count("No matches\n"), 2)


if __name__ == "__main__":
    unittest.main()
