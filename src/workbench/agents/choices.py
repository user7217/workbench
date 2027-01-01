"""What the headless updater asks its agent: pick items from a list, write only the short texts.

The prompt lists every item of the project as one line with its id, and gives the open items and
the best keyword matches in full, so finished work costs little however long the card grows. The
agent answers with ids from that list; one that is not on it is reported by `updater.unknown_ids`
and asked for again. `parse_reply` returns a Plan of the operations `updater.apply_plan` applies.

Ids, not numbers: replaying past messages, the agent found the right item more often by id.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from workbench import edits
from workbench.agents.code_links import NewCommit
from workbench.agents.updater import (
    MAX_OPS,
    MAX_SUGGESTIONS,
    PREVIOUS_REPLY_CHARS,
    REPLY_CHARS,
    USER_CHARS,
    Exchange,
    Plan,
    UpdaterError,
    cut,
)
from workbench.graph import Node, WorkGraph, build_graph
from workbench.privacy import redact_text

# Best keyword matches given in full, finished or not; every open item is given in full as well
MAX_MATCHES = 12

PROMPT_TEMPLATE = """\
You keep a project's card on Workbench (a dashboard of projects) up to date after one message of
a coding session. Reply with ONLY a JSON object, no prose and no code fence:

{{"summary": "<=70 chars: what changed", "changes": [...], "new": [...], "suggest": [...]{commits_key}}}

changes: {{"item": "<item id>", "status": "...", "notes": "..."}}
    give status only if it changed; notes replace the old ones: where it stands, then the next step
new: {{"under": "<item id>", "name": "...", "status": "...", "summary": "...", "notes": "...", "needs": ["<item id>", ...]}}
    under: the item it is part of, 0 for a new top-level area, or the exact name of an earlier
    entry of "new". needs: items that must be finished first; leave it out if there are none
suggest: {{"under": "<item id, or 0>", "name": "...", "summary": "..."}}
    next steps the assistant proposed that the user has not agreed to (at most {max_suggestions})
{commits_help}
Rules:
- Record only what THIS message did or decided, at most {max_ops} changes and new items together.
  Look through the whole list for the item the work belongs to, and leave out items that are only
  related to it. A parent's status follows its parts by itself.
- Finishing a step counts too: work that was tested, committed, merged or released since the
  item's notes were written gets new notes, and done once nothing is left.
- If an item already covers the work, change it. Add a new one only for new work the user asked
  for or agreed to, or a problem actually found, under the deepest item it belongs to. If the
  user's message picks earlier suggestions ("yes, do 1 and 3"), those are agreed.
- status is one of: done (built and working: tests passed or the user saw it work), in_progress
  (partly built), not_started (planned), parked (the user put it on hold).
- notes: one or two sentences. summary: one sentence, what it is and why it is needed.
- Never write secrets, API keys, file paths, emails, IP addresses, pasted logs or error output,
  or personal information.
- If nothing worth recording happened (refactor, formatting, discussion that settled nothing),
  leave every list empty.

Project: {project}
Items (id, [status], name; an indented item is part of the one above it):
{outline}

Likely items in full:
{details}

Already suggested: {suggested}
Item worked on last: {focus}

Repo changes:
{repo_changes}

Previous assistant reply (context only, may be cut):
{previous_reply}

{late}User message:
{user}

Assistant reply:
{reply}
"""

LATE_NOTE = """\
This message is older than the newest updates: recording it failed the first time. The items above
may already be further along. Only record what is still missing, and never move an item back.

