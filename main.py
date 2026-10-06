"""Mini Git P5: atomic metadata model, validated commands and isolated REPL I/O.

All contracted queries/bonuses are implemented. Publication copies
mappings, trading linear creation cost for a single, fault-atomic assignment.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from collections import deque
import heapq
import os
import stat
import json
import shlex
import sys
from types import MappingProxyType
from typing import Callable, Mapping, Sequence
import unicodedata

MAX_SEQUENCE = (1 << 64) - 1


class ModelError(ValueError):
    """Expected contract rejection; its text is ready for future CLI rendering."""


def validate_text(value: str) -> None:
    """Require a nonblank, control-free string without normalizing its contents."""
    if type(value) is not str or not value.strip() or any(
        unicodedata.category(char) == 'Cc' for char in value
    ):
        raise ModelError('Invalid args')


def quote(value: str) -> str:
    """Render an already validated user value using the contract's ASCII JSON."""
    return json.dumps(value, ensure_ascii=True)


def message_tokens(message: str) -> frozenset[str]:
    """Extract case-insensitive whole tokens, keeping punctuation and deduplicating."""
    return frozenset(token.lower() for token in message.split())


@dataclass(frozen=True, slots=True)
class Commit:
    """Immutable node metadata; copy parent input to eliminate nested aliases."""

    hash: str
    message: str
    author: str
    timestamp: str
    parents: tuple[str, ...]
    sequence: int

    def __post_init__(self) -> None:
        for value in (self.hash, self.message, self.author, self.timestamp):
            validate_text(value)
        if not isinstance(self.parents, (tuple, list)):
            raise ModelError('Invalid args')
        parents = tuple(self.parents)
        for parent in parents:
            validate_text(parent)
        if len(set(parents)) != len(parents):
            raise ModelError('Invalid args')
        if type(self.sequence) is not int or self.sequence < 1:
            raise ModelError('Invalid args')
        object.__setattr__(self, 'parents', parents)


@dataclass(frozen=True, slots=True)
class RepositorySnapshot:
    """Read-only point-in-time state; nested mappings and collections are immutable."""

    user: str | None
    head: str | None
    branches: Mapping[str, str | None]
    commits: Mapping[str, Commit]
    parents: Mapping[str, tuple[str, ...]]
    children: Mapping[str, frozenset[str]]
    keyword_index: Mapping[str, frozenset[str]]
    author_index: Mapping[str, frozenset[str]]
    next_sequence: int


def _readonly(values: dict) -> Mapping:
    """Detach and seal a newly constructed mapping before publication."""
    return MappingProxyType(dict(values))


def _utc_now() -> datetime:
    """Default clock dependency; called only during a successful creation attempt."""
    return datetime.now(timezone.utc)


def _timestamp(clock_value: datetime) -> str:
    """Normalize an aware clock result to exact UTC with six fractional digits."""
    if not isinstance(clock_value, datetime) or clock_value.utcoffset() is None:
        raise ValueError('Clock must return a timezone-aware datetime')
    value = clock_value.astimezone(timezone.utc)
    return (f'{value.year:04d}-{value.month:02d}-{value.day:02d}T'
            f'{value.hour:02d}:{value.minute:02d}:{value.second:02d}.'
            f'{value.microsecond:06d}Z')


