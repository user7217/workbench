"""Save several changes to one project or learning path in one commit (claude.ai connector).

The caller names the version of the card it read (`card_version`, the git blob id of its YAML
file). A save based on an older version is refused with a list of what changed since, so a chat
cannot record progress against a card it has not looked at, or that has moved on.
"""

from __future__ import annotations

import re
from typing import Any

from workbench import changes as batch
from workbench.edits import require_slug as _require_slug
from workbench.gitops import run_git
from workbench.graph import CardKind
from workbench.server.sync import ServerState
from workbench.server.writes._transaction import (
    WriteError,
    WriteKind,
    _commit_edit,
    _edit_message,
    _entity_rel_path,
    _reject_unknown_keys,
    _require_body,
)
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

VERSION_LENGTH = 10
_VERSION_RE = re.compile(r"^[0-9a-f]{7,40}$")
_MAX_LISTED = 15


def card_version(state: ServerState, ref: str, kind: CardKind, card_id: str) -> str | None:
    """Short id of the card's content at `ref`; it changes exactly when the file does."""
    spec = f"{ref}:{_entity_rel_path(kind, card_id)}"
    proc = run_git(["rev-parse", "--verify", spec], cwd=state.repo_dir, env=state.env, check=False)
    return proc.stdout.strip()[:VERSION_LENGTH] if proc.returncode == 0 else None


def _card_at_version(state: ServerState, version: str, card_id: str) -> dict[str, Any] | None:
    """The card as it was at `version`, or None when that is no version of this card."""
    proc = run_git(["cat-file", "blob", version], cwd=state.repo_dir, env=state.env, check=False)
    if proc.returncode != 0:
        return None
    try:
        plain = to_plain_python(load_yaml_str_roundtrip(proc.stdout))
    except Exception:
        return None
    return plain if isinstance(plain, dict) and plain.get("id") == card_id else None


def _require_current(
    state: ServerState, kind: CardKind, card_id: str, version: str, doc: Any
) -> None:
    """Refuse a save based on another version of the card than `doc`, saying what changed."""
    read = _card_at_version(state, version, card_id)
    if read is None:
        raise WriteError(
            f"'{version}' is not a version of '{card_id}'. Read it first (find_items or show_card) "
            "and use the version printed there.",
            status_code=409,
        )
    changed = batch.changes_between(kind, read, to_plain_python(doc))
    if not changed:
        return
    current = card_version(state, f"origin/{state.branch}", kind, card_id)
    more = len(changed) - _MAX_LISTED
    listed = "; ".join(changed[:_MAX_LISTED]) + (f"; and {more} more" if more > 0 else "")
    raise WriteError(
        f"Nothing was saved: '{card_id}' changed after version {version} was read. Since then: "
        f"{listed}. Check the changes against this, then send them again with version {current}.",
        status_code=409,
    )


def save_changes(
    state: ServerState, card_kind: CardKind, card_id: str, body: object, *, kind: WriteKind = "web"
) -> tuple[dict[str, Any], batch.ApplyResult]:
    """Apply every change in {"version", "changes": [...]} to one card, or none of them.

    Returns (snapshot, what was done). See workbench.changes for the shape of a change.
    """
    _require_slug(card_id, "card id")
    data = _require_body(body)
    _reject_unknown_keys(data, ("version", "changes"))
    version = data.get("version")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise WriteError(
            "'version' is required: the card's version as printed by find_items or show_card", 400
        )
    changes = batch.parse_changes(data.get("changes"))
    result: list[batch.ApplyResult] = []

    def mutate(doc: Any) -> None:
        _require_current(state, card_kind, card_id, version, doc)
        result.append(batch.apply_changes(card_kind, doc, card_id, changes))

    def message() -> str:
        scope = card_id if card_kind == "project" else f"learning/{card_id}"
        item, summary = batch.commit_summary(result[0])
        return _edit_message(summary, f"{scope}/{item}" if item else scope, kind)

    snapshot = _commit_edit(state, card_kind, card_id, mutate, message, allow_text_removal=True)
    return snapshot, result[0]
