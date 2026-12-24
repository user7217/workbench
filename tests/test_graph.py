"""The in-memory graph of projects and learning paths, and searching it."""

from __future__ import annotations

from typing import Any

import pytest

from workbench.changes import changes_between
from workbench.graph import NodeKey, build_graph, looks_like

SNAPSHOT: dict[str, Any] = {
    "projects": [
        {
            "id": "robot-arm",
            "name": "Robot arm",
            "status": "active",
            "phases": [
                {
                    "id": "build",
                    "name": "Build",
                    "status": "in_progress",
                    "components": [
                        {
                            "id": "gripper",
                            "name": "Gripper",
                            "status": "in_progress",
                            "notes": "Slips when wet",
                            "depends_on": ["frame", "gone"],
                            "components": [
                                {"id": "pads", "name": "Rubber pads", "status": "not_started"}
                            ],
                        },
                        {"id": "frame", "name": "Aluminium frame", "status": "done"},
                    ],
                }
            ],
        },
        {
            "id": "arm-sim",
            "name": "Arm simulation",
            "status": "planned",
            "parent": "robot-arm",
            "under": "build",
        },
    ],
    "learning": [
        {
            "id": "statics",
            "name": "Statics",
            "status": "active",
            "related_projects": ["robot-arm", "deleted-project"],
            "topics": [{"id": "gripper", "name": "Gripping forces", "status": "not_started"}],
        }
    ],
}


def _links(key: NodeKey) -> set[tuple[str, str, str]]:
    graph = build_graph(SNAPSHOT)
    return {(relation, n.key.card, n.key.item) for relation, n in graph.neighbours(key)}


def test_links_follow_the_data() -> None:
    assert _links(NodeKey("project", "robot-arm", "gripper")) == {
        ("part of", "robot-arm", "build"),
        ("has part", "robot-arm", "pads"),
        ("needs", "robot-arm", "frame"),  # "gone" does not exist, so it is no link
    }
    assert ("needed by", "robot-arm", "gripper") in _links(NodeKey("project", "robot-arm", "frame"))
    # Between cards: a child project, and a learning path that supports a project
    assert ("part of", "robot-arm", "build") in _links(NodeKey("project", "arm-sim"))
    assert ("supported by", "statics", "") in _links(NodeKey("project", "robot-arm"))
    # The same item id in two cards stays two nodes
    assert _links(NodeKey("learning", "statics", "gripper")) == {("part of", "statics", "")}


def test_find_ranks_by_words_and_adds_linked_items() -> None:
    graph = build_graph(SNAPSHOT)
    matches, linked = graph.find("does it still slip when the gripper is wet?", matches=1)
    assert [n.key.item for n in matches] == ["gripper"]
    assert matches[0].path == ("Robot arm", "Build")
    # Open items first, then the finished one
    assert [(link.node.key.item, link.relation) for link in linked] == [
        ("build", "part of"),
        ("pads", "has part"),
        ("frame", "needs"),
    ]
    only = graph.card_nodes("learning", "statics")
    assert {n.key.card for n in graph.search("gripper gripping", only)} == {"statics"}
    assert graph.find("nothing matches this") == ([], [])
    assert graph.find("the of and") == ([], [])


def test_an_empty_dashboard_has_an_empty_graph() -> None:
    graph = build_graph({"projects": [], "learning": []})
    assert graph.nodes == {} and graph.find("anything") == ([], [])


@pytest.mark.parametrize(
    ("a", "b", "alike"),
    [
        ("Field trial", "Field Trials", True),
        ("Pendulum with revolute joint", "Pendulum with a revolute joint", True),
        ("Joint calibration", "Calibration of the joints", True),
        ("Problem set 3", "Problem set 4", False),
        ("Gripper", "Gripper force sensor", False),
        ("The", "the", True),
        ("Add camera", "Tune controller", False),
    ],
)
def test_looks_like(a: str, b: str, alike: bool) -> None:
    assert looks_like(a, b) is alike
    assert looks_like(b, a) is alike


def test_changes_between_names_what_differs() -> None:
    old = {"phases": [{"id": "a", "name": "A", "status": "not_started", "notes": "x"}]}
    new = {
        "updated": "2026-12-21",
        "phases": [
            {
                "id": "a",
                "name": "A",
                "status": "done",
                "components": [{"id": "b", "name": "B", "status": "parked"}],
            }
        ],
    }
    assert changes_between("project", old, new) == [
        "a: status not_started -> done, notes changed",
        "b is new: B [parked]",
    ]
    assert changes_between("project", new, old)[-1] == "b was removed"
    assert changes_between("project", old, {**old, "updated": "2026-12-22"}) == []
