"""Pure command grammar, immutable success data and exact text formatting."""

import json
import re
import shlex
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from .repository import Commit, ModelError, quote, validate_text


@dataclass(frozen=True, slots=True)
class DiffResult:
    """Detached edit rows with a choice of full or contextual rendering."""

    rows: tuple[tuple[str, str], ...] = ()
    full: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.rows, (tuple, list)) or type(self.full) is not bool:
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


_COMMAND_RULES = {
    "INIT": _CommandRule((1,)),
    "BRANCH": _CommandRule((1,)),
    "SWITCH": _CommandRule((1,)),
    "COMMIT": _CommandRule((1,)),
    "LOG": _CommandRule((0, 1), ("--sort-by=date", "--sort-by=author")),
    "PATH": _CommandRule((2,)),
    "ANCESTORS": _CommandRule((1,)),
    "SEARCH": _CommandRule((1, 2)),
    "MERGE": _CommandRule((1,)),
    "DIFF": _CommandRule((2, 3)),
    "EXIT": _CommandRule((0,)),
    "QUIT": _CommandRule((0,)),
}


def _search_query(args: tuple[str, ...]) -> tuple[Literal["author", "keyword"], str]:
    """Interpret the tokens of an already arity-checked SEARCH command."""
    if len(args) == 2:
        if args[0] != "--":
            raise ModelError("Invalid args")
        return "keyword", args[1]
    token = args[0]
    author_prefix = "--author="
    if token.startswith(author_prefix):
        author = token[len(author_prefix) :]
        validate_text(author)
        return "author", author
    if token.startswith("--"):
        raise ModelError("Invalid args")
    return "keyword", token


@dataclass(frozen=True, slots=True)
class Command:
    """Validated normalized verb and detached, verbatim argument tuple.

    LOG/SEARCH retain option tokens; SEARCH also retains its literal delimiter.
    Only verbs are normalized. SEARCH also stores its interpreted query.
    Construction validates the same grammar as parse_command before execution.
    """

    verb: str
    arguments: tuple[str, ...] = ()
    search_query: tuple[Literal["author", "keyword"], str] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if type(self.verb) is not str or self.verb not in _COMMAND_RULES:
            raise ModelError("Invalid args")
        if not isinstance(self.arguments, (tuple, list)):
            raise ModelError("Invalid args")
        args = tuple(self.arguments)
        for value in args:
            validate_text(value)
        rule = _COMMAND_RULES[self.verb]
        if len(args) not in rule.argument_counts:
            raise ModelError("Invalid args")
        if rule.options and args and args[0] not in rule.options:
            raise ModelError("Invalid args")
        if self.verb == "DIFF" and len(args) == 3 and args[0] != "--full":
            raise ModelError("Invalid args")
        if self.verb == "SEARCH":
            object.__setattr__(self, "search_query", _search_query(args))
        object.__setattr__(self, "arguments", args)


@dataclass(frozen=True, slots=True)
class InitResult:
    """The initialized repository user."""

    user: str

    def __post_init__(self) -> None:
        validate_text(self.user)


@dataclass(frozen=True, slots=True)
class BranchResult:
    """The named branch created or selected by a transition."""

    verb: str
    branch: str

    def __post_init__(self) -> None:
        if type(self.verb) is not str or self.verb not in ("BRANCH", "SWITCH"):
            raise ModelError("Invalid args")
        validate_text(self.branch)


@dataclass(frozen=True, slots=True)
class CommitResult:
    """A branch and its published commit, or a successful unchanged merge."""

    commit: Commit | None
    branch: str

    def __post_init__(self) -> None:
        if self.commit is not None and not isinstance(self.commit, Commit):
            raise ModelError("Invalid args")
        validate_text(self.branch)


@dataclass(frozen=True, slots=True)
class CommitListResult:
    """Detached immutable rows from a commit-list query."""

    verb: str
    commits: tuple[Commit, ...] = ()

    def __post_init__(self) -> None:
        if type(self.verb) is not str or self.verb not in (
            "LOG",
            "ANCESTORS",
            "SEARCH",
        ):
            raise ModelError("Invalid args")
        if not isinstance(self.commits, (tuple, list)):
            raise ModelError("Invalid args")
        rows = tuple(self.commits)
        if any(not isinstance(node, Commit) for node in rows):
            raise ModelError("Invalid args")
        object.__setattr__(self, "commits", rows)


