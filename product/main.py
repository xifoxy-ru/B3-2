"""Mini Git P2: atomic metadata model, validated commands and isolated REPL I/O.

Later-phase queries/bonuses are explicitly capability-gated. Publication copies
mappings, trading linear creation cost for a single, fault-atomic assignment.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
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
    properties. The private _create_node path supports future merge parents.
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


# P2 validates the final grammar; later-phase execution remains explicitly gated.
_VERBS = frozenset(('INIT', 'BRANCH', 'SWITCH', 'COMMIT', 'LOG', 'PATH',
                    'ANCESTORS', 'SEARCH', 'MERGE', 'DIFF', 'EXIT', 'QUIT'))
_ONE_ARG = frozenset(('INIT', 'BRANCH', 'SWITCH', 'COMMIT', 'ANCESTORS', 'MERGE'))
_DEFERRED = frozenset(('LOG', 'PATH', 'ANCESTORS', 'SEARCH', 'MERGE', 'DIFF'))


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
    Deferred verbs cannot produce success data in this partial build.
    """

    verb: str
    values: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        counts = {'INIT': 1, 'BRANCH': 1, 'SWITCH': 1, 'COMMIT': 3,
                  'EXIT': 0, 'QUIT': 0}
        if type(self.verb) is not str or self.verb not in counts or not isinstance(
            self.values, (tuple, list)
        ):
            raise ModelError('Invalid args')
        values = tuple(self.values)
        if len(values) != counts[self.verb]:
            raise ModelError('Invalid args')
        for value in values:
            validate_text(value)
        object.__setattr__(self, 'values', values)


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


def execute_command(repo: Repository, command: Command) -> CommandResult:
    """Connect a validated command to P1 state APIs, returning only success data.

    P2 capability guard: validated later-phase commands reject after the init
    gate (DIFF is exempt). This temporary guard performs no lookup/file I/O and
    is replaced in P3/P4/P5; it is not final-contract feature acceptance.
    """
    if not isinstance(command, Command):
        raise ModelError('Invalid args')
    verb, args = command.verb, command.arguments
    if verb not in ('INIT', 'DIFF', 'EXIT', 'QUIT'):
        repo._require_init()
    if verb in _DEFERRED:
        raise ModelError('Command not implemented: ' + quote(verb))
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


def format_result(result: CommandResult) -> str:
    """Render success data with exact ASCII JSON quoting and final LF per line."""
    verb, values = result.verb, result.values
    if verb == 'INIT':
        return ('Initialized repository.\nCurrent branch: "main"\n'
                'Current user: ' + quote(values[0]) + '\n')
    if verb == 'BRANCH':
        return 'Created branch: ' + quote(values[0]) + '\n'
    if verb == 'SWITCH':
        return 'Switched to branch: ' + quote(values[0]) + '\n'
    if verb == 'COMMIT':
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
