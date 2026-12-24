"""Compact, readable text for the model: the card list, search results, a card, one item.

A "card" is a project or a learning path. Every item line carries its status, name and id, which
is what the write tools need. A card's outline is kept to about MAX_LINES lines: finished parts
and whatever does not fit are counted instead of listed, and one item can be opened by its id.
Input is the agent API's JSON, read defensively so a field the dashboard adds or leaves out does
not break the text.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from workbench.progress import format_progress

DESCRIPTION_LIMIT = 240
SUMMARY_LIMIT = 160
# Replaced notes longer than this are repeated after a save, so nothing in them is lost unseen
OLD_NOTES_LIMIT = 240
MAX_LINES = 90
INDENT = "  "
_PART_KEYS = ("phases", "topics", "subtopics", "components")


def _clip(text: Any, limit: int) -> str:
    one_line = " ".join(str(text or "").split())
    return one_line if len(one_line) <= limit else one_line[: limit - 1].rstrip() + "…"


def _parts(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for key in _PART_KEYS for p in node.get(key) or [] if isinstance(p, dict)]


def _below(node: dict[str, Any]) -> list[dict[str, Any]]:
    """Every item under `node`, at any depth."""
    return [n for part in _parts(node) for n in (part, *_below(part))]


def _finished(node: dict[str, Any]) -> bool:
    """Done, with nothing open left inside it."""
    return all(n.get("status") == "done" for n in (node, *_below(node)))


def _label(node: dict[str, Any]) -> str:
    return f"[{node.get('status', '?')}] {node.get('name', '?')} ({node.get('id', '?')})"


def _count(nodes: list[dict[str, Any]]) -> str:
    done = sum(1 for n in nodes if n.get("status") == "done")
    return f"{len(nodes)} part{'' if len(nodes) == 1 else 's'}, {done} done"


def _day(stamp: Any) -> str:
    return f", last changed {str(stamp)[:10]}" if stamp else ""


# --- the list of cards ---


def format_index(index: dict[str, Any]) -> str:
    lines: list[str] = []
    for title, key in (("Projects", "projects"), ("Learning paths", "learning")):
        lines += (
            ["", f"{title} (id: name [status], last change):"]
            if lines
            else [f"{title} (id: name [status], last change):"]
        )
        for card in index.get(key) or []:
            line = f"- {card.get('id')}: {card.get('name')} [{card.get('status')}]"
            if card.get("updated_at"):
                line += f" {str(card['updated_at'])[:10]}"
            if card.get("parent"):
                line += f" (part of {card['parent']})"
            lines.append(line)
        if not index.get(key):
            lines.append("  (none)")
    if index.get("bin"):
        lines += ["", "Deleted, can be restored:"]
        lines += [
            f"- {b.get('id')}: {b.get('name')} ({b.get('kind')}, {b.get('days_left')} days left)"
            for b in index["bin"]
        ]
    return "\n".join(lines)


# --- search results ---


def _place(item: dict[str, Any]) -> str:
    return " > ".join(str(p) for p in item.get("path") or [])


def format_found(found: dict[str, Any]) -> str:
    matches = found.get("matches") or []
    if not matches:
        return (
            "No item matches. Try other words, or list_projects to see every project and "
            "learning path."
        )
    lines = ["Cards these items are in (pass the version to save_changes):"]
    for card in found.get("cards") or []:
        kind = "learning path" if card.get("kind") == "learning" else "project"
        lines.append(
            f"- {card.get('id')}: {card.get('name')} [{card.get('status')}] {kind}, "
            f"version {card.get('version')}{_day(card.get('updated_at'))}"
        )
    lines += ["", "Best matches:"]
    for item in matches:
        if not item.get("id"):
            lines.append(
                f"- [{item.get('status')}] {item.get('name')}: the card {item.get('card')}"
            )
        else:
            lines.append(f"- {_label(item)} in {item.get('card')}: {_place(item)}")
        if item.get("summary"):
            lines.append(f"{INDENT}summary: {_clip(item['summary'], 500)}")
        if item.get("notes"):
            lines.append(f"{INDENT}notes: {_clip(item['notes'], 1000)}")
    if found.get("linked"):
        lines += ["", "Linked to them:"]
        for item in found["linked"]:
            lines.append(
                f"- {_label(item)} in {item.get('card')}: {_relation(item.get('relation'))} "
                f"{item.get('of')}"
            )
    return "\n".join(lines)


def _relation(relation: Any) -> str:
    """The link as read from the linked item's side ("has part" of a match: it is part of it)."""
    return {
        "has part": "part of",
        "part of": "contains",
        "needs": "needed by",
        "needed by": "needs",
        "supports": "supported by",
        "supported by": "supports",
    }.get(str(relation), str(relation))


# --- one card or one item ---


