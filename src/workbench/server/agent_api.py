"""Restricted agent API for the claude.ai connector, served on the agent socket (agent_socket.py).

The connector may read the dashboard, search it, save changes to the items of a project or
learning path (status, notes, summary, dependencies, new items), file a suggestion, create a
project or learning path, delete one to the bin, delete an item, and restore either. Every write
goes through the dashboard's own write functions (validation, privacy scan, semantic diff, commit
and push) and is committed as `web(<scope>): <summary>`. There is no permanent delete, purge,
rename, move, project/learning-path status or fields, or Today's Work here; any path not listed
below is a 404.

A "card" is a project or a learning path. Responses stay small (no snapshot): writes return
{"ok": true, "commit": <sha or null>, ...}; errors are {"detail": "..."} with the dashboard's
status codes (400/403/404/409/415/422).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request

from workbench.changes import ApplyResult
from workbench.graph import CardKind, Node, NodeKey, WorkGraph, build_graph
from workbench.server.http_checks import (
    read_json_object,
    require_workbench_header,
    require_write_headers,
)
from workbench.server.sync import ServerState
from workbench.server.writes import (
    WriteError,
    add_suggestion,
    card_version,
    create_card,
    delete_card,
    delete_item,
    restore_card,
    restore_item,
    save_changes,
)

PREFIX = "/agent/v1"
# Commit kind of every write made through this API
KIND = "web"

SUGGESTION_KEYS: tuple[str, ...] = ("name", "summary", "under")
SECTIONS: dict[str, CardKind] = {"projects": "project", "learning": "learning"}
MAX_FIND_TEXT = 2000
# Open items named after a save, for the chat to check
MAX_STILL_OPEN = 8


async def _write_body(
    request: Request, allowed: tuple[str, ...], required: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Check write headers and return the JSON body; 400 for keys outside `allowed` or missing ones."""
    require_write_headers(request)
    body = await read_json_object(request)
    unknown = sorted(str(k) for k in body if k not in allowed)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported field(s): {', '.join(unknown)} (allowed: {', '.join(allowed)})",
        )
    missing = [k for k in required if k not in body]
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing field(s): {', '.join(missing)}")
    return body


async def _call_write[T](write_fn: Callable[[], T]) -> T:
    """Run a dashboard write in a thread; WriteError -> HTTP error."""
    try:
        return await asyncio.to_thread(write_fn)
    except WriteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None


def _ok(snapshot: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"ok": True, "commit": snapshot.get("commit"), **extra}


class _Reader:
    """The snapshot, the graph built from it (rebuilt when the data changes) and card versions."""

    def __init__(self, state: ServerState) -> None:
        self._state = state
        self._built: tuple[Any, WorkGraph] | None = None

    def graph(self, snapshot: dict[str, Any]) -> WorkGraph:
        # The project list is a new object after every sync, also when there is no commit yet
        source = snapshot.get("projects")
        if self._built is None or self._built[0] is not source:
            self._built = (source, build_graph(snapshot))
        return self._built[1]

    def card(self, snapshot: dict[str, Any], card_id: str) -> tuple[CardKind, dict[str, Any]]:
        found = [
            (kind, entry)
            for section, kind in SECTIONS.items()
            for entry in snapshot.get(section) or []
            if isinstance(entry, dict) and entry.get("id") == card_id
        ]
        if not found:
            raise HTTPException(status_code=404, detail=f"No project or learning path '{card_id}'")
        if len(found) > 1:
            raise HTTPException(
                status_code=409,
                detail=f"'{card_id}' is both a project and a learning path; the connector cannot "
                "tell them apart",
            )
        return found[0]

    def about(self, snapshot: dict[str, Any], kind: CardKind, card_id: str) -> dict[str, Any]:
        """What a chat needs to know about a card besides its items."""
        section = "projects" if kind == "project" else "learning"
        commit = snapshot.get("commit")
        return {
            "id": card_id,
            "kind": kind,
            "version": card_version(self._state, commit, kind, card_id) if commit else None,
            "updated_at": ((snapshot.get("updated_at") or {}).get(section) or {}).get(card_id),
        }


