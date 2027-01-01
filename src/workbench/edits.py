"""Pure edits of a project/learning round-trip YAML document, shared by the server and the CLI.

Nothing here touches git or the filesystem: each function takes the round-trip document
(ruamel CommentedMap) and changes it in place, raising EditError when the input is invalid
or the target item does not exist. `status_code` classifies the failure (400 bad input,
404 not found, 422 conflicts with the document) and is what the server reports over HTTP.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, get_args

from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import LiteralScalarString

from workbench.identity import slugify_name
from workbench.models import (
    SLUG_PATTERN,
    Component,
    LearningItemStatus,
    LearningPath,
    Phase,
    PhaseStatus,
    Project,
    Subtopic,
    Topic,
)

_SLUG_RE = re.compile(SLUG_PATTERN)
PHASE_STATUSES: tuple[str, ...] = get_args(PhaseStatus)
LEARNING_ITEM_STATUSES: tuple[str, ...] = get_args(LearningItemStatus)

# Lists that hold groups (top level) and nested items inside a project or learning file.
GROUP_KEYS: tuple[str, ...] = ("phases", "topics")
GROUP_CHILD_KEYS: tuple[str, ...] = ("components", "topics", "subtopics")
ITEM_LIST_KEYS: tuple[str, ...] = ("phases", "topics", "subtopics", "components")


class EditError(RuntimeError):
    """An edit could not be applied; status_code is 400/404/422 (the HTTP status the server reports)."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# Input checks
# ---------------------------------------------------------------------------


def require_slug(value: object, label: str) -> str:
    if not isinstance(value, str) or len(value) > 48 or not _SLUG_RE.match(value):
        raise EditError(f"Invalid {label}: {value!r}", status_code=400)
    return value


