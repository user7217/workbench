"""Combining two edits of one card (workbench.merge): nothing gets lost without a clash."""

from __future__ import annotations

import copy
import random
from typing import Any

import pytest

from workbench import edits
from workbench.merge import merge_card
from workbench.models import LearningPath, Project
from workbench.yamlio import dump_yaml_roundtrip, load_yaml_str_roundtrip, to_plain_python

CARD = """\
schema_version: 1
id: robot
name: Robot
description: A robot
status: active
origin: manual
updated: 2026-10-01
uses_phases: true
repos: []
links: []
phases:
  - id: base
    name: Base
    status: in_progress
    components:
      - id: wheels
        name: Wheels
        status: done
      - id: motor
        name: Motor
        status: not_started
        notes: pick one
        depends_on: [wheels]
  - id: arm
    name: Arm
    status: not_started
    components:
      - id: joint
        name: Joint
        status: not_started
        components:
          - id: bearing
            name: Bearing
            status: not_started
      - id: gripper
        name: Gripper
        status: not_started
suggestions:
  - id: add-lidar
    name: Add lidar
    added: 2026-10-01
"""


class Sides:
    """A card with one copy for each side to edit."""

    def __init__(self, text: str = CARD) -> None:
        self.base = load_yaml_str_roundtrip(text)
        self.here = load_yaml_str_roundtrip(text)
        self.there = load_yaml_str_roundtrip(text)

    def merge(self) -> list[Any]:
        self.clashes = merge_card(
            "project", "projects/robot/project.yaml", self.base, self.here, self.there
        )
        self.card = to_plain_python(load_yaml_str_roundtrip(dump_yaml_roundtrip(self.here)))
        Project.model_validate(self.card)
        return self.clashes

    def item(self, item: str) -> dict[str, Any]:
        found = edits.locate_project_item(self.card, item)
        assert found is not None, f"{item} is gone"
        return found.node

    def ids(self) -> set[str]:
        return edits.collect_item_ids(self.card)


def _node(doc: Any, item: str) -> Any:
    return edits.locate_project_item(doc, item).node


def _delete(doc: Any, item: str) -> None:
    spot = edits.locate_project_item(doc, item)
    del spot.seq[spot.index]


def _add(doc: Any, parent: str, item: str, **fields: Any) -> None:
    seq = edits.child_list(_node(doc, parent), edits.field_order(Project))
    seq.append(load_yaml_str_roundtrip(f"id: {item}\nname: {item}\nstatus: not_started\n"))
    seq[-1].update(fields)


def test_changes_to_different_things_are_all_kept() -> None:
    s = Sides()
    _node(s.here, "motor")["notes"] = "took the big one"
    s.here["description"] = "A small robot"
    _add(s.here, "arm", "camera")
    _node(s.there, "motor")["summary"] = "Drives the wheels"
    _node(s.there, "gripper")["status"] = "in_progress"
    _add(s.there, "arm", "cable")
    s.there["updated"] = "2026-11-02"

    assert s.merge() == []
    assert s.item("motor")["notes"] == "took the big one"
    assert s.item("motor")["summary"] == "Drives the wheels"
    assert s.item("gripper")["status"] == "in_progress"
    assert {"camera", "cable"} <= s.ids()
    assert s.card["description"] == "A small robot"
    assert s.card["updated"] == "2026-11-02"


def test_the_same_field_keeps_the_version_here_and_reports_the_other() -> None:
    s = Sides()
    _node(s.here, "motor")["notes"] = "big"
    _node(s.there, "motor")["notes"] = "small"
    (clash,) = s.merge()
    assert (clash.kind, clash.item, clash.field) == ("value", "motor", "notes")
    assert (clash.here, clash.there) == ("big", "small")
    assert (clash.card_name, clash.item_name) == ("Robot", "Motor")
    assert s.item("motor")["notes"] == "big"


def test_the_same_change_on_both_sides_is_no_clash() -> None:
    s = Sides()
    for doc in (s.here, s.there):
        _node(doc, "motor")["status"] = "done"
        _add(doc, "arm", "camera")
        _delete(doc, "gripper")
    assert s.merge() == []
    assert s.item("motor")["status"] == "done"
    assert "gripper" not in s.ids()


