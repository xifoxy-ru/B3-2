"""Immutable commit metadata with live mutable repository storage."""

import json
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Sequence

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
    """Own live mutable maps and scalar fields for one in-memory session.

    Retained mappings and postings observe later updates; callers must treat
    them as repository-owned. Commit nodes remain immutable. Validation, clock
    and token preparation precede writes. In-place allocation or asynchronous
    failures during updates do not promise rollback or thread safety.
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
        self.user: str | None = None
        self.head: str | None = None
        self.branches: dict[str, str | None] = {}
        self.commits: dict[str, Commit] = {}
        self.keyword_index: dict[str, set[str]] = {}
        self.author_index: dict[str, set[str]] = {}
        self.next_sequence = allocator_start

    def _require_init(self) -> None:
        if self.user is None:
            raise ModelError("Repository not initialized")

    def init(self, user: str) -> None:
        """Create unborn main and set the one session user after value validation."""
        validate_text(user)
        if self.user is not None:
            raise ModelError("Repository already initialized")
        self.user = user
        self.head = "main"
        self.branches["main"] = None

    def branch(self, name: str) -> None:
        """Copy the current tip; duplicate-name rejection precedes unborn rejection."""
        validate_text(name)
        self._require_init()
        if name in self.branches:
            raise ModelError("Branch already exists: " + quote(name))
        tip = self.branches[self.head]
        if tip is None:
            raise ModelError("No commits yet")
        self.branches[name] = tip

    def switch(self, name: str) -> None:
        """Move symbolic HEAD by exact name; switching to current HEAD is a no-op."""
        validate_text(name)
        self._require_init()
        if name not in self.branches:
            raise ModelError("Unknown branch: " + quote(name))
        if name != self.head:
            self.head = name

    def commit(self, message: str) -> Commit:
        """Create a root on unborn main, otherwise a child of the current tip."""
        validate_text(message)
        self._require_init()
        tip = self.branches[self.head]
        return self._create_node(message, () if tip is None else (tip,))

    def merge(self, target: str) -> Commit | None:
        """Create ordered current/target parents, or successful same-tip no-op.

        Check existence then unborn tips before no-op; distinct tips always
        create a new node, including ancestor relationships (no fast-forward).
        Reuse indexed creation with preparation before writes and session author.
        """
        validate_text(target)
        self._require_init()
        if target not in self.branches:
            raise ModelError("Unknown branch: " + quote(target))
        current_tip = self.branches[self.head]
        target_tip = self.branches[target]
        if current_tip is None or target_tip is None:
            raise ModelError("No commits yet")
        if target == self.head or target_tip == current_tip:
            return None
        message = "Merge branch " + quote(target) + " into " + quote(self.head)
        return self._create_node(message, (current_tip, target_tip))

    def _create_node(self, message: str, parents: Sequence[str]) -> Commit:
        """Validate parents and prepare fallible inputs before in-place updates.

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
        seen = set()
        for parent in parent_ids:
            if parent in seen:
                raise ModelError("Invalid args")
            if parent not in self.commits:
                raise ModelError("Unknown commit: " + quote(parent))
            seen.add(parent)
        if self.next_sequence > MAX_SEQUENCE:
            raise ModelError("Hash space exhausted")
        sequence = self.next_sequence
        node = Commit(
            f"c{sequence:016x}",
            message,
            self.user,
            _timestamp(self._clock()),
            parent_ids,
            sequence,
        )
        tokens = message_tokens(message)
        self.commits[node.hash] = node
        self.branches[self.head] = node.hash
        for token in tokens:
            self.keyword_index.setdefault(token, set()).add(node.hash)
        self.author_index.setdefault(self.user, set()).add(node.hash)
        self.next_sequence = sequence + 1
        return node
