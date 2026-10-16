"""Immutable metadata model and atomic repository state publication."""

import json
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Callable, Mapping, Sequence

MAX_SEQUENCE = (1 << 64) - 1


class ModelError(ValueError):
    """Expected contract rejection; its text is ready for future CLI rendering."""


def validate_text(value: str) -> None:
    """Require a nonblank, control-free string without normalizing its contents."""
    if (
        type(value) is not str
        or not value.strip()
        or any(unicodedata.category(char) == "Cc" for char in value)
    ):
        raise ModelError("Invalid args")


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
            raise ModelError("Invalid args")
        parents = tuple(self.parents)
        for parent in parents:
            validate_text(parent)
        if len(set(parents)) != len(parents):
            raise ModelError("Invalid args")
        if type(self.sequence) is not int or self.sequence < 1:
            raise ModelError("Invalid args")
        object.__setattr__(self, "parents", parents)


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
    """Defensively detach caller-owned mappings before read-only publication."""
    return MappingProxyType(dict(values))


def _seal_owned(values: dict) -> Mapping:
    """Seal an exclusively owned dict without copying; private publication only.

    The caller must finish all mutations first, retain no escaping mutable
    alias, and store only immutable values. Never use for caller-owned inputs.
    """
    return MappingProxyType(values)


def _utc_now() -> datetime:
    """Default clock dependency; called only during a successful creation attempt."""
    return datetime.now(timezone.utc)


def _timestamp(clock_value: datetime) -> str:
    """Normalize an aware clock result to exact UTC with six fractional digits."""
    if not isinstance(clock_value, datetime) or clock_value.utcoffset() is None:
        raise ValueError("Clock must return a timezone-aware datetime")
    value = clock_value.astimezone(timezone.utc)
    return (
        f"{value.year:04d}-{value.month:02d}-{value.day:02d}T"
        f"{value.hour:02d}:{value.minute:02d}:{value.second:02d}."
        f"{value.microsecond:06d}Z"
    )


class Repository:
    """Own symbolic HEAD, tips, nodes, graph and postings as one atomic state.

    Public model API: init, branch, switch, commit, snapshot and read-only state
    properties and merge. The private _create_node path publishes merge parents.
    Only new-to-existing edges are published, so no cycle can be introduced.
    Clock/start injection is a constructor dependency, never a CLI option.
    """

    def __init__(
        self, *, allocator_start: int = 1, clock: Callable[[], datetime] | None = None
    ) -> None:
        if (
            type(allocator_start) is not int
            or not 1 <= allocator_start <= MAX_SEQUENCE + 1
        ):
            raise ModelError("Invalid args")
        if clock is not None and not callable(clock):
            raise ModelError("Invalid args")
        self._clock = _utc_now if clock is None else clock
        self._state = RepositorySnapshot(
            user=None,
            head=None,
            branches=_readonly({}),
            commits=_readonly({}),
            parents=_readonly({}),
            children=_readonly({}),
            keyword_index=_readonly({}),
            author_index=_readonly({}),
            next_sequence=allocator_start,
        )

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
            raise ModelError("Repository not initialized")

    def init(self, user: str) -> None:
        """Create unborn main and set the one session user after value validation."""
        validate_text(user)
        if self._state.user is not None:
            raise ModelError("Repository already initialized")
        self._state = replace(
            self._state, user=user, head="main", branches=_readonly({"main": None})
        )

    def branch(self, name: str) -> None:
        """Copy the current tip; duplicate-name rejection precedes unborn rejection."""
        validate_text(name)
        self._require_init()
        state = self._state
        if name in state.branches:
            raise ModelError("Branch already exists: " + quote(name))
        tip = state.branches[state.head]
        if tip is None:
            raise ModelError("No commits yet")
        branches = dict(state.branches)
        branches[name] = tip
        self._state = replace(state, branches=_seal_owned(branches))

    def switch(self, name: str) -> None:
        """Move symbolic HEAD by exact name; switching to current HEAD is a no-op."""
        validate_text(name)
        self._require_init()
        if name not in self._state.branches:
            raise ModelError("Unknown branch: " + quote(name))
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
            raise ModelError("Unknown branch: " + quote(target))
        current_tip = state.branches[state.head]
        target_tip = state.branches[target]
        if current_tip is None or target_tip is None:
            raise ModelError("No commits yet")
        if target == state.head or target_tip == current_tip:
            return None
        message = "Merge branch " + quote(target) + " into " + quote(state.head)
        return self._create_node(message, (current_tip, target_tip))

    def _create_node(self, message: str, parents: Sequence[str]) -> Commit:
        """Validate ordered existing distinct parents, stage all data, publish once.

        This internal general constructor is not a fixture mutation API. It uses
        the current user, normal allocator and clock, advances the current tip,
        and cannot rewrite a node or inject an arbitrary hash/author/edge.
        """
        validate_text(message)
        if not isinstance(parents, (tuple, list)):
            raise ModelError("Invalid args")
        parent_ids = tuple(parents)
        for parent in parent_ids:
            validate_text(parent)
        self._require_init()
        state = self._state
        seen = set()
        for parent in parent_ids:
            if parent in seen:
                raise ModelError("Invalid args")
            if parent not in state.commits:
                raise ModelError("Unknown commit: " + quote(parent))
            seen.add(parent)
        if state.next_sequence > MAX_SEQUENCE:
            raise ModelError("Hash space exhausted")
        sequence = state.next_sequence
        node = Commit(
            f"c{sequence:016x}",
            message,
            state.user,
            _timestamp(self._clock()),
            parent_ids,
            sequence,
        )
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

        staged = RepositorySnapshot(
            user=state.user,
            head=state.head,
            branches=_seal_owned(branches),
            commits=_seal_owned(commits),
            parents=_seal_owned(parent_map),
            children=_seal_owned(children),
            keyword_index=_seal_owned(keywords),
            author_index=_seal_owned(authors),
            next_sequence=sequence + 1,
        )
        self._state = staged
        return node