def test_a_cleared_field_stays_cleared() -> None:
    s = Sides()
    del _node(s.there, "motor")["notes"]
    _node(s.here, "motor")["status"] = "in_progress"
    assert s.merge() == []
    assert "notes" not in s.item("motor")


@pytest.mark.parametrize("deleted_here", [True, False])
def test_an_untouched_item_deleted_on_one_side_goes(deleted_here: bool) -> None:
    s = Sides()
    deleting, other = (s.here, s.there) if deleted_here else (s.there, s.here)
    _delete(deleting, "joint")
    _node(other, "gripper")["status"] = "done"
    assert s.merge() == []
    assert {"joint", "bearing"}.isdisjoint(s.ids())
    # The only part left is done, so its parent is too
    assert s.item("arm")["status"] == "done"


@pytest.mark.parametrize("deleted_here", [True, False])
def test_an_item_deleted_on_one_side_and_edited_on_the_other_is_kept(deleted_here: bool) -> None:
    s = Sides()
    deleting, other = (s.here, s.there) if deleted_here else (s.there, s.here)
    _delete(deleting, "arm")
    _node(other, "bearing")["status"] = "done"
    (clash,) = s.merge()
    assert (clash.kind, clash.item) == ("kept", "arm")
    assert {"arm", "joint", "bearing", "gripper"} <= s.ids()
    assert s.item("bearing")["status"] == "done"


@pytest.mark.parametrize("deleted_here", [True, False])
def test_an_item_added_to_a_deleted_one_keeps_both(deleted_here: bool) -> None:
    s = Sides()
    deleting, other = (s.here, s.there) if deleted_here else (s.there, s.here)
    _delete(deleting, "gripper")
    _add(other, "gripper", "finger")
    (clash,) = s.merge()
    assert (clash.kind, clash.item) == ("kept", "gripper")
    assert "finger" in edits.collect_item_ids(s.item("gripper"))


def test_an_item_can_be_moved_there_and_edited_here() -> None:
    s = Sides()
    node = _node(s.there, "gripper")
    _delete(s.there, "gripper")
    edits.child_list(_node(s.there, "base"), edits.field_order(Project)).append(node)
    _node(s.here, "gripper")["notes"] = "soft"
    assert s.merge() == []
    assert "gripper" in edits.collect_item_ids(s.item("base"))
    assert s.item("gripper")["notes"] == "soft"


def test_an_item_moved_to_two_places_stays_where_it_is_here() -> None:
    s = Sides()
    for doc, parent in ((s.here, "base"), (s.there, "joint")):
        node = _node(doc, "gripper")
        _delete(doc, "gripper")
        edits.child_list(_node(doc, parent), edits.field_order(Project)).append(node)
    (clash,) = s.merge()
    assert (clash.item, clash.field) == ("gripper", "place")
    assert clash.there == {"parent": "joint", "key": "components"}
    assert "gripper" in edits.collect_item_ids(s.item("base"))


def test_two_items_moved_into_each_other_make_no_loop() -> None:
    s = Sides()
    for doc, item, parent in ((s.here, "gripper", "joint"), (s.there, "joint", "gripper")):
        node = _node(doc, item)
        _delete(doc, item)
        edits.child_list(_node(doc, parent), edits.field_order(Project)).append(node)
    (clash,) = s.merge()
    assert clash.field == "place"
    assert {"gripper", "joint", "bearing"} <= s.ids()


def test_the_same_new_id_on_both_sides_becomes_one_item() -> None:
    s = Sides()
    _add(s.here, "arm", "camera", notes="wide")
    _add(s.there, "base", "camera", notes="narrow")
    clashes = s.merge()
    assert [(c.item, c.field, c.there) for c in clashes] == [("camera", "notes", "narrow")]