class Repository:
    """Own symbolic HEAD, tips, nodes, graph and postings as one atomic state.

    Public model API: init, branch, switch, commit, snapshot and read-only state
    properties and merge. The private _create_node path publishes merge parents.
    Only new-to-existing edges are published, so no cycle can be introduced.
    Clock/start injection is a constructor dependency, never a CLI option.
    """

    def __init__(self, *, allocator_start: int = 1,
                 clock: Callable[[], datetime] | None = None) -> None:
        if type(allocator_start) is not int or not 1 <= allocator_start <= MAX_SEQUENCE + 1:
            raise ModelError('Invalid args')
        if clock is not None and not callable(clock):
            raise ModelError('Invalid args')
        self._clock = _utc_now if clock is None else clock
        self._state = RepositorySnapshot(None, None, *(_readonly({}) for _ in range(6)),
                                         allocator_start)

    def snapshot(self) -> RepositorySnapshot:
        """Return an immutable snapshot that stays stable across future transitions."""
        return self._state

    @property
    def user(self) -> str | None:
        return self._state.user

    @property
    def head(self) -> str | None:
        return self._state.head

    @property
    def branches(self) -> Mapping[str, str | None]:
        return self._state.branches

    @property
    def commits(self) -> Mapping[str, Commit]:
        return self._state.commits

    @property
    def parents(self) -> Mapping[str, tuple[str, ...]]:
        return self._state.parents

    @property
    def children(self) -> Mapping[str, frozenset[str]]:
        return self._state.children

    @property
    def keyword_index(self) -> Mapping[str, frozenset[str]]:
        return self._state.keyword_index

    @property
    def author_index(self) -> Mapping[str, frozenset[str]]:
        return self._state.author_index

    @property
    def next_sequence(self) -> int:
        return self._state.next_sequence

    def _require_init(self) -> None:
        if self._state.user is None:
            raise ModelError('Repository not initialized')

    def init(self, user: str) -> None:
        """Create unborn main and set the one session user after value validation."""
        validate_text(user)
        if self._state.user is not None:
            raise ModelError('Repository already initialized')
        self._state = replace(self._state, user=user, head='main',
                              branches=_readonly({'main': None}))

    def branch(self, name: str) -> None:
        """Copy the current tip; duplicate-name rejection precedes unborn rejection."""
        validate_text(name)
        self._require_init()
        state = self._state
        if name in state.branches:
            raise ModelError('Branch already exists: ' + quote(name))
        tip = state.branches[state.head]
        if tip is None:
            raise ModelError('No commits yet')
        branches = dict(state.branches)
        branches[name] = tip
        self._state = replace(state, branches=_readonly(branches))

    def switch(self, name: str) -> None:
        """Move symbolic HEAD by exact name; switching to current HEAD is a no-op."""
        validate_text(name)
        self._require_init()
        if name not in self._state.branches:
            raise ModelError('Unknown branch: ' + quote(name))
        if name != self._state.head:
            self._state = replace(self._state, head=name)

    def commit(self, message: str) -> Commit:
        """Create a root on unborn main, otherwise a child of the current tip."""
        validate_text(message)
        self._require_init()
        tip = self._state.branches[self._state.head]
        return self._create_node(message, () if tip is None else (tip,))

    def merge(self, target: str) -> Commit | None:
        """Create ordered current/target parents, or successful same-tip no-op.

        Check existence then unborn tips before no-op; distinct tips always
        create a new node, including ancestor relationships (no fast-forward).
        Reuse the fault-atomic indexed publication path and session author.
        """
        validate_text(target)
        self._require_init()
        state = self._state
        if target not in state.branches:
            raise ModelError('Unknown branch: ' + quote(target))
        current_tip = state.branches[state.head]
        target_tip = state.branches[target]
        if current_tip is None or target_tip is None:
            raise ModelError('No commits yet')
        if target == state.head or target_tip == current_tip:
            return None
        message = 'Merge branch ' + quote(target) + ' into ' + quote(state.head)
        return self._create_node(message, (current_tip, target_tip))

    def _create_node(self, message: str, parents: Sequence[str]) -> Commit:
        """Validate ordered existing distinct parents, stage all data, publish once.

        This internal general constructor is not a fixture mutation API. It uses
        the current user, normal allocator and clock, advances the current tip,
        and cannot rewrite a node or inject an arbitrary hash/author/edge.
        """
        validate_text(message)
        if not isinstance(parents, (tuple, list)):
            raise ModelError('Invalid args')
        parent_ids = tuple(parents)
        for parent in parent_ids:
            validate_text(parent)
        self._require_init()
        state = self._state
        seen = set()
        for parent in parent_ids:
            if parent in seen:
                raise ModelError('Invalid args')
            if parent not in state.commits:
                raise ModelError('Unknown commit: ' + quote(parent))
            seen.add(parent)
        if state.next_sequence > MAX_SEQUENCE:
            raise ModelError('Hash space exhausted')
        sequence = state.next_sequence
        node = Commit(f'c{sequence:016x}', message, state.user,
                      _timestamp(self._clock()), parent_ids, sequence)
        commits, branches = dict(state.commits), dict(state.branches)
        parent_map, children = dict(state.parents), dict(state.children)
        keywords, authors = dict(state.keyword_index), dict(state.author_index)
        commits[node.hash] = node
        branches[state.head] = node.hash
        parent_map[node.hash] = parent_ids
        children[node.hash] = frozenset()
        for parent in parent_ids:
            children[parent] = children[parent] | {node.hash}
        for token in message_tokens(message):
            keywords[token] = keywords.get(token, frozenset()) | {node.hash}
        authors[state.user] = authors.get(state.user, frozenset()) | {node.hash}
        staged = RepositorySnapshot(state.user, state.head, _readonly(branches),
                                    _readonly(commits), _readonly(parent_map),
                                    _readonly(children), _readonly(keywords),
                                    _readonly(authors), sequence + 1)
        self._state = staged
        return node


