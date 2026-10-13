"""Pure command grammar, immutable success data and exact text formatting."""

import shlex
from dataclasses import dataclass

from repository import Commit, ModelError, quote, validate_text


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


@dataclass(frozen=True, slots=True)
class _CommandRule:
    argument_counts: tuple[int, ...]
    options: tuple[str, ...] = ()
    result_counts: tuple[int, ...] = ()


# 고정 문법은 한 표에서 관리하고 SEARCH의 값 검사는 별도로 유지한다.
_COMMAND_RULES = {
    "INIT": _CommandRule((1,), result_counts=(1,)),
    "BRANCH": _CommandRule((1,), result_counts=(1,)),
    "SWITCH": _CommandRule((1,), result_counts=(1,)),
    "COMMIT": _CommandRule((1,), result_counts=(3,)),
    "LOG": _CommandRule((0, 1), ("--sort-by=date", "--sort-by=author")),
    "PATH": _CommandRule((2,)),
    "ANCESTORS": _CommandRule((1,)),
    "SEARCH": _CommandRule((1,)),
    "MERGE": _CommandRule((1,), result_counts=(0, 3)),
    "DIFF": _CommandRule((2,)),
    "EXIT": _CommandRule((0,), result_counts=(0,)),
    "QUIT": _CommandRule((0,), result_counts=(0,)),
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
        if type(self.verb) is not str or self.verb not in _COMMAND_RULES:
            raise ModelError("Invalid args")
        if not isinstance(self.arguments, (tuple, list)):
            raise ModelError("Invalid args")
        args = tuple(self.arguments)
        for value in args:
            validate_text(value)
        rule = _COMMAND_RULES[self.verb]
        valid = len(args) in rule.argument_counts
        if valid and rule.options:
            valid = not args or args[0] in rule.options
        elif valid and self.verb == "SEARCH":
            value = args[0]
            if value.startswith("--author="):
                validate_text(value[len("--author=") :])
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
            or self.verb not in _COMMAND_RULES
            or not _COMMAND_RULES[self.verb].result_counts
            or not isinstance(self.values, (tuple, list))
        ):
            raise ModelError("Invalid args")
        values = tuple(self.values)
        if len(values) not in _COMMAND_RULES[self.verb].result_counts:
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
    if verb not in _COMMAND_RULES:
        raise ModelError("Unknown command: " + quote(original))
    return Command(verb, tuple(tokens[1:]))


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


# 기존 cli import와 pickle의 전역 이름을 유지하며 역방향 import는 하지 않는다.
for _public_object in (
    Command,
    CommandResult,
    GraphResult,
    DiffResult,
    parse_command,
    format_result,
):
    _public_object.__module__ = "cli"
del _public_object
