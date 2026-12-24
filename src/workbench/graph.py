"""A read-only graph of every project and learning path, for finding the items a chat is about.

The YAML files in workbench-data stay the only stored form. `build_graph` turns the server's
snapshot (their parsed content) into nodes and links in memory, which takes milliseconds, so the
graph is thrown away and rebuilt whenever the data changes and can never disagree with it.

Nodes are the projects and learning paths ("cards") and every item in them. Links are what the
data already says: an item is part of another, needs another, a project sits under an item of its
parent project, a learning path supports a project.

`WorkGraph.find` ranks items by keywords (BM25), then follows the links of the best matches one
step, so the parent, the parts and the dependencies of a match come back with it.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, NamedTuple

CardKind = Literal["project", "learning"]
Relation = Literal["part of", "has part", "needs", "needed by", "supports", "supported by"]

# Lists holding the parts of a card or an item
_PART_KEYS = ("phases", "topics", "subtopics", "components")
# BM25's usual constants: how fast repeated words stop counting, and how much length matters
_K1 = 1.2
_B = 0.75
_STOPWORDS = frozenset(
    "a an and are as at be by for from in into is it its no not now of on or so than that the then "
    "this to was when with".split()
)
# Names sharing at least this part of their words are treated as the same thing
LOOKALIKE_SHARE = 0.6


class NodeKey(NamedTuple):
    """A card (item is "") or one item in it. Item ids are only unique within their card."""

    kind: CardKind
    card: str
    item: str = ""


@dataclass
class Node:
    key: NodeKey
    name: str
    status: str
    summary: str = ""
    notes: str = ""
    # Names from the card down to the item's parent
    path: tuple[str, ...] = ()
    words: Counter[str] = field(default_factory=Counter)

    @property
    def is_open(self) -> bool:
        return self.status not in ("done", "archived")


@dataclass
class Linked:
    """An item one link away from a match."""

    node: Node
    relation: Relation
    of: Node


def words(text: str) -> list[str]:
    """Lowercase words and numbers without stopwords; a plural "s" is dropped from longer words."""
    out = []
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if len(word) < 2 or word in _STOPWORDS:
            continue
        out.append(word[:-1] if len(word) > 4 and word.endswith("s") else word)
    return out


def looks_like(a: str, b: str) -> bool:
    """Whether two item names share most of their words, in any order, and all their numbers."""
    if set(re.findall(r"\d+", a)) != set(re.findall(r"\d+", b)):
        return False  # "Problem set 3" and "Problem set 4" are different things
    first, second = set(words(a)), set(words(b))
    if not first or not second:
        return a.strip().casefold() == b.strip().casefold()
    return len(first & second) / len(first | second) >= LOOKALIKE_SHARE


class WorkGraph:
    def __init__(self) -> None:
        self.nodes: dict[NodeKey, Node] = {}
        self.links: dict[NodeKey, list[tuple[Relation, NodeKey]]] = {}

    def _add_node(self, node: Node) -> None:
        self.nodes[node.key] = node
        self.links.setdefault(node.key, [])

    def _link(self, a: NodeKey, relation: Relation, b: NodeKey, reverse: Relation) -> None:
        """Link two nodes both ways; ignored when either does not exist."""
        if a in self.nodes and b in self.nodes:
            self.links[a].append((relation, b))
            self.links[b].append((reverse, a))

    def neighbours(self, key: NodeKey) -> list[tuple[Relation, Node]]:
        return [(relation, self.nodes[other]) for relation, other in self.links.get(key, [])]

    def card_nodes(self, kind: CardKind, card: str) -> list[Node]:
        """A card's own node and every item in it."""
        return [n for k, n in self.nodes.items() if k.kind == kind and k.card == card]

    def search(self, text: str, within: Iterable[Node] | None = None, limit: int = 5) -> list[Node]:
        """The nodes whose words match `text` best, best first; none when no word matches."""
        pool = list(self.nodes.values()) if within is None else list(within)
        wanted = set(words(text))
        if not pool or not wanted:
            return []
        average = sum(n.words.total() for n in pool) / len(pool) or 1
        containing = {w: sum(1 for n in pool if w in n.words) for w in wanted}

        def score(node: Node) -> float:
            length = _K1 * (1 - _B + _B * node.words.total() / average)
            total = 0.0
            for word in wanted:
                count = node.words.get(word, 0)
                if count:
                    rarity = math.log(
                        1 + (len(pool) - containing[word] + 0.5) / (containing[word] + 0.5)
                    )
                    total += rarity * count * (_K1 + 1) / (count + length)
            return total

        scored = [(score(n), n) for n in pool]
        ranked = sorted((pair for pair in scored if pair[0] > 0), key=lambda pair: -pair[0])
        return [node for _, node in ranked[:limit]]

    def linked(self, nodes: list[Node], limit: int) -> list[Linked]:
        """Items one link away from `nodes` and not among them, those of the first nodes first."""
        seen = {n.key for n in nodes}
        out: list[Linked] = []
        for node in nodes:
            near = [(r, n) for r, n in self.neighbours(node.key) if n.key.item]
            # Open items are what a chat may have to update, so they come before finished ones
            for relation, other in sorted(near, key=lambda pair: not pair[1].is_open):
                if other.key not in seen:
                    seen.add(other.key)
                    out.append(Linked(other, relation, node))
        return out[:limit]

    def find(
        self, text: str, within: Iterable[Node] | None = None, matches: int = 5, linked: int = 12
    ) -> tuple[list[Node], list[Linked]]:
        """The best matches for `text`, and the items directly linked to them."""
        found = self.search(text, within, matches)
        return found, self.linked(found, linked)