def topological_order(commits: Mapping[str, Commit],
                      candidates: Sequence[str] | frozenset[str] | None = None) -> tuple[Commit, ...]:
    """Kahn order on the induced view, selecting the lowest available sequence.

    Heap entries use hash only as a deterministic tie for synthetic equal
    sequences. Candidate mode accesses only candidate nodes and their parents.
    Cost O(V + E + V log V), with additional hash comparison costs on ties;
    O(V + E) temporary space. Inputs are consistent immutable DAG views.
    """
    included = set(commits) if candidates is None else set(candidates)
    indegree = {}
    children = {node: [] for node in included}
    available = []
    for node in included:
        count = 0
        for parent in commits[node].parents:
            if parent in included:
                count += 1
                children[parent].append(node)
        indegree[node] = count
        if count == 0:
            heapq.heappush(available, (commits[node].sequence, node))
    output = []
    while available:
        _, node = heapq.heappop(available)
        output.append(commits[node])
        for child in children[node]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(available, (commits[child].sequence, child))
    if len(output) != len(included):
        raise ValueError('Graph must be acyclic')
    return tuple(output)


def merge_sort(values: Sequence, *, key: Callable = lambda value: value) -> list:
    """Return a stable ascending copy, comparing only keys via <.

    Keys are evaluated once per input. Average/worst O(n log n) comparisons,
    O(n) live temporary array storage and O(log n) recursion; input copying
    and key evaluation cost O(n) plus callable costs. String comparisons add
    their own length costs. The caller's sequence is never modified.
    """
    decorated = [(key(value), value) for value in values]

    def merge_range(items: list) -> list:
        if len(items) < 2:
            return items
        middle = len(items) // 2
        left = merge_range(items[:middle])
        right = merge_range(items[middle:])
        merged = []
        i = j = 0
        while i < len(left) and j < len(right):
            # Prefer the left input on equal keys without comparing values.
            if right[j][0] < left[i][0]:
                merged.append(right[j])
                j += 1
            else:
                merged.append(left[i])
                i += 1
        merged.extend(left[i:])
        merged.extend(right[j:])
        return merged

    return [value for _, value in merge_range(decorated)]


def insertion_sort(values: Sequence, *, key: Callable = lambda value: value) -> list:
    """Stable ascending copy with O(1) state beyond the O(n) returned copy.

    Best O(n), average/worst O(n**2) comparisons/moves. A held key is evaluated
    once per insertion; predecessor keys are reevaluated per comparison, so
    callable/string cost must be included. No caller input mutation occurs.
    """
    output = list(values)
    for i in range(1, len(output)):
        value = output[i]
        value_key = key(value)
        j = i - 1
        while j >= 0 and value_key < key(output[j]):
            output[j + 1] = output[j]
            j -= 1
        output[j + 1] = value
    return output


def search_keywords(commits: Mapping[str, Commit],
                    keyword_index: Mapping[str, frozenset[str]],
                    query: str) -> tuple[Commit, ...]:
    """AND whole split/lower/dedup tokens and order their induced DAG.

    Missing postings return immediately. Intersect smallest posting first,
    then only candidate lookups/parents are visited; never scan commits.
    Cost includes query text/hash work, posting intersection and candidate
    graph O(C + parent references + C log C), not constant-time search.
    """
    validate_text(query)
    postings = []
    for token in message_tokens(query):
        posting = keyword_index.get(token, frozenset())
        if not posting:
            return ()
        postings.append(posting)
    smallest = min(postings, key=len)
    candidates = set(smallest)
    for posting in postings:
        candidates.intersection_update(posting)
        if not candidates:
            return ()
    return topological_order(commits, frozenset(candidates))


def search_author(commits: Mapping[str, Commit],
                  author_index: Mapping[str, frozenset[str]],
                  author: str) -> tuple[Commit, ...]:
    """Exact original author posting lookup plus candidate induced-DAG order.

    No lower/casefold/normalization or whole-store scan. O(author hash cost
    + C + candidate parent references + C log C) time, candidate graph space.
    """
    validate_text(author)
    candidates = author_index.get(author, frozenset())
    if not candidates:
        return ()
    return topological_order(commits, candidates)


def _known_commit(commits: Mapping[str, Commit], node: str) -> None:
    validate_text(node)
    if node not in commits:
        raise ModelError('Unknown commit: ' + quote(node))


