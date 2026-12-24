"""The bin from the dashboard: delete projects and learning paths, restore and purge entries.

Each write runs the shared worktree transaction (`_run_transaction`): the whole folder moves in
one commit with the links to it removed (see workbench.bin), the repo is validated after the
rebase, and the commit is pushed. The claude.ai connector may delete and restore (`delete_card`,
`restore_card`), never purge.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from workbench import bin as wbbin
from workbench.edits import require_slug as _require_slug
from workbench.server.sync import ServerState, expired_bin_entries
from workbench.server.writes._transaction import (
    WriteError,
    _reject_unknown_keys,
    _require_body,
    _run_transaction,
)
from workbench.server.writes.structure import check_name

logger = logging.getLogger(__name__)

WriteResult = tuple[dict[str, Any], dict[str, Any]]


def _require_confirm(body: object, what: str) -> None:
    data = _require_body(body)
    _reject_unknown_keys(data, ("confirm",))
    if data.get("confirm") is not True:
        raise WriteError(f'{what} requires {{"confirm": true}}', status_code=400)


def _require_kind(kind: str) -> wbbin.BinKind:
    if kind not in wbbin.KIND_DIRS:
        raise WriteError(
            f"Unknown bin kind '{kind}' (expected project or learning)", status_code=404
        )
    return kind  # type: ignore[return-value]


def _delete(state: ServerState, kind: wbbin.BinKind, entity_id: str, body: object) -> WriteResult:
    _require_slug(entity_id, "project id" if kind == "project" else "learning path id")
    _require_confirm(body, "Deleting")
    moved: dict[str, Any] = {}

    def edit(wt_dir: Path) -> str:
        result = wbbin.move_to_bin(wt_dir, kind, entity_id, retention_days=state.bin_retention_days)
        moved.update(entry=result.entry, purge_at=result.purge_at, detached=result.detached)
        return wbbin.delete_message(result)

    snapshot = _run_transaction(state, f"delete-{entity_id}", edit)
    return snapshot, moved


def delete_project(state: ServerState, project_id: str, body: object) -> WriteResult:
    """Move a project to the bin (needs confirm: true); children are detached."""
    return _delete(state, "project", project_id, body)


def delete_learning_path(state: ServerState, path_id: str, body: object) -> WriteResult:
    """Move a learning path to the bin (needs confirm: true)."""
    return _delete(state, "learning", path_id, body)


def delete_card(
    state: ServerState, card_kind: wbbin.BinKind, card_id: str, name: str
) -> WriteResult:
    """Move a project or learning path to the bin for the claude.ai connector.

    `name` must be the card's name, so an id that names another card than was meant is refused.
    """
    _require_slug(card_id, "card id")
    moved: dict[str, Any] = {}

    def edit(wt_dir: Path) -> str:
        result = wbbin.move_to_bin(
            wt_dir, card_kind, card_id, retention_days=state.bin_retention_days
        )
        check_name(name, result.name, card_id)
        moved.update(entry=result.entry, purge_at=result.purge_at, detached=result.detached)
        return wbbin.delete_message(result, "web")

    return _run_transaction(state, f"delete-{card_id}", edit), moved


def restore_card(state: ServerState, card_id: str) -> WriteResult:
    """Move the newest bin entry of a project or learning path back, for the claude.ai connector."""
    _require_slug(card_id, "card id")
    restored: dict[str, Any] = {}

    def edit(wt_dir: Path) -> str:
        entry = wbbin.find_entry(wt_dir, card_id)
        result = wbbin.restore_entry(wt_dir, entry.kind, entry.entry)
        restored.update(kind=result.kind, id=result.id)
        return wbbin.restore_message(result, "web")

    return _run_transaction(state, "restore", edit), restored


def restore_bin_entry(state: ServerState, kind: str, entry: str, body: object) -> WriteResult:
    """Move a bin entry back; 404 if there is no such entry, 409 if its id is in use."""
    bin_kind = _require_kind(kind)
    _reject_unknown_keys(_require_body(body), ())
    restored: dict[str, Any] = {}

    def edit(wt_dir: Path) -> str:
        result = wbbin.restore_entry(wt_dir, bin_kind, entry)
        restored.update(kind=result.kind, id=result.id)
        return wbbin.restore_message(result)

    snapshot = _run_transaction(state, "restore", edit)
    return snapshot, restored


def purge_bin_entry(state: ServerState, kind: str, entry: str, body: object) -> WriteResult:
    """Permanently delete one bin entry now (needs confirm: true); 404 if there is none."""
    bin_kind = _require_kind(kind)
    _require_confirm(body, "Purging")

    def edit(wt_dir: Path) -> str:
        return wbbin.purge_one_message(wbbin.purge_entry(wt_dir, bin_kind, entry))

    return _run_transaction(state, "purge", edit), {}


def purge_expired_bin(state: ServerState) -> int:
    """Purge entries past purge_at (run by the background sync loop); returns how many went.

    Does nothing (and touches no git) unless the current snapshot lists an expired entry.
    """
    now = wbbin.utc_now()
    if not expired_bin_entries(state.get_snapshot_dict(), now):
        return 0
    gone: list[wbbin.BinEntry] = []

    def edit(wt_dir: Path) -> str:
        gone.extend(wbbin.purge_expired(wt_dir, now))
        return wbbin.purge_expired_message(len(gone), state.bin_retention_days)

    _run_transaction(state, "purge-expired", edit)
    return len(gone)
