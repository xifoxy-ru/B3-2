"""Command execution routing, file reads and REPL I/O; protocol reexports."""

import os
import stat
import sys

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
from cli_protocol import (
    Command as Command,
)
from cli_protocol import (
    CommandResult as CommandResult,
)
from cli_protocol import (
    DiffResult as DiffResult,
)
from cli_protocol import (
    GraphResult as GraphResult,
)
from cli_protocol import (
    format_result as format_result,
)
from cli_protocol import (
    parse_command as parse_command,
)
from repository import Commit as Commit
from repository import ModelError, Repository, quote, validate_text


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