def ancestors(commits: Mapping[str, Commit], node: str) -> tuple[Commit, ...]:
    """Collect parent reachability, excluding self; order its induced graph.

    Traversal O(A + E_A), plus topological ordering; no repository mutation.
    """
    _known_commit(commits, node)
    reached = set()
    pending = list(commits[node].parents)
    while pending:
        parent = pending.pop()
        if parent not in reached:
            reached.add(parent)
            pending.extend(commits[parent].parents)
    reached.discard(node)
    return topological_order(commits, reached)


def shortest_path(commits: Mapping[str, Commit], first: str,
                  second: str) -> tuple[str, ...] | None:
    """Undirected BFS, then minimum full suffix on decreasing-distance edges.

    Each node keeps one optimal suffix, not every path. A fixed prefix preserves
    suffix comparison, even when hash lengths/prefixes differ. O(V+E) graph/BFS
    work; suffix construction/comparison O(E*L) worst case and O(V*L) space,
    where L bounds a complete joined path's characters. No all-path enumeration.
    """
    validate_text(first)
    validate_text(second)
    _known_commit(commits, first)
    _known_commit(commits, second)
    if first == second:
        return (first,)
    adjacency = {node: set() for node in commits}
    for node in commits:
        for parent in commits[node].parents:
            adjacency[node].add(parent)
            adjacency[parent].add(node)
    distances = {second: 0}
    pending = deque((second,))
    levels = []
    while pending:
        node = pending.popleft()
        levels.append(node)
        for neighbor in adjacency[node]:
            if neighbor not in distances:
                distances[neighbor] = distances[node] + 1
                pending.append(neighbor)
    if first not in distances:
        return None
    suffixes = {second: second}
    following = {}
    for node in levels[1:]:
        best, next_node = None, None
        for neighbor in adjacency[node]:
            if distances[neighbor] == distances[node] - 1:
                candidate = node + '->' + suffixes[neighbor]
                if best is None or candidate < best:
                    best, next_node = candidate, neighbor
        suffixes[node] = best
        following[node] = next_node
    path = [first]
    while path[-1] != second:
        path.append(following[path[-1]])
    return tuple(path)


# P3 retains the final grammar; later-phase execution remains explicitly gated.
def read_text_lines(path: str) -> tuple[str, ...]:
    """Read a regular UTF-8 file completely; classify precheck/open races.

    Universal newlines normalize CRLF/CR. Retain BOM/U+2028 content and all
    empty logical lines, removing exactly one final LF terminator.
    """
    validate_text(path)
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            raise ModelError('Not a file: ' + quote(path))
        if not os.access(path, os.R_OK):
            raise ModelError('Permission denied: ' + quote(path))
        with open(path, 'r', encoding='utf-8', errors='strict', newline=None) as source:
            text = source.read()
    except (FileNotFoundError, NotADirectoryError):
        raise ModelError('File not found: ' + quote(path)) from None
    except IsADirectoryError:
        raise ModelError('Not a file: ' + quote(path)) from None
    except PermissionError:
        raise ModelError('Permission denied: ' + quote(path)) from None
    except UnicodeDecodeError:
        raise ModelError('Invalid UTF-8: ' + quote(path)) from None
    except OSError:
        raise ModelError('Cannot read file: ' + quote(path)) from None
    if not text:
        return ()
    if text.endswith('\n'):
        text = text[:-1]
    return tuple(text.split('\n'))


