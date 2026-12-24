"""Several changes to one project or learning path at once, as the claude.ai connector sends them.

Pure edits of a round-trip YAML document, like workbench.edits (which does the single steps):
`parse_changes` checks the input, `apply_changes` makes every change or raises EditError, and
`changes_between` says in words how two versions of a card differ.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from workbench import edits
from workbench.commitmsg import describe_item_change
from workbench.edits import EditError
from workbench.graph import CardKind, looks_like

MAX_CHANGES = 40
UPDATE_KEYS = ("item_id", "status", "notes", "summary", "depends_on")
ADD_KEYS = (
    "name",
    "new_id",
    "parent_id",
    "status",
    "notes",
    "summary",
    "depends_on",
    "different_from",
)
# How many ids a commit subject names before it says "+N more"
_SUBJECT_IDS = 4


@dataclass
class Change:
    """One change: an update of `item_id`, or a new item when `item_id` is None."""

    item_id: str | None = None
    name: str = ""
    new_id: str | None = None
    parent_id: str | None = None
    status: str | None = None
    # Text fields to write: notes and/or summary (an empty text clears an existing one)
    fields: dict[str, str] = field(default_factory=dict)
    depends_on: list[str] | None = None
    different_from: list[str] = field(default_factory=list)


@dataclass
class Applied:
    """What one change did."""

    item_id: str
    name: str
    added: bool
    # "phase", "topic", "component" or "subtopic" for a new item
    label: str = ""
    parent_id: str | None = None
    did: str = ""
    # The notes this change replaced, if there were any
    old_notes: str = ""


@dataclass
class ApplyResult:
    applied: list[Applied]
    rolled_up: edits.RollUp


def _id_list(raw: dict[str, Any], key: str) -> list[str] | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise EditError(f"'{key}' must be a list of ids")
    return [edits.require_slug(v, f"{key} id") for v in value]


def _parse_change(raw: object) -> Change:
    if not isinstance(raw, dict):
        raise EditError("Each change must be an object")
    raw = {k: v for k, v in raw.items() if v is not None}
    updating = "item_id" in raw
    allowed = UPDATE_KEYS if updating else ADD_KEYS
    unknown = sorted(str(k) for k in raw if k not in allowed)
    if unknown:
        what = "change to an existing item" if updating else "new item"
        raise EditError(
            f"Unsupported field(s) for a {what}: {', '.join(unknown)} (allowed: {', '.join(allowed)})"
        )
    change = Change(
        depends_on=_id_list(raw, "depends_on"), different_from=_id_list(raw, "different_from") or []
    )
    for key in ("notes", "summary"):
        if key in raw:
            if not isinstance(raw[key], str):
                raise EditError(f"'{key}' must be a string")
            change.fields[key] = raw[key]
    if "status" in raw:
        change.status = raw["status"]  # which statuses exist depends on the kind of card
    if updating:
        change.item_id = edits.require_slug(raw["item_id"], "item_id")
        if change.status is None and not change.fields and change.depends_on is None:
            raise EditError(f"Nothing to change for '{change.item_id}'")
        return change
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise EditError("A change needs 'item_id' (an existing item) or 'name' (a new one)")
    change.name = name.strip()
    if "parent_id" in raw:
        change.parent_id = edits.require_slug(raw["parent_id"], "parent_id")
    if "new_id" in raw:
        change.new_id = edits.require_slug(raw["new_id"], "new_id")
    return change


def parse_changes(raw: object) -> list[Change]:
    """Check a list of changes before anything is touched."""
    if not isinstance(raw, list) or not raw:
        raise EditError("'changes' must be a non-empty list")
    if len(raw) > MAX_CHANGES:
        raise EditError(
            f"At most {MAX_CHANGES} changes at once (got {len(raw)}); send the rest next"
        )
    return [_parse_change(item) for item in raw]


def _locate(kind: CardKind, doc: Any, card_id: str, item_id: str) -> edits.Location:
    if kind == "project":
        return edits.require_project_item(doc, card_id, item_id)
    return edits.require_learning_location(doc, card_id, item_id)


def _walk(node: Any, owner_id: str | None = None) -> list[tuple[Any, str | None]]:
    """Every item under `node` with the id of the item holding it (None at the top level)."""
    out: list[tuple[Any, str | None]] = []
    for child in edits.children(node, edits.ITEM_LIST_KEYS):
        out.append((child, owner_id))
        out.extend(_walk(child, str(child.get("id"))))
    return out


def _refuse_lookalikes(kind: CardKind, doc: Any, changes: list[Change]) -> None:
    """Refuse new items whose name is nearly that of an existing one, unless told they differ."""
    existing = [
        (str(node.get("id")), str(node.get("name") or ""), f"[{node.get('status')}]", owner)
        for node, owner in _walk(doc)
    ]
    waiting = [s for s in doc.get("suggestions") or [] if hasattr(s, "get")]
    existing += [
        (str(s.get("id")), str(s.get("name") or ""), "[suggestion in the inbox]", None)
        for s in waiting
    ]
    problems: list[str] = []
    for change in changes:
        if change.item_id is not None:
            continue
        for item_id, name, state, owner in existing:
            # Learning paths repeat names under different topics (Exercises, Problem sets)
            comparable = kind == "project" or owner == change.parent_id
            if (
                comparable
                and item_id not in change.different_from
                and looks_like(change.name, name)
            ):
                problems.append(f"'{change.name}' looks like '{name}' ({item_id}) {state}")
    if problems:
        raise EditError(
            f"Nothing was saved: {'; '.join(problems)}. Update the existing item instead, or, if "
            "it really is something else, list its id in different_from.",
            status_code=409,
        )


def _set_dependencies(
    kind: CardKind, doc: Any, card_id: str, item_id: str, deps: list[str]
) -> None:
    if kind == "project":
        edits.set_project_item_dependencies(doc, card_id, item_id, deps)
    else:
        edits.set_learning_item_dependencies(doc, card_id, item_id, deps)


def apply_changes(kind: CardKind, doc: Any, card_id: str, changes: list[Change]) -> ApplyResult:
    """Make every change in `doc`, or raise EditError (the caller then throws `doc` away).

    New items come first, in the order given, so later ones can go under earlier ones by their
    `new_id`; dependencies come last, once every item they may name exists.
    """
    _refuse_lookalikes(kind, doc, changes)
    done: dict[int, Applied] = {}
    rolled: edits.RollUp = []
    add = edits.add_project_item if kind == "project" else edits.add_learning_item
    for index, change in enumerate(changes):
        if change.item_id is None:
            new_id, label = add(
                doc,
                card_id,
                parent_id=change.parent_id,
                name=change.name,
                item_id=change.new_id,
                status=change.status or "not_started",
                summary=change.fields.get("summary", ""),
                notes=change.fields.get("notes", ""),
            )
            done[index] = Applied(new_id, change.name, True, label, change.parent_id, "added")
    for index, change in enumerate(changes):
        if change.item_id is None:
            continue
        node = _locate(kind, doc, card_id, change.item_id).node
        old_notes = str(node.get("notes") or "") if "notes" in change.fields else ""
        if change.fields:
            if kind == "project":
                edits.set_project_item_fields(doc, card_id, change.item_id, dict(change.fields))
            else:
                edits.set_learning_item_fields(doc, card_id, change.item_id, dict(change.fields))
        if change.status is not None:
            set_status = (
                edits.set_project_item_status
                if kind == "project"
                else edits.set_learning_item_status
            )
            rolled += set_status(doc, card_id, change.item_id, change.status)
        did = (
            []
            if change.status is None and not change.fields
            else [describe_item_change(change.status, dict(change.fields))]
        )
        if change.depends_on is not None:
            did.append("dependencies")
        done[index] = Applied(
            change.item_id,
            str(node.get("name") or ""),
            False,
            did=", ".join(did),
            old_notes=old_notes,
        )
    for index, change in enumerate(changes):
        if change.depends_on is not None:
            _set_dependencies(kind, doc, card_id, done[index].item_id, change.depends_on)
    # An item set in this batch keeps the status it was given; only name the other parents
    named = {a.item_id for a in done.values()}
    parents = list(dict.fromkeys(step for step in rolled if step[0] not in named))
    return ApplyResult([done[i] for i in sorted(done)], parents)


def _some(ids: list[str]) -> str:
    more = len(ids) - _SUBJECT_IDS
    return ", ".join(ids[:_SUBJECT_IDS]) + (f" +{more} more" if more > 0 else "")


def commit_summary(result: ApplyResult) -> tuple[str | None, str]:
    """(item the commit is about, or None for the whole card; summary) for a set of changes."""
    suffix = edits.describe_roll_up(result.rolled_up)
    if len(result.applied) == 1:
        only = result.applied[0]
        if only.added:
            return only.parent_id, f"add {only.label} {only.item_id}{suffix}"
        return only.item_id, only.did + suffix
    parts = []
    added = [a.item_id for a in result.applied if a.added]
    if added:
        parts.append(f"add {_some(added)}")
    by_action: dict[str, list[str]] = {}
    for a in result.applied:
        if not a.added:
            by_action.setdefault(a.did, []).append(a.item_id)
    parts += [f"{did}: {_some(ids)}" for did, ids in by_action.items()]
    return None, "; ".join(parts) + suffix


# Not a change someone made to the card: bookkeeping, and the inbox, which a save never touches
_CARD_KEYS_IGNORED = frozenset({"schema_version", "id", "origin", "updated", "suggestions"})


def _fields_changed(old: Any, new: Any, ignored: frozenset[str]) -> list[str]:
    """Which fields differ, items below aside; the status with its old and new value."""
    out: list[str] = []
    for key in dict.fromkeys([*old, *new]):
        if key in ignored or key in edits.ITEM_LIST_KEYS:
            continue
        before, after = old.get(key) or None, new.get(key) or None
        if before != after:
            out.append(f"status {before} -> {after}" if key == "status" else f"{key} changed")
    return out


def changes_between(kind: CardKind, old: Any, new: Any) -> list[str]:
    """How two versions of a card differ, one short line per item; [] when nothing that matters."""
    top = "top level"
    before = {str(n.get("id")): (n, owner or top) for n, owner in _walk(old)}
    after = {str(n.get("id")): (n, owner or top) for n, owner in _walk(new)}
    out: list[str] = []
    if card := _fields_changed(old, new, _CARD_KEYS_IGNORED):
        name = "project" if kind == "project" else "learning path"
        out.append(f"the {name} itself: {', '.join(card)}")
    for item_id, (node, owner) in after.items():
        if item_id not in before:
            out.append(f"{item_id} is new: {node.get('name')} [{node.get('status')}]")
            continue
        old_node, old_owner = before[item_id]
        did = _fields_changed(old_node, node, frozenset({"id"}))
        if old_owner != owner:
            did.insert(0, f"moved: {old_owner} -> {owner}")
        if did:
            joined = ", ".join(did)
            out.append(f"{item_id} {joined}" if old_owner != owner else f"{item_id}: {joined}")
    out += [f"{item_id} was removed" for item_id in before if item_id not in after]

    # Order, among the items that were and still are in the same place
    stayed = [i for i in after if i in before and before[i][1] == after[i][1]]
    for owner in dict.fromkeys(after[i][1] for i in stayed):
        here = {i for i in stayed if after[i][1] == owner}
        if [i for i in before if i in here] != [i for i in after if i in here]:
            out.append(f"the order in {owner} changed")
    return out
