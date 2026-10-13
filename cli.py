"""Validated command parsing/routing/results, formatting, file reads and REPL I/O."""

import os
import shlex
import stat
import sys
from dataclasses import dataclass

from algorithms import (
    ancestors,
    creation_order,
    line_diff,
    merge_sort,
    search_author,
    search_keywords,
    shortest_path,
    topological_order,
)
from repository import Commit, ModelError, Repository, quote, validate_text


def read_text_lines(path: str) -> tuple[str, ...]:
    """Read a regular UTF-8 file completely; classify precheck/open races.

    Universal newlines normalize CRLF/CR. Retain BOM/U+2028 content and all
    empty logical lines, removing exactly one final LF terminator.
    """
    validate_text(path)
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise ModelError("Not a file: " + quote(path))
        if not os.access(path, os.R_OK):
            raise ModelError("Permission denied: " + quote(path))
        with open(path, "r", encoding="utf-8", errors="strict", newline=None) as source:
            text = source.read()
    except (FileNotFoundError, NotADirectoryError):
        raise ModelError("File not found: " + quote(path)) from None
    except IsADirectoryError:
        raise ModelError("Not a file: " + quote(path)) from None
    except PermissionError:
        raise ModelError("Permission denied: " + quote(path)) from None
    except UnicodeDecodeError:
        raise ModelError("Invalid UTF-8: " + quote(path)) from None
    except OSError:
        raise ModelError("Cannot read file: " + quote(path)) from None
    if not text:
        return ()
    if text.endswith("\n"):
        text = text[:-1]
    return tuple(text.split("\n"))


@dataclass(frozen=True, slots=True)
class DiffResult:
    """Detached logical-line edit rows, safe for ASCII JSON rendering."""

    rows: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.rows, (tuple, list)):
            raise ModelError("Invalid args")
        rows = []
        for row in self.rows:
            if (
                not isinstance(row, (tuple, list))
                or len(row) != 2
                or row[0] not in ("  ", "- ", "+ ")
                or type(row[1]) is not str
            ):
                raise ModelError("Invalid args")
            rows.append(tuple(row))
        object.__setattr__(self, "rows", tuple(rows))


_VERBS = frozenset(
    (
        "INIT",
        "BRANCH",
        "SWITCH",
        "COMMIT",
        "LOG",
        "PATH",
        "ANCESTORS",
        "SEARCH",
        "MERGE",
        "DIFF",
        "EXIT",
        "QUIT",
    )
)


_COMMAND_ARITIES = {
    "INIT": 1,
    "BRANCH": 1,
    "SWITCH": 1,
    "COMMIT": 1,
    "ANCESTORS": 1,
    "MERGE": 1,
    "PATH": 2,
    "DIFF": 2,
    "EXIT": 0,
    "QUIT": 0,
}
_RESULT_ARITIES = {
    "INIT": (1,),
    "BRANCH": (1,),
    "SWITCH": (1,),
    "COMMIT": (3,),
    "EXIT": (0,),
    "QUIT": (0,),
    "MERGE": (0, 3),
}


