"""Settle a clash: two edits of the same thing, made on the dashboard and somewhere else.

The dashboard's version is the one in the data already, so keeping it only takes the clash off the
list. Picking the other one saves it like any other edit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from workbench import edits
from workbench.merge import ENTRY_KEYS, CardKind, place_item, replace_entry
from workbench.models import Component, LearningPath, Phase, Project, Subtopic, Topic
from workbench.server.sync import ServerState
from workbench.server.writes._transaction import (
    WriteError,
    _edit_message,
    _reject_unknown_keys,
    _require_body,
    _run_transaction,
)
from workbench.yamlio import dump_yaml_roundtrip, load_yaml_roundtrip


def settle_clash(state: ServerState, clash_id: str, body: object) -> dict[str, Any]:
    """{"use": "here"} keeps the dashboard's version, {"use": "there"} saves the other one."""
    data = _require_body(body)
    _reject_unknown_keys(data, ("use",))
    use = data.get("use")
    if use not in ("here", "there"):
        raise WriteError('\'use\' must be "here" or "there"', status_code=400)
    clash = next((c for c in state.read_clashes() if c.get("id") == clash_id), None)
    if clash is None:
        raise WriteError("This was already settled", status_code=404)
    if use == "there":
        if clash["kind"] != "value":
            raise WriteError("There is no other version to pick", status_code=400)
        _run_transaction(state, "clash", lambda wt: _use_other(wt, clash))
    state.drop_clash(clash_id)
    return state.get_snapshot_dict()


def _use_other(wt: Path, clash: dict[str, Any]) -> str:
    path, item, field, value = clash["path"], clash["item"], clash["field"], clash["there"]
    target = wt / path
    if not target.is_file():
        raise WriteError("This card is not there any more", status_code=409)
    if field == "file":
        target.write_text(value or "", encoding="utf-8")
        return _edit_message("use the version from GitHub", _scope(path, None))

    doc = load_yaml_roundtrip(target)
    kind: CardKind = "learning" if path.endswith("path.yaml") else "project"
    project = kind == "project"
    node: Any = doc
    model: type = Project if project else LearningPath
    if item is not None:
        locate = edits.locate_project_item if project else edits.locate_learning_item
        spot = locate(doc, item)
        if spot is None:
            raise WriteError(f"'{item}' is not there any more", status_code=409)
        node = spot.node
        if project:
            model = Phase if spot.is_group else Component
        else:
            model = Topic if spot.is_group else Subtopic

    if field == "place":
        place_item(kind, doc, item, value["parent"], value["key"])
    elif field in ENTRY_KEYS and isinstance(value, dict):
        if not replace_entry(node.get(field), field, clash["here"], value):
            raise WriteError("This entry is not there any more", status_code=409)
    else:
        values = {"parent": None, "under": None, **(value or {})} if field == "parent" else None
        for key, new in (values or {field: value}).items():
            if new is None:
                node.pop(key, None)
            else:
                text = edits.yaml_text(new) if isinstance(new, str) else new
                edits.set_key(node, key, text, edits.field_order(model))
    if item is not None and field in ("place", "status"):
        (edits.roll_up_project if project else edits.roll_up_learning)(doc, item)
    dump_yaml_roundtrip(doc, target)
    return _edit_message(f"use {field} from GitHub", _scope(path, item))


def _scope(path: str, item: str | None) -> str | None:
    parts = path.split("/")
    if len(parts) < 3 or parts[0] == "bin":
        return None
    card = parts[1] if parts[0] == "projects" else f"learning/{parts[1]}"
    return f"{card}/{item}" if item else card