def test_a_new_order_made_there_is_taken_over() -> None:
    s = Sides()
    s.there["phases"].insert(0, s.there["phases"].pop(1))
    _node(s.here, "motor")["notes"] = "x"
    assert s.merge() == []
    assert [p["id"] for p in s.card["phases"]] == ["arm", "base"]


def test_suggestions_are_combined_and_a_dismissed_one_stays_away() -> None:
    s = Sides()
    s.here["suggestions"].clear()
    s.there["suggestions"].append(
        load_yaml_str_roundtrip("id: add-imu\nname: Add IMU\nadded: 2026-10-02\n")
    )
    assert s.merge() == []
    assert [x["id"] for x in s.card["suggestions"]] == ["add-imu"]


def test_an_item_no_longer_needs_what_the_other_side_deleted() -> None:
    s = Sides()
    _delete(s.there, "wheels")
    del _node(s.there, "motor")["depends_on"]
    _node(s.here, "gripper")["depends_on"] = ["wheels", "joint"]
    assert s.merge() == []
    assert s.item("gripper")["depends_on"] == ["joint"]


def test_a_finished_parent_opens_again_for_a_new_part() -> None:
    s = Sides()
    _node(s.here, "motor")["status"] = "done"
    _node(s.here, "base")["status"] = "done"
    _add(s.there, "base", "battery")
    assert s.merge() == []
    assert s.item("base")["status"] == "in_progress"


def test_a_learning_path_is_combined_the_same_way() -> None:
    text = (
        "schema_version: 1\nid: ros\nname: ROS\nstatus: active\nupdated: 2026-10-01\ntopics:\n"
        "  - id: nodes\n    name: Nodes\n    status: not_started\n    subtopics:\n"
        "      - id: pub\n        name: Pub\n        status: not_started\n"
        "      - id: sub\n        name: Sub\n        status: not_started\n"
    )
    base, here, there = (load_yaml_str_roundtrip(text) for _ in range(3))
    here["topics"][0]["subtopics"][0]["status"] = "done"
    there["topics"][0]["subtopics"][1]["status"] = "done"
    assert merge_card("learning", "learning/ros/path.yaml", base, here, there) == []
    LearningPath.model_validate(to_plain_python(here))
    assert here["topics"][0]["status"] == "done"


SHA = "a" * 40


def _with_entries() -> Sides:
    return Sides(
        CARD.replace(
            "repos: []\nlinks: []",
            f"repos:\n  - root_commit: {SHA}\n    name: one\n    github: me/one\n"
            "links:\n  - label: Docs\n    url: https://example.com/a",
        )
    )


def test_different_fields_of_one_entry_are_both_kept() -> None:
    s = _with_entries()
    s.here["repos"][0]["name"] = "uno"
    s.there["repos"][0]["github"] = "me/two"
    assert s.merge() == []
    assert s.card["repos"] == [{"root_commit": SHA, "name": "uno", "github": "me/two"}]


def test_the_same_field_of_one_entry_is_a_clash() -> None:
    s = _with_entries()
    s.here["links"][0]["label"] = "Guide"
    s.there["links"][0]["label"] = "Manual"
    [clash] = s.merge()
    assert (clash.kind, clash.item, clash.field) == ("value", None, "links")
    assert (clash.here["label"], clash.there["label"]) == ("Guide", "Manual")
    assert s.card["links"] == [{"label": "Guide", "url": "https://example.com/a"}]


def test_a_link_renamed_here_and_pointed_elsewhere_there_loses_neither() -> None:
    s = _with_entries()
    s.here["links"][0]["label"] = "Guide"
    s.there["links"][0]["url"] = "https://example.com/b"
    assert s.merge() == []
    assert [(x["label"], x["url"][-1]) for x in s.card["links"]] == [("Guide", "a"), ("Docs", "b")]


def test_two_links_to_one_address_are_two_links() -> None:
    s = _with_entries()
    s.here["links"][0]["label"] = "Guide"
    s.there["links"].append({"label": "Second", "url": "https://example.com/a"})
    assert s.merge() == []
    assert [x["label"] for x in s.card["links"]] == ["Guide", "Second"]