@dataclass(frozen=True, slots=True)
class Command:
    """Validated normalized verb and detached, verbatim argument tuple.

    LOG/SEARCH retain their single option token; only verbs are normalized.
    Construction validates the same grammar as parse_command before execution.
    """

    verb: str
    arguments: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.verb) is not str or self.verb not in _VERBS:
            raise ModelError("Invalid args")
        if not isinstance(self.arguments, (tuple, list)):
            raise ModelError("Invalid args")
        args = tuple(self.arguments)
        for value in args:
            validate_text(value)
        valid = False
        if self.verb in _COMMAND_ARITIES:
            valid = len(args) == _COMMAND_ARITIES[self.verb]
        elif self.verb == "LOG":
            valid = not args or (
                len(args) == 1 and args[0] in ("--sort-by=date", "--sort-by=author")
            )
        elif self.verb == "SEARCH" and len(args) == 1:
            value = args[0]
            if value.startswith("--author="):
                validate_text(value[len("--author=") :])
                valid = True
            else:
                valid = not value.startswith("--")
        if not valid:
            raise ModelError("Invalid args")
        object.__setattr__(self, "arguments", args)


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Immutable success data; values are user, branch, or hash/branch/message.

    EXIT/QUIT contain no values. No result or formatter performs I/O.
    MERGE has either no values for no-op or COMMIT-compatible values.
    """

    verb: str
    values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            type(self.verb) is not str
            or self.verb not in _RESULT_ARITIES
            or not isinstance(self.values, (tuple, list))
        ):
            raise ModelError("Invalid args")
        values = tuple(self.values)
        if len(values) not in _RESULT_ARITIES[self.verb]:
            raise ModelError("Invalid args")
        for value in values:
            validate_text(value)
        object.__setattr__(self, "values", values)


@dataclass(frozen=True, slots=True)
class GraphResult:
    """Detached immutable graph query data, separate from transition results."""

    verb: str
    commits: tuple[Commit, ...] = ()
    path: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.verb not in ("LOG", "ANCESTORS", "PATH", "SEARCH"):
            raise ModelError("Invalid args")
        if not isinstance(self.commits, (tuple, list)) or (
            self.path is not None and not isinstance(self.path, (tuple, list))
        ):
            raise ModelError("Invalid args")
        rows = tuple(self.commits)
        if any(not isinstance(node, Commit) for node in rows):
            raise ModelError("Invalid args")
        path = None if self.path is None else tuple(self.path)
        if self.verb == "PATH":
            if rows or path == ():
                raise ModelError("Invalid args")
            if path is not None:
                for node in path:
                    validate_text(node)
        elif path is not None:
            raise ModelError("Invalid args")
        object.__setattr__(self, "commits", rows)
        object.__setattr__(self, "path", path)


def parse_command(line: str) -> Command | None:
    """Parse one raw string using POSIX shlex, without expansion or comments.

    A blank token list is no action; a quoted empty verb remains unknown.
    Syntax/value validation completes before any repository checks occur.
    """
    if type(line) is not str:
        raise ModelError("Invalid args")
    try:
        tokens = shlex.split(line, comments=False, posix=True)
    except ValueError:
        raise ModelError("Invalid args") from None
    if not tokens:
        return None
    original = tokens[0]
    verb = original.upper()
    if verb not in _VERBS:
        raise ModelError("Unknown command: " + quote(original))
    return Command(verb, tuple(tokens[1:]))


def execute_command(
    repo: Repository, command: Command
) -> CommandResult | GraphResult | DiffResult:
    """Connect a validated command to state APIs and immutable graph queries, returning only success data.

    All contracted commands are supported; DIFF reads both inputs and computes
    all rows before formatter I/O. SEARCH visits only index candidates; sorted
    LOG uses pure ascending keys independently of parent precedence.
    """
    if not isinstance(command, Command):
        raise ModelError("Invalid args")
    verb, args = command.verb, command.arguments
    if verb not in ("INIT", "DIFF", "EXIT", "QUIT"):
        repo._require_init()
    if verb == "DIFF":
        old = read_text_lines(args[0])
        new = read_text_lines(args[1])
        return DiffResult(line_diff(old, new))
    if verb == "MERGE":
        branch = repo.head
        node = repo.merge(args[0])
        values = () if node is None else (node.hash, branch, node.message)
        return CommandResult(verb, values)
    # Only the model's append-only state guarantees increasing parent sequences.
    # Generic helper/duck-typed graph fixtures retain Kahn ordering.
    order = creation_order if isinstance(repo, Repository) else None
    if verb == "LOG":
        if args:
            if args[0] == "--sort-by=date":
                # Retain lambda callable metadata; Ruff marks def conversion unsafe.
                sort_key = lambda node: (node.timestamp, node.sequence)  # noqa: E731
            else:
                sort_key = lambda node: (node.author, node.sequence)  # noqa: E731
            return GraphResult(
                verb, merge_sort(tuple(repo.commits.values()), key=sort_key)
            )
        return GraphResult(
            verb,
            tuple(repo.commits.values())
            if order is not None
            else topological_order(repo.commits),
        )
    if verb == "SEARCH":
        if args[0].startswith("--author="):
            rows = search_author(
                repo.commits,
                repo.author_index,
                args[0][len("--author=") :],
                order=order,
            )
        else:
            rows = search_keywords(
                repo.commits, repo.keyword_index, args[0], order=order
            )
        return GraphResult(verb, rows)
    if verb == "ANCESTORS":
        return GraphResult(verb, ancestors(repo.commits, args[0], order=order))
    if verb == "PATH":
        return GraphResult(verb, path=shortest_path(repo.commits, *args))
    if verb == "INIT":
        repo.init(args[0])
        return CommandResult(verb, (args[0],))
    if verb == "BRANCH":
        repo.branch(args[0])
        return CommandResult(verb, (args[0],))
    if verb == "SWITCH":
        repo.switch(args[0])
        return CommandResult(verb, (args[0],))
    if verb == "COMMIT":
        branch = repo.head
        node = repo.commit(args[0])
        return CommandResult(verb, (node.hash, branch, node.message))
    return CommandResult(verb)


def format_result(result: CommandResult | GraphResult | DiffResult) -> str:
    """Render success data with exact ASCII JSON quoting and final LF per line."""
    if isinstance(result, DiffResult):
        if not result.rows:
            return "No differences\n"
        return "".join(prefix + quote(line) + "\n" for prefix, line in result.rows)
    if isinstance(result, GraphResult):
        if result.verb == "PATH":
            return (
                "No path" if result.path is None else "Path: " + "->".join(result.path)
            ) + "\n"
        if not result.commits:
            return {
                "LOG": "No commits",
                "ANCESTORS": "No ancestors",
                "SEARCH": "No matches",
            }[result.verb] + "\n"
        return "".join(
            f"commit {node.hash} author={quote(node.author)} "
            f"timestamp={node.timestamp} message={quote(node.message)}\n"
            for node in result.commits
        )
    verb, values = result.verb, result.values
    if verb == "INIT":
        return (
            'Initialized repository.\nCurrent branch: "main"\n'
            "Current user: " + quote(values[0]) + "\n"
        )
    if verb == "BRANCH":
        return "Created branch: " + quote(values[0]) + "\n"
    if verb == "SWITCH":
        return "Switched to branch: " + quote(values[0]) + "\n"
    if verb == "MERGE" and not values:
        return "Already up to date\n"
    if verb in ("COMMIT", "MERGE"):
        return f"Committed {values[0]} on {quote(values[1])}: {quote(values[2])}\n"
    return ""


def run_repl(
    *, stdin=None, stdout=None, stderr=None, repository: Repository | None = None
) -> int:
    """Own prompts/I/O and exit status; resolve default streams at call time.

    Domain errors continue; interrupts return 130 and unexpected read,
    execution, formatting or output failures return 1 without traceback.
    Before-publication faults preserve state; output faults are fatal and do
    not roll back an already published successful model transition.
    """
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    try:
        repo = Repository() if repository is None else repository
        while True:
            stdout.write("mini-git> ")
            stdout.flush()
            line = stdin.readline()
            if line == "":
                return 0
            if line.endswith("\n"):
                line = line[:-1]
                if line.endswith("\r"):
                    line = line[:-1]
            try:
                command = parse_command(line)
                if command is None:
                    continue
                result = execute_command(repo, command)
            except ModelError as error:
                stderr.write(str(error) + "\n")
                continue
            rendered = format_result(result)
            if rendered:
                stdout.write(rendered)
            if command.verb in ("EXIT", "QUIT"):
                return 0
    except KeyboardInterrupt:
        stderr.write("Interrupted\n")
        return 130
    except Exception:
        stderr.write("Internal error\n")
        return 1
