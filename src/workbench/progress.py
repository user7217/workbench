"""The build so far of a project: what is done, being worked on, blocked, ready and new.

Everything comes from the project's own data and the history of workbench-data, so there is no AI
in it and nothing to keep up to date: the server works it out on every sync, and the web UI, the
connector and `workbench summary` show the same result.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from workbench import commitmsg
from workbench.gitops import run_git
from workbench.graph import NodeKey, WorkGraph, build_graph

MAX_LISTED = 5
MAX_RECENT = 5
STATUSES = ("done", "in_progress", "not_started", "parked")
# Commits that change what a project says about the work; the rest is housekeeping
_CONTENT_KINDS = frozenset({"create", "update", "review", "edit", "web"})

# Summaries the commands write themselves, e.g. "status done, notes" or "add component radio-link"
_STATUS_CHANGE = re.compile(r"^status ([a-z_]+)\b")
_ADDED = re.compile(r"^(?:add|suggest)\b.*?([a-z0-9-]+)(?: under .*)?$")
_ONLY_FIELDS = re.compile(r"^(?:clear )?[a-z_]+(?:, (?:clear )?[a-z_]+)*$")

# {project id: [(when, commit message), ...]}, newest first
History = dict[str, list[tuple[str, commitmsg.ParsedMessage]]]


def read_history(repo: Path, env: dict[str, str] | None = None) -> History:
    """The commits of each project that changed its content, from the checked-out branch."""
    log = run_git(["log", "--format=%cI %s", "HEAD"], cwd=repo, env=env, check=False)
    out: History = {}
    for line in log.stdout.splitlines() if log.returncode == 0 else []:
        when, _, subject = line.partition(" ")
        message = commitmsg.parse_message(subject)
        if message is None or message.scope is None or message.kind not in _CONTENT_KINDS:
            continue
        project = message.scope.split("/")[0]
        if project != "learning":
            out.setdefault(project, []).append((when, message))
    return out


def _describe(message: commitmsg.ParsedMessage, names: dict[str, str]) -> str | None:
    """A commit as a line for the owner; None when it only says which text field was edited."""
    text = message.summary
    if added := _ADDED.match(text):
        # An item that is gone by now is not news
        name = names.get(added.group(1))
        return f"Added {name}" if name and text.startswith("add") else None
    item = (message.scope or "").partition("/")[2]
    if status := _STATUS_CHANGE.match(text):
        label = status.group(1).replace("_", " ")
        return f"{names[item]}: {label}" if item in names else None
    return None if _ONLY_FIELDS.match(text) else text


def _recent(
    history: list[tuple[str, commitmsg.ParsedMessage]], names: dict[str, str]
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for when, message in history:
        text = _describe(message, names)
        if text and all(text != entry["text"] for entry in out):
            out.append({"at": when, "text": text})
        if len(out) == MAX_RECENT:
            break
    return out


def _brief(graph: WorkGraph, key: NodeKey) -> dict[str, str]:
    node = graph.nodes[key]
    return {"id": key.item, "name": node.name, "status": node.status}


def build_progress(project: dict[str, Any], history: History) -> dict[str, Any]:
    """The summary of one project (plain data); lists hold at most MAX_LISTED items.

    Counts are of the smallest items, the ones without parts: a parent only follows its parts.
    """
    project_id = str(project.get("id"))
    graph = build_graph({"projects": [project]})
    items = [n for n in graph.card_nodes("project", project_id) if n.key.item]
    leaves = []
    working: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    ready: list[dict[str, Any]] = []
    for node in items:
        links = graph.neighbours(node.key)
        waits_for = [
            _brief(graph, other.key)
            for relation, other in links
            if relation == "needs" and other.is_open
        ]
        is_leaf = not any(relation == "has part" for relation, _ in links)
        if is_leaf:
            leaves.append(node)
        if node.status in ("done", "parked"):
            continue
        if waits_for:
            blocked.append({**_brief(graph, node.key), "waits_for": waits_for})
        elif is_leaf:
            (working if node.status == "in_progress" else ready).append(_brief(graph, node.key))
    names = {n.key.item: n.name for n in items}
    return {
        "counts": {s: sum(1 for n in leaves if n.status == s) for s in STATUSES},
        "total": len(leaves),
        "working_on": working[:MAX_LISTED],
        "blocked": blocked[:MAX_LISTED],
        "ready": ready[:MAX_LISTED],
        "recent": _recent(history.get(project_id, []), names),
    }


def format_progress(progress: dict[str, Any]) -> list[str]:
    """The summary as text lines, for the terminal and for chats."""
    counts = progress.get("counts") or {}
    total = progress.get("total") or 0
    lines = []
    if total:
        parts = [f"{counts.get('done', 0)} of {total} done"]
        for status in STATUSES[1:]:
            if counts.get(status):
                parts.append(f"{counts[status]} {status.replace('_', ' ')}")
        lines.append(f"Build so far: {', '.join(parts)}")
    for title, key in (("Working on", "working_on"), ("Ready to start", "ready")):
        if progress.get(key):
            lines.append(f"{title}:")
            lines += [f"- {i.get('name')} ({i.get('id')})" for i in progress[key]]
    if progress.get("blocked"):
        lines.append("Blocked:")
        for item in progress["blocked"]:
            needs = ", ".join(str(n.get("name")) for n in item.get("waits_for") or [])
            lines.append(f"- {item.get('name')} ({item.get('id')}) waits for {needs}")
    if progress.get("recent"):
        lines.append("Recent changes:")
        lines += [f"- {str(r.get('at'))[:10]} {r.get('text')}" for r in progress["recent"]]
    return lines
