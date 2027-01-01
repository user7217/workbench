"""Combine two edits of the same card that were made at the same time.

`base` is the card both sides started from, `here` the server's version (edited on the dashboard or
by a claude.ai chat) and `there` the version on GitHub (pushed by another computer). Items are
matched by id, so what counts is what happened to an item, not where its lines are in the file:

- changes to different items, or to different fields of one item, are all kept;
- an item deleted on one side and changed on the other is kept, and a `Clash` says so;
- when both sides set the same field, `here` stays and the other value goes into a `Clash`, so the
  owner can pick it. No edit is dropped without one. The single exception is the order of items:
  when both sides reorder the same list, the order `here` stays.

Nothing here touches git or the filesystem; workbench.server.combine does the files.
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any, Literal

from ruamel.yaml.comments import CommentedSeq

from workbench import edits
from workbench.edits import ITEM_LIST_KEYS
from workbench.models import Component, LearningPath, Phase, Project, Subtopic, Today, Topic
from workbench.yamlio import parse_iso_date_for_yaml, to_plain_python

CardKind = Literal["project", "learning"]
# "value": both sides set the same field, and `there` can still be picked;
# "kept": one side deleted what the other changed, so it was kept (nothing to pick)
ClashKind = Literal["value", "kept"]

# Fields that are not a decision of the owner: the version here stays without a clash
_QUIET_FIELDS = frozenset({"schema_version", "origin", "day", "added"})
# What makes two entries of a list the same entry; other lists are compared whole
ENTRY_KEYS: dict[str, tuple[str, ...]] = {
    "suggestions": ("id",),
    "repos": ("root_commit",),
    "links": ("url",),
    "references": ("url",),
    "entries": ("kind", "id", "item"),
}
_PARENT_KEYS = ("parent", "under")


@dataclass
class Clash:
    """Two edits that could not both be kept, for the owner to look at."""

    kind: ClashKind
    # The file, relative to the data repository, and the item in it (None: the card itself)
    path: str
    item: str | None
    # The field; "place" for where an item sits, "parent" for a project's parent, "file" for a
    # file that could not be combined, "" when kind is "kept". For one entry of a list, such as a
    # link, the field is the list, and `here` and `there` are the two versions of that entry
    field: str
    here: Any
    there: Any
    card_name: str = ""
    item_name: str = ""
    at: str = ""

    @property
    def id(self) -> str:
        """The same clash gets the same id, so combining twice does not report it twice."""
        parts = [self.kind, self.path, self.item, self.field, self.here, self.there]
        return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()[:12]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, **asdict(self)}


@dataclass
class _Spot:
    """Where an item sits in a document."""

    node: Any
    parent: str | None
    key: str
    # The item before it in the same list
    after: str | None

    @property
    def place(self) -> tuple[str | None, str]:
        return (self.parent, self.key)


def _spots(doc: Any) -> dict[str, _Spot]:
    """Every item of a card by id, parents before their parts."""
    out: dict[str, _Spot] = {}

    def walk(owner: Any, owner_id: str | None) -> None:
        for key in ITEM_LIST_KEYS:
            after = None
            for node in owner.get(key) or []:
                if hasattr(node, "get") and isinstance(node.get("id"), str):
                    out[node["id"]] = _Spot(node, owner_id, key, after)
                    after = node["id"]
                    walk(node, node["id"])

    walk(doc, None)
    return out


def _plain(value: Any) -> Any:
    """A value for comparing: a field that is missing and one that is empty are the same."""
    plain = to_plain_python(value)
    return None if plain in ("", [], {}) else plain


def _own_fields(node: Any) -> dict[str, Any]:
    skip = (*ITEM_LIST_KEYS, "updated")
    return {k: v for k, v in ((k, _plain(node[k])) for k in node if k not in skip) if v is not None}


def _entry_key(field: str, entry: Any) -> str:
    plain = to_plain_python(entry)
    keys = ENTRY_KEYS.get(field)
    if keys and isinstance(plain, dict):
        plain = [plain.get(k) for k in keys]
    return json.dumps(plain, sort_keys=True, default=str)


def _by_entry_key(field: str, entries: Any, base: Any = None) -> list[tuple[tuple[str, int], Any]]:
    """Entries with their key; the number tells apart entries with the same key, such as two links
    to one address. An entry gets the number of the one in `base` it is a version of: the one
    equal to it, or else the one with the most fields in common."""
    numbered: dict[str, list[tuple[int, Any]]] = {}
    for entry in base or []:
        same = numbered.setdefault(_entry_key(field, entry), [])
        same.append((len(same) + 1, _plain(entry)))
    last = {key: len(same) for key, same in numbered.items()}

    rows = [(_entry_key(field, entry), _plain(entry), entry) for entry in entries or []]
    numbers: dict[int, int] = {}
    for i, (key, plain, _) in enumerate(rows):
        match = next((s for s in numbered.get(key, []) if s[1] == plain), None)
        if match:
            numbered[key].remove(match)
            numbers[i] = match[0]
    for i, (key, plain, _) in enumerate(rows):
        if i in numbers:
            continue
        if left := numbered.get(key):
            match = max(left, key=lambda s: _fields_in_common(s[1], plain))
            left.remove(match)
            numbers[i] = match[0]
        else:
            last[key] = numbers[i] = last.get(key, 0) + 1
    return [((key, numbers[i]), entry) for i, (key, _, entry) in enumerate(rows)]


def _fields_in_common(one: Any, other: Any) -> int:
    if not (isinstance(one, dict) and isinstance(other, dict)):
        return 0
    return sum(k in other and other[k] == v for k, v in one.items())


def replace_entry(entries: Any, field: str, old: Any, new: Any) -> bool:
    """Put `new` in the place of the entry it is another version of (picking the other version)."""
    key = _entry_key(field, new)
    same = [i for i, e in enumerate(entries or []) if _entry_key(field, e) == key]
    if not same:
        return False
    exact = [i for i in same if _plain(entries[i]) == _plain(old)]
    entries[(exact or same)[0]] = new
    return True


class _CardMerge:
    def __init__(self, path: str, base: Any, here: Any, there: Any, order: type) -> None:
        self.path = path
        self.base, self.doc, self.there = base, here, there
        self.model = order
        self.clashes: list[Clash] = []

    # -- fields ---------------------------------------------------------------------------------

    def clash(self, node: Any, item: str | None, field: str, here: Any, there: Any) -> None:
        kind: ClashKind = "value" if field else "kept"
        self.clashes.append(
            Clash(
                kind=kind,
                path=self.path,
                item=item,
                field=field,
                here=to_plain_python(here),
                there=to_plain_python(there),
                card_name=str(self.doc.get("name") or ""),
                item_name=str(node.get("name") or item) if item else "",
            )
        )

    def merge_fields(self, item: str | None, base: Any, here: Any, there: Any, model: type) -> None:
        order = edits.field_order(model)
        skip = {*ITEM_LIST_KEYS, "updated", "id"}
        if item is None and "parent" in order:
            skip.update(_PARENT_KEYS)
            self._merge_parent(base, here, there, order)
        for field in dict.fromkeys([*there, *base]):
            if field in skip:
                continue
            was, mine, other = base.get(field), here.get(field), there.get(field)
            if _plain(other) in (_plain(was), _plain(mine)):
                continue
            if _plain(mine) == _plain(was):
                self._put(here, field, copy.deepcopy(other), order)
            elif isinstance(mine, list) or isinstance(other, list):
                self._put(here, field, self._merge_list(here, item, field, was, other), order)
            elif field not in _QUIET_FIELDS:
                self.clash(here, item, field, mine, other)

    def _merge_list(
        self, node: Any, item: str | None, field: str, base: Any, there: Any
    ) -> CommentedSeq:
        """Entries added on either side, without those removed on either side."""
        was = dict(_by_entry_key(field, base))
        theirs = dict(_by_entry_key(field, there, base))
        out = CommentedSeq()
        mine = set()
        for key, entry in _by_entry_key(field, node.get(field), base):
            mine.add(key)
            untouched = key in was and _plain(entry) == _plain(was[key])
            if untouched and key not in theirs:
                continue
            if untouched:
                entry = copy.deepcopy(theirs[key])
            elif key in theirs:
                self._merge_entry(node, item, field, was.get(key), entry, theirs[key])
            out.append(entry)
        for key, entry in theirs.items():
            # In `was` but not here: removed here. It only comes back if it was changed there
            if key not in mine and (key not in was or _plain(entry) != _plain(was[key])):
                out.append(copy.deepcopy(entry))
        return out

    def _merge_entry(
        self, node: Any, item: str | None, field: str, base: Any, here: Any, there: Any
    ) -> None:
        """One entry changed on both sides: its fields are combined like those of an item."""
        if not (hasattr(here, "get") and hasattr(there, "get")):
            return
        base = base if hasattr(base, "get") else {}
        taken = {}
        for name in dict.fromkeys([*there, *base]):
            was, mine, other = base.get(name), here.get(name), there.get(name)
            if _plain(other) in (_plain(was), _plain(mine)):
                continue
            if _plain(mine) == _plain(was):
                if other is None:
                    here.pop(name, None)
                else:
                    here[name] = copy.deepcopy(other)
            elif name not in _QUIET_FIELDS:
                taken[name] = to_plain_python(other)
        if taken:
            merged = to_plain_python(here)
            picked = {k: v for k, v in {**merged, **taken}.items() if v is not None}
            self.clash(node, item, field, merged, picked)

    @staticmethod
    def _put(node: Any, field: str, value: Any, order: list[str]) -> None:
        if value is None:
            node.pop(field, None)
        else:
            edits.set_key(node, field, value, order)

    def _merge_parent(self, base: Any, here: Any, there: Any, order: list[str]) -> None:
        """`parent` and `under` only mean something together, so they are one field here."""

        def link(doc: Any) -> dict[str, Any] | None:
            found = {k: doc.get(k) for k in _PARENT_KEYS}
            return found if found["parent"] else None

        was, mine, other = link(base), link(here), link(there)
        if other in (was, mine):
            return
        if mine == was:
            for key in _PARENT_KEYS:
                self._put(here, key, other and other[key], order)
        else:
            self.clash(here, None, "parent", mine, other)

    # -- items ----------------------------------------------------------------------------------

    def item_model(self, spot: _Spot) -> type:
        if self.model is Project:
            return Phase if spot.parent is None else Component
        return Topic if spot.parent is None else Subtopic

    def insert(self, node: Any, parent: str | None, key: str, after: str | None) -> None:
        spots = _spots(self.doc)
        if parent is None:
            owner, model = self.doc, self.model
        else:
            owner, model = spots[parent].node, self.item_model(spots[parent])
        seq = edits.child_list(owner, edits.field_order(model), key)
        ids = [n.get("id") for n in seq]
        if after is None:
            seq.insert(0, node)
        else:
            seq.insert(ids.index(after) + 1 if after in ids else len(ids), node)

    def take_out(self, item: str) -> Any:
        spot = _spots(self.doc)[item]
        owner = self.doc if spot.parent is None else _spots(self.doc)[spot.parent].node
        seq = owner[spot.key]
        seq.pop(next(i for i, n in enumerate(seq) if n is spot.node))
        if not seq and spot.parent is not None:
            del owner[spot.key]
        return spot.node

    def merge_items(self) -> None:
        base, here, there = _spots(self.base), _spots(self.doc), _spots(self.there)
        changed_here = _changed(base, here)
        changed_there = _changed(base, there)

        def touched(spots: dict[str, _Spot], changed: set[str], item: str) -> bool:
            return bool(changed & {item, *edits.collect_item_ids(spots[item].node)})

        came_back: set[str] = set()
        for item, theirs in there.items():
            if item in came_back:
                continue
            now = _spots(self.doc)
            if item in now:
                was = base[item].node if item in base else {}
                self.merge_fields(item, was, now[item].node, theirs.node, self.item_model(theirs))
                if item in base and theirs.place != base[item].place:
                    self._move(item, base[item], theirs)
            elif item in base:
                # Deleted here: it stays deleted unless something in it changed there
                if touched(there, changed_there, item):
                    node = _without(copy.deepcopy(theirs.node), set(now))
                    self.insert(node, theirs.parent, theirs.key, theirs.after)
                    came_back |= {item, *edits.collect_item_ids(node)}
                    self.clash(node, item, "", None, None)
            else:
                node = _without(copy.deepcopy(theirs.node), None)
                self.insert(node, theirs.parent, theirs.key, theirs.after)

        shrunk: list[str] = []
        kept: set[str] = set()
        for item in here:
            now = _spots(self.doc)
            if item not in base or item in there or item in kept or item not in now:
                continue
            node = now[item].node
            # Deleted there: it goes here too, unless something in it changed here
            if touched(now, changed_here, item):
                kept |= edits.subtree_ids(node)
                self.clash(node, item, "", None, None)
                continue
            self.take_out(item)
            if now[item].parent:
                shrunk.append(now[item].parent)

        self._reorder(base, here, there)
        self._drop_lost_dependencies()
        self._roll_up((changed_here | changed_there) & set(_spots(self.doc)), shrunk)

    def _move(self, item: str, was: _Spot, theirs: _Spot) -> None:
        now = _spots(self.doc)
        mine = now[item]
        if mine.place == theirs.place:
            return
        inside = theirs.parent == item or theirs.parent in edits.collect_item_ids(mine.node)
        if mine.place != was.place or inside:
            here = {"parent": mine.parent, "key": mine.key}
            there = {"parent": theirs.parent, "key": theirs.key}
            self.clash(mine.node, item, "place", here, there)
            return
        self.insert(self.take_out(item), theirs.parent, theirs.key, theirs.after)

    def _reorder(self, base: Any, here: Any, there: Any) -> None:
        """Take over a new order made there, when the list was not reordered here."""

        def order(spots: dict[str, _Spot], place: tuple[str | None, str]) -> list[str]:
            return [i for i, s in spots.items() if s.place == place]

        for place in {s.place for s in there.values()}:
            theirs = order(there, place)
            common = [i for i in order(base, place) if i in here and here[i].place == place]
            common = [i for i in common if i in theirs]
            now = _spots(self.doc)
            moved_there = [i for i in theirs if i in common] != common
            moved_here = [i for i in order(here, place) if i in common] != common
            if not moved_there or moved_here:
                continue
            owner = self.doc if place[0] is None else now[place[0]].node
            seq = owner[place[1]]
            wanted = iter([i for i in theirs if i in common])
            nodes = {n.get("id"): n for n in seq}
            ids = [next(wanted) if n.get("id") in common else n.get("id") for n in seq]
            for index, item in enumerate(ids):
                seq[index] = nodes[item]

    def _drop_lost_dependencies(self) -> None:
        """An item can need another one that the other side deleted."""
        spots = _spots(self.doc)
        for spot in spots.values():
            deps = spot.node.get("depends_on")
            if deps and any(d not in spots for d in deps):
                kept = [d for d in deps if d in spots]
                if kept:
                    spot.node["depends_on"] = kept
                else:
                    del spot.node["depends_on"]

    def _roll_up(self, changed: set[str], shrunk: list[str]) -> None:
        project = self.model is Project
        for item in sorted(changed):
            (edits.roll_up_project if project else edits.roll_up_learning)(self.doc, item)
        for item in shrunk:
            (edits.roll_up_project_from if project else edits.roll_up_learning_from)(self.doc, item)

    def set_updated(self) -> None:
        dates = [str(d.get("updated")) for d in (self.doc, self.there) if d.get("updated")]
        if dates:
            newest = max(dates)
            value: datetime.date | str = parse_iso_date_for_yaml(newest)
            edits.set_key(self.doc, "updated", value, edits.field_order(self.model))


def _changed(base: dict[str, _Spot], side: dict[str, _Spot]) -> set[str]:
    """Items that are new on this side, sit somewhere else, or have another text or status."""
    return {
        item
        for item, spot in side.items()
        if item not in base
        or spot.place != base[item].place
        or _own_fields(spot.node) != _own_fields(base[item].node)
    }


def _without(node: Any, gone: set[str] | None) -> Any:
    """The item without the parts named in `gone` (None: without any part)."""
    for key in ITEM_LIST_KEYS:
        parts = node.get(key)
        if not isinstance(parts, list):
            continue
        kept = [] if gone is None else [p for p in parts if p.get("id") not in gone]
        if not kept:
            del node[key]
            continue
        if len(kept) != len(parts):
            node[key] = CommentedSeq(kept)
        for part in kept:
            _without(part, gone)
    return node


def merge_card(kind: CardKind, path: str, base: Any, here: Any, there: Any) -> list[Clash]:
    """Bring what changed in `there` since `base` into `here` (changed in place).

    All three are round-trip documents; `base` is an empty mapping when both sides created the
    card. Returns what could not be combined.
    """
    merge = _CardMerge(path, base, here, there, Project if kind == "project" else LearningPath)
    merge.merge_fields(None, base, here, there, merge.model)
    merge.merge_items()
    merge.set_updated()
    return merge.clashes


def merge_today(path: str, base: Any, here: Any, there: Any) -> list[Clash]:
    """The same for today.yaml, which has no items: fields and the list of entries."""
    merge = _CardMerge(path, base, here, there, Today)
    merge.merge_fields(None, base, here, there, Today)
    return merge.clashes


def place_item(kind: CardKind, doc: Any, item: str, parent: str | None, key: str) -> None:
    """Move an item to the end of another list of the card (picking the other `place`)."""
    merge = _CardMerge("", {}, doc, {}, Project if kind == "project" else LearningPath)
    spots = _spots(doc)
    if parent is not None and (
        parent not in spots or parent == item or parent in edits.collect_item_ids(spots[item].node)
    ):
        raise edits.EditError("The other place for this item no longer exists", status_code=409)
    siblings = [i for i, s in spots.items() if s.place == (parent, key) and i != item]
    merge.insert(merge.take_out(item), parent, key, siblings[-1] if siblings else None)