@pytest.mark.parametrize("deleted_here", [True, False])
def test_deleting_one_of_two_links_to_an_address_keeps_an_edit_of_the_other(
    deleted_here: bool,
) -> None:
    s = _with_entries()
    for doc in (s.base, s.here, s.there):
        doc["links"].append({"label": "Second", "url": "https://example.com/a"})
    deleting, editing = (s.here, s.there) if deleted_here else (s.there, s.here)
    del deleting["links"][0]
    editing["links"][1]["label"] = "Edited"
    assert s.merge() == []
    assert [x["label"] for x in s.card["links"]] == ["Edited"]


# -- random edits ---------------------------------------------------------------------------------


def _random_edits(doc: Any, rng: random.Random, side: str) -> None:
    for step in range(rng.randint(1, 5)):
        ids = sorted(edits.collect_item_ids(doc))
        if not ids:
            return
        item = rng.choice(ids)
        spot = edits.locate_project_item(doc, item)
        action = rng.choice(["notes", "status", "summary", "add", "delete", "move", "order"])
        if action in ("notes", "summary"):
            spot.node[action] = f"{side} {step}"
        elif action == "status":
            spot.node["status"] = rng.choice(["done", "in_progress", "not_started", "parked"])
        elif action == "add":
            _add(doc, item, f"new-{rng.randint(0, 3)}-{side if rng.random() < 0.7 else 'x'}-{step}")
            if len(edits.collect_item_ids(doc)) == len(ids):  # the id was taken
                del _node(doc, item)["components"][-1]
        elif action == "delete" or spot.is_group:
            del spot.seq[spot.index]
        elif action == "order":
            spot.seq.insert(0, spot.seq.pop(spot.index))
        else:
            targets = [i for i in ids if i not in edits.subtree_ids(spot.node)]
            if targets:
                node = spot.seq.pop(spot.index)
                parent = _node(doc, rng.choice(targets))
                edits.child_list(parent, edits.field_order(Project)).append(node)
    alive = edits.collect_item_ids(doc)
    for node in edits.iter_component_nodes(doc):
        if "depends_on" in node:
            node["depends_on"] = [d for d in node["depends_on"] if d in alive]


@pytest.mark.parametrize("start", [0, 100, 200, 300])
def test_random_edits_never_lose_anything_silently(start: int) -> None:
    compared = clashed = 0
    for seed in range(start, start + 100):
        rng = random.Random(seed)
        s = Sides()
        _random_edits(s.here, rng, "here")
        _random_edits(s.there, rng, "there")
        plain = {k: to_plain_python(getattr(s, k)) for k in ("base", "here", "there")}
        try:
            Project.model_validate(plain["here"])
            Project.model_validate(plain["there"])
        except ValueError:
            continue  # the random edits themselves were not allowed
        before = copy.deepcopy(plain)
        clashes = s.merge()
        reported = {(c.item, c.field) for c in clashes}
        compared += 1
        clashed += bool(clashes)

        def fields(card: Any, item: str, before: Any = before) -> dict[str, Any] | None:
            spot = edits.locate_project_item(before[card], item)
            return None if spot is None else spot.node

        for item in edits.collect_item_ids(before["here"]) | edits.collect_item_ids(
            before["there"]
        ):
            base, here, there = (fields(c, item) for c in ("base", "here", "there"))
            for mine, other in ((here, there), (there, here)):
                if mine is None:
                    continue
                for field in ("notes", "summary"):
                    value, was = mine.get(field), (base or {}).get(field)
                    if value == was:
                        continue
                    # An edit is in the result, or the owner is told about it
                    kept = s.item(item).get(field) == value
                    assert kept or (item, field) in reported, (seed, item, field, value)
                if base is None:
                    assert item in s.ids(), (seed, item)
                if other is None and base is not None and mine == base:
                    # Deleted there and not touched here: gone, unless it is in something kept
                    assert item not in s.ids() or any(c.kind == "kept" for c in clashes), (
                        seed,
                        item,
                    )
    # The edits have to be real ones for this to mean anything
    assert compared > 60 and clashed > 10, (compared, clashed)