def _text(node: dict[str, Any], key: str) -> str:
    value = node.get(key)
    return value if isinstance(value, str) else ""


def _count_words(raw: dict[str, Any], *extra: str) -> Counter[str]:
    entries = [e for e in raw.get("items") or [] if isinstance(e, str)]
    texts = [_text(raw, k) for k in ("name", "summary", "description", "notes")]
    return Counter(words(" ".join([_text(raw, "id").replace("-", " "), *texts, *entries, *extra])))


def _add_items(
    graph: WorkGraph,
    card: NodeKey,
    owner: NodeKey,
    raw_owner: dict[str, Any],
    path: tuple[str, ...],
) -> list[tuple[NodeKey, str]]:
    """Add everything nested under `raw_owner`; returns (item, needed id) pairs to link afterwards."""
    needs: list[tuple[NodeKey, str]] = []
    for list_key in _PART_KEYS:
        for raw in raw_owner.get(list_key) or []:
            if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
                continue
            key = NodeKey(card.kind, card.card, raw["id"])
            graph._add_node(
                Node(
                    key=key,
                    name=_text(raw, "name"),
                    status=_text(raw, "status") or "not_started",
                    summary=_text(raw, "summary"),
                    notes=_text(raw, "notes"),
                    path=path,
                    words=_count_words(raw, *path),
                )
            )
            graph._link(key, "part of", owner, "has part")
            needs += [(key, dep) for dep in raw.get("depends_on") or [] if isinstance(dep, str)]
            needs += _add_items(graph, card, key, raw, (*path, _text(raw, "name")))
    return needs


def build_graph(snapshot: dict[str, Any]) -> WorkGraph:
    """The graph of a server snapshot's projects and learning paths."""
    graph = WorkGraph()
    cards: list[tuple[NodeKey, dict[str, Any]]] = []
    sections: tuple[tuple[CardKind, str], ...] = (("project", "projects"), ("learning", "learning"))
    for kind, section in sections:
        for raw in snapshot.get(section) or []:
            if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
                continue
            card = NodeKey(kind, raw["id"])
            cards.append((card, raw))
            name = _text(raw, "name")
            graph._add_node(
                Node(
                    key=card,
                    name=name,
                    status=_text(raw, "status"),
                    summary=_text(raw, "description"),
                    words=_count_words(raw),
                )
            )
            for item, needed in _add_items(graph, card, card, raw, (name,)):
                graph._link(item, "needs", NodeKey(kind, card.card, needed), "needed by")
    # Links between cards, once every card is there
    for card, raw in cards:
        if isinstance(raw.get("parent"), str) and isinstance(raw.get("under"), str):
            under = NodeKey("project", raw["parent"], raw["under"])
            graph._link(card, "part of", under, "has part")
        for project in raw.get("related_projects") or []:
            if isinstance(project, str):
                graph._link(card, "supports", NodeKey("project", project), "supported by")
    return graph
