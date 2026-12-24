"""Create a project or learning path from the claude.ai connector."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from workbench import bin as wbbin
from workbench.edits import new_card
from workbench.edits import require_slug as _require_slug
from workbench.edits import require_status as _require_status
from workbench.graph import looks_like
from workbench.identity import slugify_name
from workbench.server.sync import ServerState
from workbench.server.writes._transaction import (
    _PROJECT_STATUSES,
    WriteError,
    WriteKind,
    _edit_message,
    _entity_rel_path,
    _reject_unknown_keys,
    _require_body,
    _run_transaction,
    _validate_edited_file,
)
from workbench.server.writes.structure import check_parent_link
from workbench.yamlio import (
    dump_yaml_roundtrip,
    load_yaml_roundtrip,
    parse_iso_date_for_yaml,
)

_KEYS = ("kind", "name", "description", "status", "parent", "under", "different_from")


def _existing_cards(root: Path) -> list[tuple[str, str, str]]:
    """(id, name, what it is) of every project and learning path, the ones in the bin included."""
    out: list[tuple[str, str, str]] = []
    for kind, folder in wbbin.KIND_DIRS.items():
        what = "project" if kind == "project" else "learning path"
        for path in sorted((root / folder).glob(f"*/{wbbin.MAIN_FILES[kind]}")):
            out.append((path.parent.name, str(load_yaml_roundtrip(path).get("name")), what))
    for entry in wbbin.list_entries(root):
        out.append((entry.id, entry.name, "in the bin; restore it instead"))
    return out


def create_card(
    state: ServerState, body: object, *, kind: WriteKind = "web"
) -> tuple[dict[str, Any], dict[str, str]]:
    """Create an empty project or learning path; returns (snapshot, {"id", "kind"}).

    The id comes from the name. Refused when the id is taken, or when the name is nearly that of
    an existing card whose id is not listed in `different_from`.
    """
    data = {k: v for k, v in _require_body(body).items() if v is not None}
    _reject_unknown_keys(data, _KEYS)
    card_kind = data.get("kind")
    if card_kind not in ("project", "learning"):
        raise WriteError("'kind' must be 'project' or 'learning'")
    name, description = data.get("name"), data.get("description", "")
    if not isinstance(name, str) or not name.strip():
        raise WriteError("'name' is required and must be a non-empty string")
    name = " ".join(name.split())
    if not isinstance(description, str):
        raise WriteError("'description' must be a string")
    status = _require_status(data.get("status", "active"), _PROJECT_STATUSES)
    parent, under = data.get("parent"), data.get("under")
    if (parent is None) != (under is None):
        raise WriteError("'parent' and 'under' must be given together")
    if parent is not None:
        if card_kind == "learning":
            raise WriteError("Only a project can sit under another project")
        _require_slug(parent, "parent")
        _require_slug(under, "under")
    different = data.get("different_from", [])
    if not isinstance(different, list):
        raise WriteError("'different_from' must be a list of ids")
    card_id = slugify_name(name)

    def edit(wt_dir: Path) -> str:
        if wbbin.active_kind(wt_dir, card_id) is not None:
            raise WriteError(f"'{card_id}' already exists; update it instead", status_code=409)
        alike = [
            f"'{other}' ({other_id}, {what})"
            for other_id, other, what in _existing_cards(wt_dir)
            if other_id not in different and (other_id == card_id or looks_like(name, other))
        ]
        if alike:
            raise WriteError(
                f"Nothing was created: '{name}' looks like {', '.join(alike)}. Use that one, or, if "
                "it really is something else, list its id in different_from.",
                status_code=409,
            )
        if parent is not None:
            check_parent_link(wt_dir, card_id, parent, under)
        target = wt_dir / _entity_rel_path(card_kind, card_id)
        doc = new_card(
            learning=card_kind == "learning",
            card_id=card_id,
            name=name,
            description=description,
            status=status,
            updated=parse_iso_date_for_yaml(datetime.date.today().isoformat()),
            parent=parent,
            under=under,
        )
        dump_yaml_roundtrip(doc, target)
        _validate_edited_file(card_kind, target, card_id)
        what = "learning path" if card_kind == "learning" else "project"
        where = f" under {parent}/{under}" if parent else ""
        scope = card_id if card_kind == "project" else f"learning/{card_id}"
        return _edit_message(f"new {what} {name}{where}", scope, kind)

    snapshot = _run_transaction(state, f"new-{card_id}", edit)
    return snapshot, {"id": card_id, "kind": card_kind}