def require_status(value: object, allowed: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise EditError(
            f"Invalid status: {value!r} (expected one of {', '.join(allowed)})",
            status_code=400,
        )
    return value


def require_position(value: object, label: str = "position") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise EditError(f"'{label}' must be a non-negative integer", status_code=400)
    return value


def check_position(position: int, length: int) -> None:
    if position > length:
        raise EditError(f"Position {position} is out of range (0..{length})", status_code=400)


# ---------------------------------------------------------------------------
# Item lookup
# ---------------------------------------------------------------------------


def children(node: Any, keys: tuple[str, ...]) -> list[Any]:
    out: list[Any] = []
    for key in keys:
        for child in node.get(key) or []:
            if hasattr(child, "get"):
                out.append(child)
    return out


def collect_item_ids(node: Any) -> set[str]:
    """Ids of every group/component/topic/subtopic nested anywhere under a plain or YAML node."""
    ids: set[str] = set()
    if not hasattr(node, "get"):
        return ids
    for key in ITEM_LIST_KEYS:
        kids = node.get(key)
        if not isinstance(kids, list):
            continue
        for child in kids:
            if hasattr(child, "get"):
                if isinstance(child.get("id"), str):
                    ids.add(child["id"])
                ids |= collect_item_ids(child)
    return ids


def subtree_ids(node: Any) -> set[str]:
    return {node["id"]} | collect_item_ids(node)


@dataclass
class Location:
    """Where an item sits: its node, the YAML list holding it, that list's key, and the list's owner."""

    node: Any
    seq: Any
    key: str
    owner: Any
    is_group: bool

    @property
    def index(self) -> int:
        return next(i for i, n in enumerate(self.seq) if n is self.node)


def _locate_in(
    owner: Any, keys: tuple[str, ...], item_id: str, nested: tuple[str, ...] = ("components",)
) -> Location | None:
    """Find item_id in owner's `keys` lists, then (recursively) in each node's `nested` lists."""
    for key in keys:
        seq = owner.get(key)
        if not isinstance(seq, list):
            continue
        for node in seq:
            if not hasattr(node, "get"):
                continue
            if node.get("id") == item_id:
                return Location(node, seq, key, owner, is_group=False)
            found = _locate_in(node, nested, item_id, nested)
            if found is not None:
                return found
    return None


def locate_project_item(doc: Any, item_id: str) -> Location | None:
    """Find a group (phases/topics) first, then a component at any depth."""
    for key in GROUP_KEYS:
        seq = doc.get(key)
        if not isinstance(seq, list):
            continue
        for node in seq:
            if hasattr(node, "get") and node.get("id") == item_id:
                return Location(node, seq, key, doc, is_group=True)
    for group in children(doc, GROUP_KEYS):
        found = _locate_in(group, GROUP_CHILD_KEYS, item_id)
        if found is not None:
            return found
    return None


def require_project_item(doc: Any, project_id: str, item_id: str) -> Location:
    loc = locate_project_item(doc, item_id)
    if loc is None:
        raise EditError(f"Item '{item_id}' not found in project '{project_id}'", status_code=404)
    return loc


def locate_learning_item(doc: Any, item_id: str) -> Location | None:
    """Find a topic (is_group) or a subtopic at any depth of a learning path."""
    seq = doc.get("topics")
    if isinstance(seq, list):
        for node in seq:
            if hasattr(node, "get") and node.get("id") == item_id:
                return Location(node, seq, "topics", doc, is_group=True)
    for topic in children(doc, ("topics",)):
        found = _locate_in(topic, ("subtopics",), item_id, nested=("subtopics",))
        if found is not None:
            return found
    return None


def iter_learning_subtopics(doc: Any) -> Iterator[Any]:
    """Every subtopic node (any depth) under the learning path's topics."""

    def walk(nodes: list[Any]) -> Iterator[Any]:
        for node in nodes:
            yield node
            yield from walk(children(node, ("subtopics",)))

    for topic in children(doc, ("topics",)):
        yield from walk(children(topic, ("subtopics",)))


def iter_component_nodes(doc: Any) -> Iterator[Any]:
    """Every component node (any depth) under the project's groups."""

    def walk(nodes: list[Any]) -> Iterator[Any]:
        for node in nodes:
            yield node
            yield from walk(children(node, ("components",)))

    for group in children(doc, GROUP_KEYS):
        yield from walk(children(group, GROUP_CHILD_KEYS))


# ---------------------------------------------------------------------------
# Status roll-up: a parent's status follows its parts
# ---------------------------------------------------------------------------
#
# An item with parts (a phase/topic, a component with nested components, a learning topic with
# subtopics) is done exactly when every part is done. Finishing the last open part marks the parent
# done; reopening a part, or adding an unfinished one, under a done parent sets the parent back to
# in_progress. Only "done" counts, so a parked part keeps its parent open. Otherwise the parent's
# status is left as it is.
#
# Only the ancestors of the item that changed are brought in line, nearest first, so a parent whose
# status was set by hand somewhere else in the file is never changed by an unrelated edit, and an
# item's own status, as set, is never overridden. A learning import (learning_md) sets every
# level's status explicitly and so does not roll up. Child
# projects attached under an item live in their own files and do not count, and the project's or
# learning path's own status is never changed.

RollUp = list[tuple[str, str]]
"""Statuses a roll-up changed: (item id, new status), nearest parent first."""

_Step = tuple[Any, tuple[str, ...], type]
"""One ancestor on the way down to an item: its node, the keys of its parts, its model."""


def _follow_parts(node: Any, part_keys: tuple[str, ...], model: type) -> str | None:
    """Bring one parent's status in line with its parts; the new status, or None if unchanged."""
    parts = children(node, part_keys)
    if not parts:
        return None
    all_done = all(part.get("status") == "done" for part in parts)
    current = node.get("status")
    if all_done and current != "done":
        new = "done"
    elif not all_done and current == "done":
        new = "in_progress"
    else:
        return None
    set_key(node, "status", new, field_order(model))
    return new


def _path_to(
    node: Any,
    part_keys: tuple[str, ...],
    item_id: str,
    nested: tuple[str, ...] = ("components",),
    model: type = Component,
) -> list[_Step] | None:
    """The ancestors of `item_id` below `node` (outermost first), or None when it is not there.

    Parts below the first level are found in `nested` lists and described by `model`.
    """
    for part in children(node, part_keys):
        if part.get("id") == item_id:
            return []
        below = _path_to(part, nested, item_id, nested, model)
        if below is not None:
            return [(part, nested, model), *below]
    return None


def _project_ancestors(doc: Any, item_id: str) -> list[_Step]:
    for group in children(doc, GROUP_KEYS):
        if group.get("id") == item_id:
            return []
        below = _path_to(group, GROUP_CHILD_KEYS, item_id)
        if below is not None:
            return [(group, GROUP_CHILD_KEYS, Phase), *below]
    return []


def _roll_up(steps: list[_Step]) -> RollUp:
    changes: RollUp = []
    for node, part_keys, model in reversed(steps):
        new = _follow_parts(node, part_keys, model)
        if new is not None:
            changes.append((str(node.get("id")), new))
    return changes


def roll_up_project(doc: Any, item_id: str) -> RollUp:
    """Bring the statuses of `item_id`'s ancestors in line with their parts (not the item's own)."""
    return _roll_up(_project_ancestors(doc, item_id))


def roll_up_project_from(doc: Any, item_id: str) -> RollUp:
    """Like roll_up_project, but starting with `item_id` itself: for an item that just lost a part
    (moved elsewhere or deleted). Does nothing when the item no longer exists."""
    loc = locate_project_item(doc, item_id)
    if loc is None:
        return []
    part_keys = GROUP_CHILD_KEYS if loc.is_group else ("components",)
    step: _Step = (loc.node, part_keys, Phase if loc.is_group else Component)
    return _roll_up([*_project_ancestors(doc, item_id), step])


def _learning_ancestors(doc: Any, item_id: str) -> list[_Step]:
    for topic in children(doc, ("topics",)):
        if topic.get("id") == item_id:
            return []
        below = _path_to(topic, ("subtopics",), item_id, ("subtopics",), Subtopic)
        if below is not None:
            return [(topic, ("subtopics",), Topic), *below]
    return []


def roll_up_learning(doc: Any, item_id: str) -> RollUp:
    """Bring the statuses of a subtopic's ancestors (subtopics, then its topic) in line with
    their parts, nearest first, like roll_up_project. Topics have no parent to update."""
    return _roll_up(_learning_ancestors(doc, item_id))


def roll_up_learning_from(doc: Any, item_id: str) -> RollUp:
    """Like roll_up_project_from, for a topic or subtopic that just lost a part."""
    loc = locate_learning_item(doc, item_id)
    if loc is None:
        return []
    step: _Step = (loc.node, ("subtopics",), Topic if loc.is_group else Subtopic)
    return _roll_up([*_learning_ancestors(doc, item_id), step])


def describe_roll_up(changes: RollUp) -> str:
    """Commit-subject suffix naming what a roll-up changed, e.g. "; mechanics done"."""
    if not changes:
        return ""
    words = {"done": "done", "in_progress": "in progress"}
    return "; " + ", ".join(f"{item} {words.get(st, st)}" for item, st in changes)


# ---------------------------------------------------------------------------
# Field writes
# ---------------------------------------------------------------------------


def yaml_text(value: str) -> str:
    """Multi-line text is written as a YAML literal block (LF line endings) so the file stays readable."""
    value = value.replace("\r\n", "\n")
    return LiteralScalarString(value) if "\n" in value else value


def field_order(model: type) -> list[str]:
    return list(model.model_fields)


def set_key(node: Any, key: str, value: Any, order: list[str]) -> None:
    """Set node[key]; a new key goes after the keys that precede it in the model's field order."""
    if key in node:
        node[key] = value
        return
    rank = order.index(key) if key in order else len(order)
    pos = 0
    for i, existing in enumerate(node.keys()):
        if existing in order and order.index(existing) < rank:
            pos = i + 1
    node.insert(pos, key, value)


def apply_text_fields(node: Any, fields: dict[str, Any], order: list[str]) -> None:
    """Write text fields; an empty value removes optional keys (models default them to "")."""
    for key, value in fields.items():
        if key == "name":
            # Required; an empty name fails model validation rather than being dropped.
            set_key(node, "name", yaml_text(value), order)
        elif key == "items":
            if value:
                set_key(node, "items", CommentedSeq(yaml_text(v) for v in value), order)
            else:
                node.pop("items", None)
        elif value == "":
            node.pop(key, None)
        else:
            set_key(node, key, yaml_text(value), order)


def child_list(node: Any, order: list[str], key: str = "components") -> Any:
    """The node's `components` (or other child) list, created in model field order if missing."""
    seq = node.get(key)
    if not isinstance(seq, list):
        seq = CommentedSeq()
        set_key(node, key, seq, order)
    return seq


def unique_id(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    n = 2
    while True:
        suffix = f"-{n}"
        candidate = base[: 48 - len(suffix)].rstrip("-") + suffix
        if candidate not in taken:
            return candidate
        n += 1


def slug_for_item(name: str) -> str:
    # slugify_name falls back to "project"; an item with no usable characters is "item".
    return slugify_name(name) if re.search(r"[a-z0-9]", name.lower()) else "item"


# ---------------------------------------------------------------------------
# New cards
# ---------------------------------------------------------------------------


def new_card(
    *,
    learning: bool,
    card_id: str,
    name: str,
    status: str,
    updated: Any,
    description: str = "",
    parent: str | None = None,
    under: str | None = None,
) -> CommentedMap:
    """The document of an empty project or learning path, keys in the order the files use."""
    doc = CommentedMap()
    doc["schema_version"] = 1
    doc["id"] = card_id
    doc["name"] = name
    doc["description"] = yaml_text(description)
    doc["status"] = status
    if learning:
        doc["updated"] = updated
        doc["references"] = []
        doc["topics"] = []
        return doc
    if parent is not None:
        doc["parent"] = parent
        doc["under"] = under
    doc["origin"] = "manual"
    doc["updated"] = updated
    doc["repos"] = []
    doc["links"] = []
    doc["phases"] = []
    return doc


# ---------------------------------------------------------------------------
# Project item mutations
# ---------------------------------------------------------------------------


def set_project_item_status(doc: Any, project_id: str, item_id: str, status: str) -> RollUp:
    """Set the status of a phase/topic or a component at any depth.

    The item's ancestors then follow their parts (see roll_up_project); returns what that changed.
    """
    status = require_status(status, PHASE_STATUSES)
    require_project_item(doc, project_id, item_id).node["status"] = status
    return roll_up_project(doc, item_id)


def set_project_item_fields(
    doc: Any, project_id: str, item_id: str, fields: dict[str, Any]
) -> None:
    """Write text fields (name/summary/notes/description/items) of a group or a component."""
    loc = require_project_item(doc, project_id, item_id)
    if loc.is_group and "items" in fields:
        raise EditError("'items' can only be set on components, not phases/topics", 400)
    apply_text_fields(loc.node, fields, field_order(Phase if loc.is_group else Component))


def _check_dependencies(
    doc: Any, project_id: str, item_id: str | None, deps: list[str]
) -> list[str]:
    """Dependencies must be other existing components of the same project, without repeats."""
    known = {str(c.get("id")) for c in iter_component_nodes(doc) if c.get("id") is not None}
    out: list[str] = []
    for dep in deps:
        require_slug(dep, "depends_on id")
        if dep == item_id:
            raise EditError(f"'{item_id}' cannot depend on itself", status_code=400)
        if dep not in known:
            raise EditError(
                f"depends_on '{dep}' is not a component of project '{project_id}'", status_code=404
            )
        if dep not in out:
            out.append(dep)
    return out


def set_project_item_dependencies(doc: Any, project_id: str, item_id: str, deps: list[str]) -> None:
    """Replace a component's depends_on list (an empty list removes it). Phases/topics have none."""
    loc = require_project_item(doc, project_id, item_id)
    if loc.is_group:
        raise EditError("depends_on can only be set on components, not phases/topics", 400)
    deps = _check_dependencies(doc, project_id, item_id, deps)
    if deps:
        seq = CommentedSeq(deps)
        seq.fa.set_flow_style()
        set_key(loc.node, "depends_on", seq, field_order(Component))
    elif "depends_on" in loc.node:
        del loc.node["depends_on"]


def add_project_item(
    doc: Any,
    project_id: str,
    *,
    parent_id: str | None,
    name: str,
    item_id: str | None = None,
    status: str = "not_started",
    summary: str = "",
    notes: str = "",
    position: int | None = None,
    depends_on: list[str] | None = None,
) -> tuple[str, str]:
    """Add a group (parent_id None) or a component under a group/component.

    The id is `item_id` if given (must be unused), else a slug of the name made unique with
    -2/-3... suffixes. Returns (new id, label) where label is "phase", "topic" or "component".
    """
    if parent_id is not None:
        require_slug(parent_id, "parent_id")
    if not isinstance(name, str) or not name.strip():
        raise EditError("'name' is required and must be a non-empty string", status_code=400)
    if item_id is not None:
        require_slug(item_id, "id")
    status = require_status(status, PHASE_STATUSES)
    if position is not None:
        position = require_position(position)

    if parent_id is None:
        key = "phases" if doc.get("uses_phases", True) is not False else "topics"
        seq = doc.get(key)
        if not isinstance(seq, list):
            seq = CommentedSeq()
            set_key(doc, key, seq, field_order(Project))
        label = "phase" if key == "phases" else "topic"
    else:
        parent = locate_project_item(doc, parent_id)
        if parent is None:
            raise EditError(
                f"Parent item '{parent_id}' not found in project '{project_id}'", status_code=404
            )
        seq = child_list(parent.node, field_order(Phase if parent.is_group else Component))
        label = "component"

    taken = collect_item_ids(doc)
    if item_id is not None:
        if item_id in taken:
            raise EditError(
                f"Id '{item_id}' is already used in project '{project_id}'", status_code=422
            )
        new_id = item_id
    else:
        new_id = unique_id(slug_for_item(name), taken)

    pos = len(seq) if position is None else position
    check_position(pos, len(seq))
    node = CommentedMap()
    node["id"] = new_id
    node["name"] = name
    node["status"] = status
    if summary:
        node["summary"] = yaml_text(summary)
    if notes:
        node["notes"] = yaml_text(notes)
    if depends_on:
        if parent_id is None:
            raise EditError("depends_on can only be set on components, not phases/topics", 400)
        deps = CommentedSeq(_check_dependencies(doc, project_id, new_id, depends_on))
        deps.fa.set_flow_style()
        node["depends_on"] = deps
    seq.insert(pos, node)
    # An unfinished part reopens a done parent; a done part may finish it
    roll_up_project(doc, new_id)
    return new_id, label


# ---------------------------------------------------------------------------
# Suggestions inbox
# ---------------------------------------------------------------------------


def add_suggestion(
    doc: Any, project_id: str, *, name: str, summary: str = "", under: str | None, added: str
) -> str:
    """File a suggestion in the project's inbox; returns its id. `under` must be an existing item."""
    if not isinstance(name, str) or not name.strip():
        raise EditError("'name' is required and must be a non-empty string", status_code=400)
    if under is not None:
        require_project_item(doc, project_id, require_slug(under, "under"))
    seq = doc.get("suggestions")
    if not isinstance(seq, list):
        seq = CommentedSeq()
        set_key(doc, "suggestions", seq, field_order(Project))
    taken = {str(s.get("id")) for s in seq if isinstance(s, dict)}
    new_id = unique_id(slug_for_item(name), taken)
    node = CommentedMap()
    node["id"] = new_id
    node["name"] = name
    if summary:
        node["summary"] = yaml_text(summary)
    if under is not None:
        node["under"] = under
    node["added"] = added
    seq.append(node)
    return new_id


def _locate_suggestion(doc: Any, project_id: str, suggestion_id: str) -> tuple[Any, int]:
    """(suggestions list, index) of a suggestion; EditError 404 when the project has no such suggestion."""
    require_slug(suggestion_id, "suggestion id")
    seq = doc.get("suggestions")
    if isinstance(seq, list):
        for index, node in enumerate(seq):
            if hasattr(node, "get") and node.get("id") == suggestion_id:
                return seq, index
    raise EditError(
        f"Suggestion '{suggestion_id}' not found in project '{project_id}'", status_code=404
    )


def _remove_suggestion(doc: Any, seq: Any, index: int) -> Any:
    """Pop one suggestion; drop the `suggestions` key once the list is empty. Returns the node."""
    node = seq.pop(index)
    if not seq:
        doc.pop("suggestions", None)
    return node


def keep_suggestion(doc: Any, project_id: str, suggestion_id: str) -> tuple[str, str]:
    """Move a suggestion from the inbox into the tree as a not-started item.

    It goes under its `under` item, or becomes a new phase/topic when `under` is unset. The
    suggestion's id is reused when free, else a unique slug of its name. Returns (new id, label).
    If `under` no longer exists the document is left unchanged and EditError 422 is raised.
    """
    seq, index = _locate_suggestion(doc, project_id, suggestion_id)
    sug = seq[index]
    under = sug.get("under")
    if under is not None and locate_project_item(doc, str(under)) is None:
        raise EditError(
            f"Cannot keep suggestion '{suggestion_id}': the item it goes under ('{under}') "
            f"no longer exists in project '{project_id}'; dismiss it or re-file it",
            status_code=422,
        )
    item_id = suggestion_id if suggestion_id not in collect_item_ids(doc) else None
    new_id, label = add_project_item(
        doc,
        project_id,
        parent_id=str(under) if under is not None else None,
        name=str(sug.get("name") or ""),
        item_id=item_id,
        status="not_started",
        summary=str(sug.get("summary") or ""),
    )
    _remove_suggestion(doc, seq, index)
    return new_id, label


# Suggestions nobody kept or dismissed are removed after this many full days
SUGGESTION_DAYS = 2


def suggestion_expired(suggestion: Any, today: datetime.date) -> bool:
    """Whether a suggestion has waited too long. `added` is a day without a time, so the day it was
    added does not count: one from Monday goes on Thursday."""
    try:
        added = datetime.date.fromisoformat(str(suggestion.get("added")))
    except (AttributeError, ValueError):
        return False
    return (today - added).days > SUGGESTION_DAYS


def remove_expired_suggestions(doc: Any, today: datetime.date) -> int:
    """Drop the suggestions that waited too long; returns how many."""
    seq = doc.get("suggestions")
    if not isinstance(seq, list):
        return 0
    old = [i for i, node in enumerate(seq) if suggestion_expired(node, today)]
    for index in reversed(old):
        _remove_suggestion(doc, seq, index)
    return len(old)


def dismiss_suggestion(doc: Any, project_id: str, suggestion_id: str) -> None:
    """Drop a suggestion from the project's inbox without adding it to the tree."""
    seq, index = _locate_suggestion(doc, project_id, suggestion_id)
    _remove_suggestion(doc, seq, index)


# ---------------------------------------------------------------------------
# Learning item mutations
# ---------------------------------------------------------------------------


def require_learning_item(doc: Any, path_id: str, item_id: str) -> Any:
    return require_learning_location(doc, path_id, item_id).node


def require_learning_location(doc: Any, path_id: str, item_id: str) -> Location:
    loc = locate_learning_item(doc, item_id)
    if loc is None:
        raise EditError(f"Item '{item_id}' not found in learning path '{path_id}'", status_code=404)
    return loc


def set_learning_item_status(doc: Any, path_id: str, item_id: str, status: str) -> RollUp:
    """Set a topic's or subtopic's (any depth) status; its ancestors then follow their parts."""
    status = require_status(status, LEARNING_ITEM_STATUSES)
    require_learning_item(doc, path_id, item_id)["status"] = status
    return roll_up_learning(doc, item_id)


def move_learning_item(doc: Any, path_id: str, item_id: str, position: int) -> None:
    """Reorder a topic among the path's topics, or a subtopic (any depth) among its siblings.

    The order of topics is the order they are studied in (the dashboard numbers them).
    """
    position = require_position(position)
    loc = require_learning_location(doc, path_id, item_id)
    check_position(position, len(loc.seq) - 1)
    loc.seq.insert(position, loc.seq.pop(loc.index))


def set_learning_item_fields(doc: Any, path_id: str, item_id: str, fields: dict[str, Any]) -> None:
    """Write text fields (name/summary/notes/description) of a topic or a subtopic at any depth."""
    loc = require_learning_location(doc, path_id, item_id)
    apply_text_fields(loc.node, fields, field_order(Topic if loc.is_group else Subtopic))


def _check_learning_dependencies(
    doc: Any, path_id: str, item_id: str | None, deps: list[str]
) -> list[str]:
    """Dependencies must be other existing subtopics (any depth) of the same path, without repeats."""
    known = {str(s.get("id")) for s in iter_learning_subtopics(doc) if s.get("id") is not None}
    out: list[str] = []
    for dep in deps:
        require_slug(dep, "depends_on id")
        if dep == item_id:
            raise EditError(f"'{item_id}' cannot depend on itself", status_code=400)
        if dep not in known:
            raise EditError(
                f"depends_on '{dep}' is not a subtopic of learning path '{path_id}'",
                status_code=404,
            )
        if dep not in out:
            out.append(dep)
    return out


def set_learning_item_dependencies(doc: Any, path_id: str, item_id: str, deps: list[str]) -> None:
    """Replace a subtopic's depends_on list (an empty list removes it). Topics have none."""
    loc = require_learning_location(doc, path_id, item_id)
    if loc.is_group:
        raise EditError("depends_on can only be set on subtopics, not topics", 400)
    deps = _check_learning_dependencies(doc, path_id, item_id, deps)
    if deps:
        seq = CommentedSeq(deps)
        seq.fa.set_flow_style()
        set_key(loc.node, "depends_on", seq, field_order(Subtopic))
    elif "depends_on" in loc.node:
        del loc.node["depends_on"]


def add_learning_item(
    doc: Any,
    path_id: str,
    *,
    parent_id: str | None,
    name: str,
    item_id: str | None = None,
    status: str = "not_started",
    summary: str = "",
    notes: str = "",
    position: int | None = None,
    depends_on: list[str] | None = None,
) -> tuple[str, str]:
    """Add a topic (parent_id None) or a subtopic under a topic/subtopic at any depth.

    Mirrors add_project_item: the id is `item_id` if given (must be unused), else a unique slug of
    the name. Returns (new id, label) where label is "topic" or "subtopic".
    """
    if parent_id is not None:
        require_slug(parent_id, "parent_id")
    if not isinstance(name, str) or not name.strip():
        raise EditError("'name' is required and must be a non-empty string", status_code=400)
    if item_id is not None:
        require_slug(item_id, "id")
    status = require_status(status, LEARNING_ITEM_STATUSES)
    if position is not None:
        position = require_position(position)
    if depends_on and parent_id is None:
        raise EditError("depends_on can only be set on subtopics, not topics", 400)

    if parent_id is None:
        seq = child_list(doc, field_order(LearningPath), "topics")
        label = "topic"
    else:
        parent = locate_learning_item(doc, parent_id)
        if parent is None:
            raise EditError(
                f"Parent item '{parent_id}' not found in learning path '{path_id}'",
                status_code=404,
            )
        order = field_order(Topic if parent.is_group else Subtopic)
        seq = child_list(parent.node, order, "subtopics")
        label = "subtopic"

    taken = collect_item_ids(doc)
    if item_id is not None:
        if item_id in taken:
            raise EditError(
                f"Id '{item_id}' is already used in learning path '{path_id}'", status_code=422
            )
        new_id = item_id
    else:
        new_id = unique_id(slug_for_item(name), taken)

    pos = len(seq) if position is None else position
    check_position(pos, len(seq))
    node = CommentedMap()
    node["id"] = new_id
    node["name"] = name
    node["status"] = status
    if summary:
        node["summary"] = yaml_text(summary)
    if notes:
        node["notes"] = yaml_text(notes)
    if depends_on:
        deps = CommentedSeq(_check_learning_dependencies(doc, path_id, new_id, depends_on))
        deps.fa.set_flow_style()
        node["depends_on"] = deps
    seq.insert(pos, node)
    # An unfinished part reopens a done parent; a done part may finish it
    roll_up_learning(doc, new_id)
    return new_id, label