"""

COMMITS_HELP = """\
commits: {{"A": "<item id>", ...}}: for each new commit, the item it built (not a top-level one),
    or 0 if none fits
{commits}
"""


@dataclass(frozen=True)
class Choices:
    """The items the agent can pick from, parents before their parts, and the commits to place."""

    project_id: str
    graph: WorkGraph
    items: tuple[Node, ...]
    ids: tuple[str, ...]
    commits: tuple[NewCommit, ...] = ()


def choices_for(doc: Any, project_id: str, commits: tuple[NewCommit, ...] = ()) -> Choices:
    """The choices of a project document given as plain Python data."""
    graph = build_graph({"projects": [doc]})
    items = tuple(n for n in graph.card_nodes("project", project_id) if n.key.item)
    return Choices(project_id, graph, items, tuple(n.key.item for n in items), commits)


def _likely(choices: Choices, text: str, focus_item: str | None) -> list[str]:
    """Ids of the items to give in full: the ones this message may be about."""
    ids = [n.key.item for n in choices.graph.search(text, choices.items, MAX_MATCHES)]
    if focus_item in choices.ids and focus_item not in ids:
        ids = [focus_item, *ids[: MAX_MATCHES - 1]]
    return ids + [n.key.item for n in choices.items if n.is_open and n.key.item not in ids]


def _outline(choices: Choices) -> str:
    return "\n".join(
        # The path starts with the project's own name
        f"{'  ' * (len(node.path) - 1)}{node.key.item} [{node.status}] {node.name}"
        for node in choices.items
    )


def _details(choices: Choices, ids: list[str]) -> str:
    by_id = {node.key.item: node for node in choices.items}
    lines = []
    for item_id in ids:
        node = by_id[item_id]
        lines.append(f"{item_id}: {node.summary or node.name}")
        if node.notes:
            lines.append(f"    notes: {' '.join(node.notes.split())}")
    return "\n".join(lines)


def _letter(index: int) -> str:
    return chr(ord("A") + index)


def build_prompt(
    doc: Any,
    choices: Choices,
    exchange: Exchange,
    repo_changes: str,
    focus: str | None,
    late: bool = False,
) -> str:
    """The updater's prompt for one message; `doc` is the project as plain Python data.

    Private details are taken out of everything that does not come from the card, before it is
    cut, so that no half of a secret is left. `late` is for a message recorded after newer ones.
    """
    user = cut(redact_text(exchange.user), USER_CHARS)
    reply = cut(redact_text(exchange.reply), REPLY_CHARS)
    previous = cut(redact_text(exchange.previous_reply), PREVIOUS_REPLY_CHARS)
    repo_changes = redact_text(repo_changes)
    focus_item = (focus or "").partition("/")[2] or None
    likely = _likely(choices, f"{user} {reply} {repo_changes}", focus_item)
    listed = "\n".join(
        f"    {_letter(i)}: {redact_text(c.subject)}" for i, c in enumerate(choices.commits)
    )
    suggested = [s["name"] for s in doc.get("suggestions") or [] if isinstance(s, dict)]
    description = " ".join(str(doc.get("description") or "").split())
    return PROMPT_TEMPLATE.format(
        max_ops=MAX_OPS,
        max_suggestions=MAX_SUGGESTIONS,
        commits_key=', "commits": {...}' if choices.commits else "",
        commits_help=COMMITS_HELP.format(commits=listed) if choices.commits else "",
        project=f"{doc.get('name')}. {description}".strip(),
        outline=_outline(choices) or "(none yet: add the first ones with under 0)",
        details=_details(choices, likely) or "(none)",
        suggested="; ".join(suggested) or "none",
        focus=focus_item if focus_item in choices.ids else "none",
        repo_changes=repo_changes.strip() or "(none)",
        previous_reply=previous or "(none)",
        late=LATE_NOTE if late else "",
        user=user,
        reply=reply or "(none)",
    )


def build_retry_prompt(prompt: str, unknown: list[str], choices: Choices) -> str:
    """The same prompt again, naming the ids that do not exist and every id that does."""
    return (
        f"{prompt}\n\nYour previous reply was rejected: these ids do not exist: "
        f"{', '.join(unknown)}.\nThe only existing ids are: {', '.join(choices.ids) or '(none yet)'}. "
        "Pick from those, or use 0 for the top level. Reply again with the complete JSON object."
    )


def _dicts(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = data.get(key) or []
    if not isinstance(value, list):
        raise UpdaterError(f"'{key}' must be a list")
    return [v for v in value if isinstance(v, dict)]


def _item_id(value: Any) -> str | None:
    """The picked id, None for 0 (the top level); not checked against the list here.

    The name of an item added earlier in the same reply counts as its id, which is its slug.
    """
    if value in (None, 0, "0", ""):
        return None
    return edits.slug_for_item(value) if isinstance(value, str) else f"#{value}"


def _picked(entry: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: entry[k] for k in keys if entry.get(k) not in (None, "")}


def parse_reply(text: str, choices: Choices) -> Plan:
    """Parse the agent's JSON reply (a code fence or text around the object is tolerated)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise UpdaterError("agent reply has no JSON object")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise UpdaterError(f"agent reply is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise UpdaterError("agent reply is not a JSON object")

    ops: list[dict[str, Any]] = []
    for change in _dicts(data, "changes"):
        fields = _picked(change, ("status", "notes"))
        if fields:  # an item named without anything to change says nothing
            item = _item_id(change.get("item"))
            ops.append({"op": "set", "item": item or "(none)", **fields})
    for new in _dicts(data, "new"):
        needs = new.get("needs")
        deps = [_item_id(n) for n in needs if n] if isinstance(needs, list) else []
        ops.append(
            {
                "op": "add",
                "under": _item_id(new.get("under")),
                **_picked(new, ("name", "status", "summary", "notes")),
                **({"depends_on": deps} if deps else {}),
            }
        )
    suggestions = [
        {
            "under": _item_id(sug.get("under")),
            **_picked(sug, ("name", "summary")),
        }
        for sug in _dicts(data, "suggest")
    ]
    picked = data.get("commits")
    links: dict[str, str] = {}
    if isinstance(picked, dict):
        for i, commit in enumerate(choices.commits):
            item = _item_id(picked.get(_letter(i)))
            if item in choices.ids:
                links[commit.sha] = item
    summary = data.get("summary")
    return Plan(
        summary=" ".join(summary.split())[:100] if isinstance(summary, str) else "",
        ops=ops[:MAX_OPS],
        suggestions=suggestions[:MAX_SUGGESTIONS],
        commits=links,
    )
