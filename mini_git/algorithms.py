"""Pure graph, indexed search, stable sorting and logical-line diff algorithms."""

from collections import deque
from typing import AbstractSet, Callable, Mapping, Sequence

from .repository import Commit, ModelError, message_tokens, quote, validate_text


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


def creation_order(
    commits: Mapping[str, Commit], candidates: Sequence[str] | AbstractSet[str]
) -> tuple[Commit, ...]:
    """Read selected commits and order them by increasing creation sequence.

    Repository assigns unique sequences and publishes parents before children.
    O(C + C log C) time and O(C) temporary space for C candidates.
    """
    return tuple(
        merge_sort(
            [commits[node] for node in candidates], key=lambda node: node.sequence
        )
    )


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


def search_keywords(
    commits: Mapping[str, Commit],
    keyword_index: Mapping[str, AbstractSet[str]],
    query: str,
) -> tuple[Commit, ...]:
    """Intersect whole-token postings and order only the matching commits."""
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
    return creation_order(commits, candidates)


def search_author(
    commits: Mapping[str, Commit],
    author_index: Mapping[str, AbstractSet[str]],
    author: str,
) -> tuple[Commit, ...]:
    """Look up the exact author and order only their matching commits."""
    validate_text(author)
    candidates = author_index.get(author, frozenset())
    if not candidates:
        return ()
    return creation_order(commits, candidates)


def _known_commit(commits: Mapping[str, Commit], node: str) -> None:
    validate_text(node)
    if node not in commits:
        raise ModelError("Unknown commit: " + quote(node))


def ancestors(commits: Mapping[str, Commit], node: str) -> tuple[Commit, ...]:
    """Collect distinct ancestors and order them by creation sequence."""
    _known_commit(commits, node)
    reached = set()
    pending = list(commits[node].parents)
    while pending:
        parent = pending.pop()
        if parent not in reached:
            reached.add(parent)
            pending.extend(commits[parent].parents)
    reached.discard(node)
    return creation_order(commits, reached)


def _path_to_target(node: str, target: str, following: Mapping[str, str]) -> list[str]:
    """Build one path iteratively from already selected next hops."""
    path = [node]
    while path[-1] != target:
        path.append(following[path[-1]])
    return path


def shortest_path(
    commits: Mapping[str, Commit], first: str, second: str
) -> tuple[str, ...] | None:
    """Undirected BFS, then choose next hops on decreasing-distance edges.

    Only competing candidates build temporary full joined paths. A fixed prefix
    preserves suffix comparison, even for variable/prefix/Unicode IDs. Graph/BFS
    work is O(V+E); assembly/comparison is O(E*L) worst case, with O(V+E+L)
    extra space, where L bounds a complete joined path's characters. No per-node
    suffix strings, recursion or all-path enumeration are retained.
    """
    validate_text(first)
    validate_text(second)
    for node in (first, second):
        if node not in commits:
            raise ModelError("Unknown commit: " + quote(node))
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
    following = {}
    for node in levels[1:]:
        next_node = None
        for neighbor in adjacency[node]:
            if distances[neighbor] == distances[node] - 1:
                if next_node is None:
                    next_node = neighbor
                elif "->".join(
                    _path_to_target(neighbor, second, following)
                ) < "->".join(_path_to_target(next_node, second, following)):
                    next_node = neighbor
        following[node] = next_node
    return tuple(_path_to_target(first, second, following))


def line_diff(old: Sequence[str], new: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Full direct suffix-LCS table, common first, deletion on length ties.

    O(m*n) cells/time plus line equality costs; O(m+n) output and full input
    storage are additional. No implicit size limit or truncation.
    """
    m, n = len(old), len(new)
    table = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        for j in range(n - 1, -1, -1):
            table[i][j] = (
                1 + table[i + 1][j + 1]
                if old[i] == new[j]
                else max(table[i + 1][j], table[i][j + 1])
            )
    rows = []
    i = j = 0
    while i < m and j < n:
        if old[i] == new[j]:
            rows.append(("  ", old[i]))
            i += 1
            j += 1
        elif table[i + 1][j] >= table[i][j + 1]:
            rows.append(("- ", old[i]))
            i += 1
        else:
            rows.append(("+ ", new[j]))
            j += 1
    rows.extend(("- ", old[k]) for k in range(i, m))
    rows.extend(("+ ", new[k]) for k in range(j, n))
    return tuple(rows)