def _index_entry(raw: dict[str, Any], changed: dict[str, str]) -> dict[str, Any]:
    out = {k: raw.get(k) for k in ("id", "name", "status")}
    if raw.get("parent"):
        out["parent"] = raw["parent"]
    out["updated_at"] = changed.get(str(raw.get("id")))
    return out


def _brief(node: Node) -> dict[str, Any]:
    return {
        "card": node.key.card,
        "id": node.key.item,
        "name": node.name,
        "status": node.status,
        "path": list(node.path),
    }


def _still_open(graph: WorkGraph, kind: CardKind, card_id: str, result: ApplyResult) -> list[Any]:
    """Open items next to, or worded like, what was just saved, which the save did not touch."""
    touched = {a.item_id for a in result.applied}
    nodes = [
        graph.nodes[key]
        for a in result.applied
        if (key := NodeKey(kind, card_id, a.item_id)) in graph.nodes
    ]
    near = [link.node for link in graph.linked(nodes, limit=40)]
    alike = graph.search(
        " ".join(f"{n.name} {n.summary}" for n in nodes), graph.card_nodes(kind, card_id), limit=10
    )
    out: dict[NodeKey, Node] = {}
    for node in [*near, *alike]:
        if node.key.item and node.is_open and node.key.item not in touched:
            out.setdefault(node.key, node)
    return [_brief(n) for n in out.values()][:MAX_STILL_OPEN]


