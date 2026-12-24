"""Status roll-up: a parent's status follows its parts (edits.roll_up_project / roll_up_learning)."""

from __future__ import annotations

from typing import Any

import pytest

from workbench import edits
from workbench.yamlio import load_yaml_str_roundtrip

PROJECT = """schema_version: 1
id: rover
name: Rover
status: active
phases:
  - id: build
    name: Build
    status: in_progress
    components:
      - id: chassis
        name: Chassis
        status: done
      - id: drive
        name: Drive
        status: in_progress
        components:
          - id: motors
            name: Motors
            status: done
          - id: encoders
            name: Encoders
            status: not_started
  - id: test
    name: Test
    status: done
    components:
      - id: bench
        name: Bench test
        status: done
"""

LEARNING = """schema_version: 1
id: dsp
name: DSP
status: active
topics:
  - id: sampling
    name: Sampling
    status: in_progress
    subtopics:
      - id: nyquist
        name: Nyquist
        status: done
      - id: aliasing
        name: Aliasing
        status: not_started
  - id: filters
    name: Filters
    status: not_started
"""


def _doc(text: str) -> Any:
    return load_yaml_str_roundtrip(text)


def _learning_item(doc: Any, item_id: str) -> Any:
    loc = edits.locate_learning_item(doc, item_id)
    assert loc is not None, item_id
    return loc.node


def _status(doc: Any, item_id: str) -> str:
    loc = edits.locate_project_item(doc, item_id)
    assert loc is not None
    return str(loc.node["status"])


def test_last_part_done_finishes_every_ancestor_in_turn() -> None:
    doc = _doc(PROJECT)
    changes = edits.set_project_item_status(doc, "rover", "encoders", "done")
    assert changes == [("drive", "done"), ("build", "done")]
    assert _status(doc, "drive") == "done"
    assert _status(doc, "build") == "done"
    assert edits.describe_roll_up(changes) == "; drive done, build done"


def test_a_part_left_open_keeps_the_parent_as_it_is() -> None:
    doc = _doc(PROJECT)
    assert edits.set_project_item_status(doc, "rover", "encoders", "in_progress") == []
    assert _status(doc, "drive") == "in_progress"
    assert _status(doc, "build") == "in_progress"


def test_reopening_a_part_reopens_done_ancestors() -> None:
    doc = _doc(PROJECT)
    changes = edits.set_project_item_status(doc, "rover", "bench", "not_started")
    assert changes == [("test", "in_progress")]
    assert _status(doc, "test") == "in_progress"


@pytest.mark.parametrize("status", ["parked", "not_started"])
def test_only_done_counts_as_finished(status: str) -> None:
    doc = _doc(PROJECT)
    edits.set_project_item_status(doc, "rover", "encoders", status)
    assert _status(doc, "drive") == "in_progress"


def test_the_changed_item_itself_is_not_overridden() -> None:
    doc = _doc(PROJECT)
    # Set by hand while a part is still open: the parent's own status is the user's choice
    assert edits.set_project_item_status(doc, "rover", "drive", "done") == [("build", "done")]
    assert _status(doc, "drive") == "done"
    assert _status(doc, "encoders") == "not_started"


def test_parents_outside_the_changed_branch_are_left_alone() -> None:
    doc = _doc(PROJECT)
    # 'test' is done with a done part; mark a sibling phase's part and check 'test' is untouched,
    # even after making it inconsistent by hand
    edits.locate_project_item(doc, "test").node["status"] = "parked"
    edits.set_project_item_status(doc, "rover", "encoders", "done")
    assert _status(doc, "test") == "parked"


def test_adding_an_unfinished_part_reopens_a_done_parent() -> None:
    doc = _doc(PROJECT)
    edits.add_project_item(doc, "rover", parent_id="test", name="Field test")
    assert _status(doc, "test") == "in_progress"


def test_adding_a_done_part_can_finish_the_parent() -> None:
    doc = _doc(PROJECT)
    edits.set_project_item_status(doc, "rover", "encoders", "done")
    edits.set_project_item_status(doc, "rover", "drive", "in_progress")  # by hand
    edits.add_project_item(doc, "rover", parent_id="drive", name="Wiring", status="done")
    assert _status(doc, "drive") == "done"


def test_roll_up_from_an_item_that_lost_its_open_part() -> None:
    doc = _doc(PROJECT)
    drive = edits.locate_project_item(doc, "drive").node
    drive["components"].pop(1)  # encoders, the only open part
    assert edits.roll_up_project_from(doc, "drive") == [("drive", "done"), ("build", "done")]
    assert edits.roll_up_project_from(doc, "gone") == []


def test_learning_topic_follows_its_subtopics() -> None:
    doc = _doc(LEARNING)
    assert edits.set_learning_item_status(doc, "dsp", "aliasing", "done") == [("sampling", "done")]
    assert edits.set_learning_item_status(doc, "dsp", "nyquist", "in_progress") == [
        ("sampling", "in_progress")
    ]
    # A topic set directly is left as set
    assert edits.set_learning_item_status(doc, "dsp", "filters", "done") == []