def _tree(root: dict[str, Any], budget: int, summaries: bool = False) -> list[str]:
    """The items under `root`, open ones first in depth: as many levels as fit in `budget` lines."""
    shown: dict[int, list[dict[str, Any]]] = {}
    queue = deque([root])
    left = budget
    while queue:
        node = queue.popleft()
        parts = _parts(node)
        # The first level is always whole; below it, finished parts are only counted
        listed = parts if node is root else [p for p in parts if not _finished(p)]
        if not listed or (node is not root and len(listed) + 1 > left):
            continue
        shown[id(node)] = listed
        left -= len(listed) + 1
        queue.extend(p for p in listed if not _finished(p))

    lines: list[str] = []

    def write(node: dict[str, Any], depth: int) -> None:
        listed = shown.get(id(node), [])
        for part in listed:
            line = f"{INDENT * depth}- {_label(part)}"
            if summaries and part.get("summary"):
                line += f": {_clip(part['summary'], SUMMARY_LIMIT)}"
            below = _below(part)
            if below and id(part) not in shown:
                line += f" (+{_count(below)}; not listed)"
            lines.append(line)
            write(part, depth + 1)
        hidden = [p for p in _parts(node) if not any(p is q for q in listed)] if listed else []
        if hidden:
            lines.append(f"{INDENT * depth}  (+{len(hidden)} done, not listed)")

    write(root, 0)
    return lines


def _heading(data: dict[str, Any]) -> str:
    card = data.get("card") or {}
    kind = "Learning path" if data.get("kind") == "learning" else "Project"
    return (
        f"{kind}: {card.get('name')} ({card.get('id')}) [{card.get('status')}], "
        f"version {data.get('version')}{_day(data.get('updated_at'))}"
    )


def format_card(data: dict[str, Any]) -> str:
    """A card's outline: its open items, with finished and deeper parts counted."""
    card = data.get("card") or {}
    lines = [_heading(data)]
    if card.get("parent"):
        lines.append(f"Part of: {card['parent']} (under {card.get('under')})")
    description = _clip(card.get("description"), DESCRIPTION_LIMIT)
    if description:
        lines.append(f"Description: {description}")
    if card.get("related_projects"):
        lines.append(f"Related projects: {', '.join(str(r) for r in card['related_projects'])}")
    items = _below(card)
    if items and (progress := format_progress(data.get("progress") or {})):
        lines += ["", *progress]
    lines += ["", f"Items, {_count(items)} (give an item_id to see one in full):"]
    if items:
        lines += _tree(card, MAX_LINES)
    else:
        lines.append("  (none yet: save_changes with no parent_id adds the first one)")
    suggestions = card.get("suggestions") or []
    if suggestions:
        lines += ["", f"Inbox: {len(suggestions)} suggestion(s) for the owner to keep or dismiss:"]
        for sug in suggestions:
            under = f" under {sug['under']}" if sug.get("under") else ""
            lines.append(f"- {sug.get('name')} ({sug.get('id')}){under}")
    return "\n".join(lines)


def format_item(data: dict[str, Any], item_id: str) -> str | None:
    """One item in full, with what is in it and linked to it; None when the card has no such item."""
    card = data.get("card") or {}
    items = _below(card)
    item = next((n for n in items if n.get("id") == item_id), None)
    if item is None:
        return None
    by_id = {n.get("id"): n for n in items}
    holder = next((n for n in items if any(p is item for p in _parts(n))), None)
    lines = [_heading(data), "", _label(item)]
    if holder is not None:
        lines.append(f"part of: {_label(holder)}")
    for key in ("summary", "description", "notes"):
        if item.get(key):
            lines.append(f"{key}: {str(item[key]).strip()}")
    for entry in item.get("items") or []:
        lines.append(f"· {_clip(entry, 300)}")
    needs = [by_id[d] for d in item.get("depends_on") or [] if d in by_id]
    needed_by = [n for n in items if item_id in (n.get("depends_on") or [])]
    for title, nodes in (("needs", needs), ("needed by", needed_by)):
        if nodes:
            lines.append(f"{title}: {'; '.join(_label(n) for n in nodes)}")
    if _parts(item):
        lines += ["", f"Parts, {_count(_below(item))}:", *_tree(item, MAX_LINES, summaries=True)]
    return "\n".join(lines)


# --- after a save ---


def format_saved(card_id: str, result: dict[str, Any]) -> str:
    commit = result.get("commit")
    where = f"commit {str(commit)[:7]}" if commit else "nothing changed, so no commit"
    lines = [f"Saved to {card_id} ({where}). Version is now {result.get('version')}."]
    for change in result.get("applied") or []:
        under = f" under {change['under']}" if change.get("under") else ""
        lines.append(f"- {change.get('name')} ({change.get('id')}): {change.get('did')}{under}")
    for parent in result.get("parents") or []:
        lines.append(f"- {parent.get('id')} followed its parts: {parent.get('status')}")
    for change in result.get("applied") or []:
        old = str(change.get("old_notes") or "")
        if len(old) > OLD_NOTES_LIMIT:
            lines += [
                "",
                f"The notes of {change.get('id')} replaced this text. If part of it is still true "
                f"and missing now, save the notes again with it: {' '.join(old.split())}",
            ]
    if result.get("still_open"):
        lines += [
            "",
            "Open items close to these that were not changed. If this conversation also finished, "
            "started or replaced one of them, save that too:",
        ]
        lines += [f"- {_label(item)}" for item in result["still_open"]]
    return "\n".join(lines)