def line_diff(old: Sequence[str], new: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Full direct suffix-LCS table, common first, deletion on length ties.

    O(m*n) cells/time plus line equality costs; O(m+n) output and full input
    storage are additional. No implicit size limit or truncation.
    """
    m, n = len(old), len(new)
    table = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            table[i][j] = (1 + table[i + 1][j + 1] if old[i] == new[j]
                           else max(table[i + 1][j], table[i][j + 1]))
    rows = []
    i = j = 0
    while i < m and j < n:
        if old[i] == new[j]:
            rows.append(('  ', old[i])); i += 1; j += 1
        elif table[i + 1][j] >= table[i][j + 1]:
            rows.append(('- ', old[i])); i += 1
        else:
            rows.append(('+ ', new[j])); j += 1
    rows.extend(('- ', old[k]) for k in range(i, m))
    rows.extend(('+ ', new[k]) for k in range(j, n))
    return tuple(rows)


@dataclass(frozen=True, slots=True)
class DiffResult:
    """Detached logical-line edit rows, safe for ASCII JSON rendering."""
    rows: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.rows, (tuple, list)):
            raise ModelError('Invalid args')
        rows = []
        for row in self.rows:
            if not isinstance(row, (tuple, list)) or len(row) != 2 or row[0] not in ('  ', '- ', '+ ') or type(row[1]) is not str:
                raise ModelError('Invalid args')
            rows.append(tuple(row))
        object.__setattr__(self, 'rows', tuple(rows))


_VERBS = frozenset(('INIT', 'BRANCH', 'SWITCH', 'COMMIT', 'LOG', 'PATH',
                    'ANCESTORS', 'SEARCH', 'MERGE', 'DIFF', 'EXIT', 'QUIT'))
_ONE_ARG = frozenset(('INIT', 'BRANCH', 'SWITCH', 'COMMIT', 'ANCESTORS', 'MERGE'))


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
            raise ModelError('Invalid args')
        if not isinstance(self.arguments, (tuple, list)):
            raise ModelError('Invalid args')
        args = tuple(self.arguments)
        for value in args:
            validate_text(value)
        valid = False
        if self.verb in _ONE_ARG:
            valid = len(args) == 1
        elif self.verb in ('PATH', 'DIFF'):
            valid = len(args) == 2
        elif self.verb in ('EXIT', 'QUIT'):
            valid = not args
        elif self.verb == 'LOG':
            valid = not args or (len(args) == 1 and args[0] in
                                 ('--sort-by=date', '--sort-by=author'))
        elif self.verb == 'SEARCH' and len(args) == 1:
            value = args[0]
            if value.startswith('--author='):
                validate_text(value[len('--author='):])
                valid = True
            else:
                valid = not value.startswith('--')
        if not valid:
            raise ModelError('Invalid args')
        object.__setattr__(self, 'arguments', args)


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Immutable success data; values are user, branch, or hash/branch/message.

    EXIT/QUIT contain no values. No result or formatter performs I/O.
    MERGE has either no values for no-op or COMMIT-compatible values.
    """

    verb: str
    values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        counts = {'INIT': 1, 'BRANCH': 1, 'SWITCH': 1, 'COMMIT': 3,
                  'EXIT': 0, 'QUIT': 0, 'MERGE': (0, 3)}
        if type(self.verb) is not str or self.verb not in counts or not isinstance(
            self.values, (tuple, list)
        ):
            raise ModelError('Invalid args')
        values = tuple(self.values)
        allowed = counts[self.verb] if isinstance(counts[self.verb], tuple) else (counts[self.verb],)
        if len(values) not in allowed:
            raise ModelError('Invalid args')
        for value in values:
            validate_text(value)
        object.__setattr__(self, 'values', values)


@dataclass(frozen=True, slots=True)
class GraphResult:
    """Detached immutable graph query data, separate from transition results."""

    verb: str
    commits: tuple[Commit, ...] = ()
    path: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.verb not in ('LOG', 'ANCESTORS', 'PATH', 'SEARCH'):
            raise ModelError('Invalid args')
        if not isinstance(self.commits, (tuple, list)) or (self.path is not None
                and not isinstance(self.path, (tuple, list))):
            raise ModelError('Invalid args')
        rows = tuple(self.commits)
        if any(not isinstance(node, Commit) for node in rows):
            raise ModelError('Invalid args')
        path = None if self.path is None else tuple(self.path)
        if self.verb == 'PATH':
            if rows or path == ():
                raise ModelError('Invalid args')
            if path is not None:
                for node in path:
                    validate_text(node)
        elif path is not None:
            raise ModelError('Invalid args')
        object.__setattr__(self, 'commits', rows)
        object.__setattr__(self, 'path', path)


def parse_command(line: str) -> Command | None:
    """Parse one raw string using POSIX shlex, without expansion or comments.

    A blank token list is no action; a quoted empty verb remains unknown.
    Syntax/value validation completes before any repository checks occur.
    """
    if type(line) is not str:
        raise ModelError('Invalid args')
    try:
        tokens = shlex.split(line, comments=False, posix=True)
    except ValueError:
        raise ModelError('Invalid args') from None
    if not tokens:
        return None
    original = tokens[0]
    verb = original.upper()
    if verb not in _VERBS:
        raise ModelError('Unknown command: ' + quote(original))
    return Command(verb, tuple(tokens[1:]))


def execute_command(repo: Repository, command: Command) -> CommandResult | GraphResult | DiffResult:
    """Connect a validated command to state APIs and immutable graph queries, returning only success data.

    All contracted commands are supported; DIFF reads both inputs and computes
    all rows before formatter I/O. SEARCH visits only index candidates; sorted
    LOG uses pure ascending keys independently of parent precedence.
    """
    if not isinstance(command, Command):
        raise ModelError('Invalid args')
    verb, args = command.verb, command.arguments
    if verb not in ('INIT', 'DIFF', 'EXIT', 'QUIT'):
        repo._require_init()
    if verb == 'DIFF':
        old = read_text_lines(args[0])
        new = read_text_lines(args[1])
        return DiffResult(line_diff(old, new))
    if verb == 'MERGE':
        branch = repo.head
        node = repo.merge(args[0])
        return CommandResult(verb, () if node is None else (node.hash, branch, node.message))
    if verb == 'LOG':
        if args:
            sort_key = (lambda node: (node.timestamp, node.sequence)) if args[0] == '--sort-by=date' else (lambda node: (node.author, node.sequence))
            return GraphResult(verb, merge_sort(tuple(repo.commits.values()), key=sort_key))
        return GraphResult(verb, topological_order(repo.commits))
    if verb == 'SEARCH':
        if args[0].startswith('--author='):
            rows = search_author(repo.commits, repo.author_index, args[0][len('--author='):])
        else:
            rows = search_keywords(repo.commits, repo.keyword_index, args[0])
        return GraphResult(verb, rows)
    if verb == 'ANCESTORS':
        return GraphResult(verb, ancestors(repo.commits, args[0]))
    if verb == 'PATH':
        return GraphResult(verb, path=shortest_path(repo.commits, *args))
    if verb == 'INIT':
        repo.init(args[0])
        return CommandResult(verb, (args[0],))
    if verb == 'BRANCH':
        repo.branch(args[0])
        return CommandResult(verb, (args[0],))
    if verb == 'SWITCH':
        repo.switch(args[0])
        return CommandResult(verb, (args[0],))
    if verb == 'COMMIT':
        branch = repo.head
        node = repo.commit(args[0])
        return CommandResult(verb, (node.hash, branch, node.message))
    return CommandResult(verb)


def format_result(result: CommandResult | GraphResult | DiffResult) -> str:
    """Render success data with exact ASCII JSON quoting and final LF per line."""
    if isinstance(result, DiffResult):
        return ''.join(prefix + quote(line) + '\n' for prefix, line in result.rows) if result.rows else 'No differences\n'
    if isinstance(result, GraphResult):
        if result.verb == 'PATH':
            return ('No path' if result.path is None else 'Path: ' + '->'.join(result.path)) + '\n'
        if not result.commits:
            return {'LOG': 'No commits', 'ANCESTORS': 'No ancestors', 'SEARCH': 'No matches'}[result.verb] + '\n'
        return ''.join(f'commit {node.hash} author={quote(node.author)} '
                       f'timestamp={node.timestamp} message={quote(node.message)}\n'
                       for node in result.commits)
    verb, values = result.verb, result.values
    if verb == 'INIT':
        return ('Initialized repository.\nCurrent branch: "main"\n'
                'Current user: ' + quote(values[0]) + '\n')
    if verb == 'BRANCH':
        return 'Created branch: ' + quote(values[0]) + '\n'
    if verb == 'SWITCH':
        return 'Switched to branch: ' + quote(values[0]) + '\n'
    if verb == 'MERGE' and not values:
        return 'Already up to date\n'
    if verb in ('COMMIT', 'MERGE'):
        return f'Committed {values[0]} on {quote(values[1])}: {quote(values[2])}\n'
    return ''


def run_repl(*, stdin=None, stdout=None, stderr=None,
             repository: Repository | None = None) -> int:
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
            stdout.write('mini-git> ')
            stdout.flush()
            line = stdin.readline()
            if line == '':
                return 0
            if line.endswith('\n'):
                line = line[:-1]
                if line.endswith('\r'):
                    line = line[:-1]
            try:
                command = parse_command(line)
                if command is None:
                    continue
                result = execute_command(repo, command)
            except ModelError as error:
                stderr.write(str(error) + '\n')
                continue
            rendered = format_result(result)
            if rendered:
                stdout.write(rendered)
            if command.verb in ('EXIT', 'QUIT'):
                return 0
    except KeyboardInterrupt:
        stderr.write('Interrupted\n')
        return 130
    except Exception:
        stderr.write('Internal error\n')
        return 1


if __name__ == '__main__':
    sys.exit(run_repl())
