"""Command execution routing, file reads and REPL I/O."""

import os
import stat
import sys

from .algorithms import (
    ancestors,
    line_diff,
    merge_sort,
    search_author,
    search_keywords,
    shortest_path,
)
from .cli_protocol import (
    BranchResult,
    Command,
    CommitListResult,
    CommitResult,
    DiffResult,
    InitResult,
    PathResult,
    Result,
    display_commit_id,
    expand_commit_id,
    format_result,
    parse_command,
)
from .repository import ModelError, Repository, quote, validate_text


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
    if verb in ("LOG", "SEARCH", "ANCESTORS", "PATH"):
        repo._require_init()
    if verb == "DIFF":
        old_path, new_path = args[-2:]
        old = read_text_lines(old_path)
        new = read_text_lines(new_path)
        return DiffResult(line_diff(old, new), full=len(args) == 3)
    if verb == "LOG":
        if args:
            if args[0] == "--sort-by=date":
                sort_key = lambda node: (node.timestamp, node.sequence)  # noqa: E731
            else:
                sort_key = lambda node: (node.author, node.sequence)  # noqa: E731
            return CommitListResult(
                verb, merge_sort(tuple(repo.commits.values()), key=sort_key)
            )
        return CommitListResult(verb, tuple(repo.commits.values()))
    if command.search_query is not None:
        mode, query = command.search_query
        if mode == "author":
            rows = search_author(repo.commits, repo.author_index, query)
        else:
            rows = search_keywords(repo.commits, repo.keyword_index, query)
        return CommitListResult(verb, rows)
    if verb in ("ANCESTORS", "PATH"):
        ids = []
        for value in args:
            node = value if value in repo.commits else expand_commit_id(value)
            if node not in repo.commits:
                raise ModelError("Unknown commit: " + quote(display_commit_id(value)))
            ids.append(node)
        if verb == "ANCESTORS":
            return CommitListResult(verb, ancestors(repo.commits, ids[0]))
        path = shortest_path(repo.commits, *ids)
        branches = tuple(repo.commits[node].branch for node in path) if path else None
        return PathResult(path, branches)
    if verb == "INIT":
        repo.init(args[0])
        return InitResult(args[0])
    if verb == "BRANCH":
        repo.branch(args[0])
        return BranchResult(verb, args[0])
    if verb == "SWITCH":
        repo.switch(args[0])
        return BranchResult(verb, args[0])
    if verb in ("COMMIT", "MERGE"):
        branch = repo.head
        node = repo.commit(args[0]) if verb == "COMMIT" else repo.merge(args[0])
        return CommitResult(node, branch)
    return None


def run_repl(
    *, stdin=None, stdout=None, stderr=None, repository: Repository | None = None
) -> None:
    """Own prompts/I/O; resolve default streams at call time.

    Domain errors continue; interrupts and unexpected failures propagate.
    Before-publication faults preserve state; output faults do not roll back
    an already published successful model transition.
    """
    interactive = (
        stdin is None
        and stdout is None
        and sys.stdin is sys.__stdin__
        and sys.stdout is sys.__stdout__
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )
    if interactive:
        try:
            import readline  # noqa: F401
        except ImportError:
            pass

    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    repo = Repository() if repository is None else repository
    prompt = "mini-git> "
    while True:
        if interactive:
            try:
                line = input(prompt)
            except EOFError:
                break
        else:
            stdout.write(prompt)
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