def create_agent_app(state: ServerState) -> FastAPI:
    """The agent API: only the routes below, every one requiring X-Workbench: 1."""
    app = FastAPI(
        title="Workbench agent API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(require_workbench_header)],
    )
    reader = _Reader(state)

    # --- reads ---

    @app.get(f"{PREFIX}/index")
    async def get_index() -> dict[str, Any]:
        snapshot = state.get_snapshot_dict()
        changed = snapshot.get("updated_at") or {}
        out: dict[str, Any] = {
            section: [
                _index_entry(raw, changed.get(section) or {})
                for raw in snapshot.get(section) or []
                if isinstance(raw, dict)
            ]
            for section in SECTIONS
        }
        out["bin"] = [
            {k: entry.get(k) for k in ("kind", "id", "name", "days_left")}
            for entry in snapshot.get("bin") or []
        ]
        return out

    @app.get(f"{PREFIX}/cards/{{card_id}}")
    async def get_card(card_id: str) -> dict[str, Any]:
        snapshot = state.get_snapshot_dict()
        kind, card = reader.card(snapshot, card_id)
        progress = (snapshot.get("progress") or {}).get(card_id) if kind == "project" else None
        return {
            **reader.about(snapshot, kind, card_id),
            "card": card,
            **({"progress": progress} if progress else {}),
        }

    @app.post(f"{PREFIX}/find")
    async def post_find(request: Request) -> dict[str, Any]:
        """Items matching a text, and the ones linked to them; a read, but with a body."""
        body = await _write_body(request, ("text", "card_id"), required=("text",))
        text = body["text"]
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(status_code=400, detail="'text' must be a non-empty string")
        snapshot = state.get_snapshot_dict()
        graph = reader.graph(snapshot)
        within = None
        if body.get("card_id") is not None:
            kind, card = reader.card(snapshot, body["card_id"])
            within = graph.card_nodes(kind, card["id"])
        matches, linked = graph.find(text[:MAX_FIND_TEXT], within)
        cards = dict.fromkeys((n.key.kind, n.key.card) for n in matches)
        return {
            "cards": [
                {
                    **reader.about(snapshot, kind, card_id),
                    "name": graph.nodes[NodeKey(kind, card_id)].name,
                    "status": graph.nodes[NodeKey(kind, card_id)].status,
                }
                for kind, card_id in cards
            ],
            "matches": [{**_brief(n), "summary": n.summary, "notes": n.notes} for n in matches],
            "linked": [
                {
                    **_brief(link.node),
                    "relation": link.relation,
                    "of": link.of.key.item or link.of.key.card,
                }
                for link in linked
            ],
        }

    # --- writes ---

    @app.post(f"{PREFIX}/cards/{{card_id}}/changes")
    async def post_changes(card_id: str, request: Request) -> dict[str, Any]:
        body = await _write_body(request, ("version", "changes"), required=("changes",))
        kind, _ = reader.card(state.get_snapshot_dict(), card_id)
        snapshot, result = await _call_write(
            lambda: save_changes(state, kind, card_id, body, kind=KIND)
        )
        return _ok(
            snapshot,
            version=reader.about(snapshot, kind, card_id)["version"],
            applied=[
                {
                    "id": a.item_id,
                    "name": a.name,
                    "did": a.did,
                    **({"under": a.parent_id} if a.parent_id else {}),
                    **({"old_notes": a.old_notes} if a.old_notes else {}),
                }
                for a in result.applied
            ],
            parents=[{"id": item, "status": status} for item, status in result.rolled_up],
            still_open=_still_open(reader.graph(snapshot), kind, card_id, result),
        )

    @app.post(f"{PREFIX}/projects/{{project_id}}/suggestions")
    async def post_suggestion(project_id: str, request: Request) -> dict[str, Any]:
        body = await _write_body(request, SUGGESTION_KEYS, required=("name",))
        snapshot, suggestion_id = await _call_write(
            lambda: add_suggestion(state, project_id, body, kind=KIND)
        )
        return _ok(snapshot, suggestion_id=suggestion_id)

    @app.post(f"{PREFIX}/cards")
    async def post_card(request: Request) -> dict[str, Any]:
        body = await _write_body(
            request,
            ("kind", "name", "description", "parent", "under", "different_from"),
            required=("kind", "name"),
        )
        snapshot, created = await _call_write(lambda: create_card(state, body, kind=KIND))
        version = reader.about(snapshot, created["kind"], created["id"])["version"]  # type: ignore[arg-type]
        return _ok(snapshot, **created, version=version)

    @app.post(f"{PREFIX}/cards/{{card_id}}/delete")
    async def post_card_delete(card_id: str, request: Request) -> dict[str, Any]:
        body = await _write_body(request, ("name",), required=("name",))
        kind, _ = reader.card(state.get_snapshot_dict(), card_id)
        snapshot, moved = await _call_write(
            lambda: delete_card(state, kind, card_id, str(body["name"]))
        )
        return _ok(snapshot, **moved)

    @app.post(f"{PREFIX}/cards/{{card_id}}/restore")
    async def post_card_restore(card_id: str, request: Request) -> dict[str, Any]:
        await _write_body(request, ())
        snapshot, restored = await _call_write(lambda: restore_card(state, card_id))
        return _ok(snapshot, **restored)

    @app.post(f"{PREFIX}/cards/{{card_id}}/items/{{item_id}}/delete")
    async def post_item_delete(card_id: str, item_id: str, request: Request) -> dict[str, Any]:
        body = await _write_body(request, ("name",), required=("name",))
        kind, _ = reader.card(state.get_snapshot_dict(), card_id)
        snapshot, removed = await _call_write(
            lambda: delete_item(state, kind, card_id, item_id, name=str(body["name"]), kind=KIND)
        )
        return _ok(snapshot, removed=sorted(removed))

    @app.post(f"{PREFIX}/cards/{{card_id}}/items/{{item_id}}/restore")
    async def post_item_restore(card_id: str, item_id: str, request: Request) -> dict[str, Any]:
        await _write_body(request, ())
        kind, _ = reader.card(state.get_snapshot_dict(), card_id)
        snapshot, restored = await _call_write(
            lambda: restore_item(state, kind, card_id, item_id, kind=KIND)
        )
        return _ok(snapshot, restored=sorted(restored))

    return app