DEEP_LEARNING = """schema_version: 1
id: kin
name: Kinematics
status: active
topics:
  - id: poe
    name: PoE
    status: in_progress
    subtopics:
      - id: space-poe
        name: Space PoE
        status: done
      - id: jacobian
        name: Jacobian
        status: in_progress
        subtopics:
          - id: adjoint
            name: Adjoint
            status: done
          - id: singularities
            name: Singularities
            status: not_started
            subtopics:
              - id: rank-loss
                name: Rank loss
                status: not_started
  - id: ik
    name: IK
    status: not_started
    subtopics:
      - id: newton
        name: Newton
        status: not_started
"""


def test_learning_roll_up_reaches_every_ancestor_at_any_depth() -> None:
    doc = _doc(DEEP_LEARNING)
    assert edits.set_learning_item_status(doc, "kin", "rank-loss", "done") == [
        ("singularities", "done"),
        ("jacobian", "done"),
        ("poe", "done"),
    ]
    assert edits.set_learning_item_status(doc, "kin", "adjoint", "in_progress") == [
        ("jacobian", "in_progress"),
        ("poe", "in_progress"),
    ]
    # An unfinished part added deep down reopens its done parents
    edits.set_learning_item_status(doc, "kin", "adjoint", "done")
    new_id, label = edits.add_learning_item(doc, "kin", parent_id="rank-loss", name="SVD view")
    assert (new_id, label) == ("svd-view", "subtopic")
    statuses = [_learning_item(doc, i)["status"] for i in ("rank-loss", "singularities")]
    statuses += [_learning_item(doc, i)["status"] for i in ("jacobian", "poe")]
    assert statuses == [
        "in_progress",
        "in_progress",
        "in_progress",
        "in_progress",
    ]


def test_learning_items_found_moved_and_edited_at_any_depth() -> None:
    doc = _doc(DEEP_LEARNING)
    assert _learning_item(doc, "rank-loss")["name"] == "Rank loss"
    loc = edits.locate_learning_item(doc, "singularities")
    assert not loc.is_group and loc.owner["id"] == "jacobian"
    assert edits.locate_learning_item(doc, "poe").is_group

    edits.move_learning_item(doc, "kin", "singularities", 0)
    jacobian = _learning_item(doc, "jacobian")
    assert [s["id"] for s in jacobian["subtopics"]] == ["singularities", "adjoint"]
    with pytest.raises(edits.EditError) as exc:
        edits.move_learning_item(doc, "kin", "singularities", 2)  # past the last sibling
    assert exc.value.status_code == 400
    with pytest.raises(edits.EditError) as exc:
        edits.move_learning_item(doc, "kin", "nope", 0)
    assert exc.value.status_code == 404

    edits.set_learning_item_fields(doc, "kin", "rank-loss", {"summary": "When J drops rank"})
    assert _learning_item(doc, "rank-loss")["summary"] == "When J drops rank"


def test_learning_add_ids_positions_and_topics() -> None:
    doc = _doc(DEEP_LEARNING)
    assert edits.add_learning_item(doc, "kin", parent_id=None, name="Dynamics") == (
        "dynamics",
        "topic",
    )
    assert doc["topics"][-1]["id"] == "dynamics"
    # Ids are unique across the whole tree; a name already used gets a suffix
    assert edits.add_learning_item(doc, "kin", parent_id="ik", name="Adjoint")[0] == "adjoint-2"
    edits.add_learning_item(doc, "kin", parent_id="ik", name="First", position=0)
    assert _learning_item(doc, "ik")["subtopics"][0]["id"] == "first"
    for kwargs, code in (
        ({"parent_id": "nope", "name": "X"}, 404),
        ({"parent_id": "ik", "name": "X", "item_id": "newton"}, 422),
        ({"parent_id": "ik", "name": "X", "status": "parked"}, 400),
        ({"parent_id": None, "name": "X", "depends_on": ["newton"]}, 400),
        ({"parent_id": "ik", "name": " "}, 400),
    ):
        with pytest.raises(edits.EditError) as exc:
            edits.add_learning_item(doc, "kin", **kwargs)
        assert exc.value.status_code == code, kwargs


def test_learning_dependencies_are_checked_like_component_ones() -> None:
    doc = _doc(DEEP_LEARNING)
    edits.set_learning_item_dependencies(doc, "kin", "newton", ["rank-loss", "adjoint", "adjoint"])
    assert list(_learning_item(doc, "newton")["depends_on"]) == ["rank-loss", "adjoint"]
    new_id, _ = edits.add_learning_item(
        doc, "kin", parent_id="newton", name="Damped", depends_on=["space-poe"]
    )
    assert list(_learning_item(doc, new_id)["depends_on"]) == ["space-poe"]

    for item, deps, code, text in (
        ("newton", ["nope"], 404, "is not a subtopic"),
        ("newton", ["ik"], 404, "is not a subtopic"),  # topics cannot be depended on
        ("newton", ["newton"], 400, "itself"),
        ("ik", ["newton"], 400, "only be set on subtopics"),
        ("nope", ["newton"], 404, "not found"),
    ):
        with pytest.raises(edits.EditError) as exc:
            edits.set_learning_item_dependencies(doc, "kin", item, deps)
        assert exc.value.status_code == code and text in str(exc.value), (item, deps)

    edits.set_learning_item_dependencies(doc, "kin", "newton", [])
    assert "depends_on" not in _learning_item(doc, "newton")
