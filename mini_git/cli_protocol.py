"""Pure command grammar, immutable success data and exact text formatting."""

import shlex
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from .repository import Commit, ModelError, quote, validate_text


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
    "DIFF": _CommandRule((2,)),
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
    """A detached nonempty path, or None when no path exists."""

    path: tuple[str, ...] | None

    def __post_init__(self) -> None:
        if self.path is None:
            return
        if not isinstance(self.path, (tuple, list)) or not self.path:
            raise ModelError("Invalid args")
        path = tuple(self.path)
        for node in path:
            validate_text(node)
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


Result: TypeAlias = (
    InitResult
    | BranchResult
    | CommitResult
    | CommitListResult
    | PathResult
    | DiffResult
    | None
)


def format_result(result: Result) -> str:
    """Render success data with exact ASCII JSON quoting and final LF per line."""
    if isinstance(result, DiffResult):
        if not result.rows:
            return "No differences\n"
        return "".join(prefix + quote(line) + "\n" for prefix, line in result.rows)
    if isinstance(result, PathResult):
        return (
            "No path" if result.path is None else "Path: " + "->".join(result.path)
        ) + "\n"
    if isinstance(result, CommitListResult):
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
        return f"Committed {commit.hash} on {quote(result.branch)}: {quote(commit.message)}\n"
    return ""
