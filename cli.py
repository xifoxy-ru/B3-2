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
    BranchResult as BranchResult,
    Command as Command,
    CommitListResult as CommitListResult,
    CommitResult as CommitResult,
    DiffResult as DiffResult,
    InitResult as InitResult,
    MergeUnchangedResult as MergeUnchangedResult,
    PathResult as PathResult,
    Result,
    format_result as format_result,
    parse_command as parse_command,
)
from repository import Commit as Commit, ModelError, Repository, quote, validate_text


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


def execute_command(repo: Repository, command: Command) -> Result:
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
        if node is None:
            return MergeUnchangedResult()
        return CommitResult(node.hash, branch, node.message)

    order = creation_order if isinstance(repo, Repository) else None
    if verb == "LOG":
        if args:
            if args[0] == "--sort-by=date":
                sort_key = lambda node: (node.timestamp, node.sequence)  # noqa: E731
            else:
                sort_key = lambda node: (node.author, node.sequence)  # noqa: E731
            return CommitListResult(
                verb, merge_sort(tuple(repo.commits.values()), key=sort_key)
            )
        return CommitListResult(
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
        return CommitListResult(verb, rows)
    if verb == "ANCESTORS":
        return CommitListResult(verb, ancestors(repo.commits, args[0], order=order))
    if verb == "PATH":
        return PathResult(shortest_path(repo.commits, *args))
    if verb == "INIT":
        repo.init(args[0])
        return InitResult(args[0])
    if verb == "BRANCH":
        repo.branch(args[0])
        return BranchResult(verb, args[0])
    if verb == "SWITCH":
        repo.switch(args[0])
        return BranchResult(verb, args[0])
    if verb == "COMMIT":
        branch = repo.head
        node = repo.commit(args[0])
        return CommitResult(node.hash, branch, node.message)
    return None


def run_repl(
    *, stdin=None, stdout=None, stderr=None, repository: Repository | None = None
) -> None:
    """Own prompts/I/O; resolve default streams at call time.

    Domain errors continue; interrupts and unexpected failures propagate.
    Before-publication faults preserve state; output faults do not roll back
    an already published successful model transition.
    """
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    repo = Repository() if repository is None else repository
    while True:
        stdout.write("mini-git> ")
        stdout.flush()
        line = stdin.readline()
        if line == "":
            break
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
            break