@dataclass(frozen=True, slots=True)
class PathResult:
    """A detached path with optional creation branches in path order."""

    path: tuple[str, ...] | None
    branches: tuple[str | None, ...] | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.path is None:
            if self.branches is not None:
                raise ModelError("Invalid args")
            return
        if not isinstance(self.path, (tuple, list)) or not self.path:
            raise ModelError("Invalid args")
        path = tuple(self.path)
        for node in path:
            validate_text(node)
        object.__setattr__(self, "path", path)
        if self.branches is not None:
            if not isinstance(self.branches, (tuple, list)) or len(
                self.branches
            ) != len(path):
                raise ModelError("Invalid args")
            branches = tuple(self.branches)
            for branch in branches:
                if branch is not None:
                    validate_text(branch)
            object.__setattr__(self, "branches", branches)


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


Result: TypeAlias = (
    InitResult
    | BranchResult
    | CommitResult
    | CommitListResult
    | PathResult
    | DiffResult
    | None
)


_FULL_ID = re.compile(r"c[0-9a-f]{16}")
_SHORT_ID = re.compile(r"(?:[0-9a-f]{6}|[1-9a-f][0-9a-f]{6,15})")


def display_commit_id(value: str) -> str:
    if _FULL_ID.fullmatch(value):
        return value[1:].lstrip("0").zfill(6)
    return value


def expand_commit_id(value: str) -> str:
    if _SHORT_ID.fullmatch(value):
        return "c" + value.zfill(16)
    return value


def _escape_unprintable(value: str) -> str:
    return "".join(
        char if char.isprintable() else json.dumps(char)[1:-1] for char in value
    )


def _quote_diff_line(line: str) -> str:
    return _escape_unprintable(json.dumps(line, ensure_ascii=False))


def _format_diff(result: DiffResult) -> str:
    rows = result.rows
    if not rows or (not result.full and all(prefix == "  " for prefix, _ in rows)):
        return "No differences\n"

    rendered = []
    omitted = 0
    for index, (prefix, line) in enumerate(rows):
        if (
            not result.full
            and prefix == "  "
            and (index == 0 or rows[index - 1][0] == "  ")
            and (index + 1 == len(rows) or rows[index + 1][0] == "  ")
        ):
            omitted += 1
            continue
        if omitted:
            rendered.append(f"... omitted common lines: {omitted} ...\n")
            omitted = 0
        rendered.append(prefix + _quote_diff_line(line) + "\n")
    if omitted:
        rendered.append(f"... omitted common lines: {omitted} ...\n")
    return "".join(rendered)


def _commit_label(identifier: str, branch: str | None, *, separator: str) -> str:
    label = _escape_unprintable(display_commit_id(identifier))
    if branch is None:
        return label
    escaped = branch.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    return f"{label}{separator}[{_escape_unprintable(escaped)}]"


def _format_commit_row(node: Commit) -> str:
    label = _commit_label(node.hash, node.branch, separator=" ")
    author = _escape_unprintable(node.author)
    timestamp = _escape_unprintable(node.timestamp)
    return f"commit {label} {author} ({timestamp})\n    {_escape_unprintable(node.message)}\n"


def format_result(result: Result) -> str:
    """Render success data in the CLI format, with a final LF per line."""
    if isinstance(result, DiffResult):
        return _format_diff(result)
    if isinstance(result, PathResult):
        if result.path is None:
            return "No path\n"
        branches = result.branches or (None,) * len(result.path)
        nodes = (
            _commit_label(node, branch, separator="")
            for node, branch in zip(result.path, branches)
        )
        return "Path: " + " -> ".join(nodes) + "\n"
    if isinstance(result, CommitListResult):
        if not result.commits:
            return {
                "LOG": "No commits",
                "ANCESTORS": "No ancestors",
                "SEARCH": "No matches",
            }[result.verb] + "\n"
        return "\n".join(map(_format_commit_row, result.commits))
    if isinstance(result, InitResult):
        return (
            'Initialized repository.\nCurrent branch: "main"\n'
            "Current user: " + quote(result.user) + "\n"
        )
    if isinstance(result, BranchResult):
        prefix = (
            "Created branch: " if result.verb == "BRANCH" else "Switched to branch: "
        )
        return prefix + quote(result.branch) + "\n"
    if isinstance(result, CommitResult):
        commit = result.commit
        if commit is None:
            return "Already up to date\n"
        return _format_commit_row(commit)
    return ""
