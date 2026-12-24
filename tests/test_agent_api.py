"""Tests for the restricted agent API (claude.ai connector) and its Unix socket server."""

from __future__ import annotations

import datetime
import json
import os
import socket
import stat
import tempfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from test_server import (
    NESTED_PROJECT_YAML,
    WRITE_HEADERS,
    _find_component_in,
    _remote_head,
    _remote_yaml,
)

from workbench.demo import init_demo_environment
from workbench.gitops import (
    commit_all,
    create_worktree,
    push_head_to_branch,
    remove_worktree,
    run_git,
)
from workbench.server.agent_api import create_agent_app
from workbench.server.agent_socket import (
    AgentSocketSettings,
    agent_socket_settings_from_env,
    bind_agent_socket,
)
from workbench.server.app import create_app
from workbench.server.sync import ServerState

ROVER = "projects/demo-nested-rover/project.yaml"
DSP = "learning/demo-signal-processing/path.yaml"
C = "/agent/v1/cards"
P = f"{C}/demo-nested-rover"
L = f"{C}/demo-signal-processing"
RK = f"{C}/demo-robotics-kinematics"
RK_FILE = "learning/demo-robotics-kinematics/path.yaml"
SUGGEST = "/agent/v1/projects/demo-nested-rover/suggestions"
READ = {"X-Workbench": "1"}


def _seed_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ServerState, Path]:
    """Demo environment plus the nested rover project on the remote; returns (state, laptop data)."""
    info = init_demo_environment(tmp_path / "demo_agent")
    laptop_data = Path(info["laptop_data_dir"])
    monkeypatch.setenv("HOME", str(Path(info["laptop_home"])))

    wt = tmp_path / "wt_seed_nested"
    create_worktree(laptop_data, wt, ref="origin/main")
    proj_dir = wt / "projects" / "demo-nested-rover"
    proj_dir.mkdir(parents=True)
    (proj_dir / "project.yaml").write_text(NESTED_PROJECT_YAML, encoding="utf-8")
    commit_all(wt, "Add nested rover project")
    assert push_head_to_branch(wt, branch="main")
    remove_worktree(laptop_data, wt)

    state = ServerState(
        remote_url=str(Path(info["remote_bare"])),
        state_dir=tmp_path / "server_state_agent",
        branch="main",
    )
    return state, laptop_data


@pytest.fixture
def agent_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An agent API client on a synced ServerState (no socket), plus the laptop data clone."""
    state, laptop_data = _seed_state(tmp_path, monkeypatch)
    assert state.sync_once() is True
    yield TestClient(create_agent_app(state)), laptop_data


def _post(client: TestClient, url: str, body: object, headers: dict | None = WRITE_HEADERS):
    return client.post(url, headers=headers, json=body)


def _assert_ok(resp: httpx.Response, laptop_data: Path, subject: str | None = None) -> dict:
    """200 with a small body whose commit is the remote head; checks the commit subject if given."""
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert "snapshot" not in body
    head_subject, sha = _remote_head(laptop_data)
    assert body["commit"] == sha
    if subject is not None:
        assert head_subject == subject
    return body


def _version(client: TestClient, card: str) -> str:
    return client.get(card, headers=READ).json()["version"]


def _save(client: TestClient, card: str, *changes: dict, version: str | None = None):
    body = {"version": version or _version(client, card), "changes": list(changes)}
    return _post(client, f"{card}/changes", body)


def _ids(nodes: list[dict], key: str = "components") -> list[str]:
    return [i for n in nodes for i in (n["id"], *_ids(n.get(key) or [], key))]


def test_index_and_card_reads(agent_env) -> None:
    client, _ = agent_env

    index = client.get("/agent/v1/index", headers=READ)
    assert index.status_code == 200, index.text
    data = index.json()
    assert set(data) == {"projects", "learning", "bin"}
    rover = next(p for p in data["projects"] if p["id"] == "demo-nested-rover")
    assert rover.pop("updated_at")
    assert rover == {"id": "demo-nested-rover", "name": "Nested Rover", "status": "active"}
    # Archived projects are listed too, with their status
    old_game = next(p for p in data["projects"] if p["id"] == "demo-old-game")
    assert old_game["status"] == "archived"

    project = client.get(P, headers=READ).json()
    assert (project["id"], project["kind"]) == ("demo-nested-rover", "project")
    assert project["version"] and project["updated_at"]
    assert project["card"]["phases"][0]["id"] == "build"
    learning = client.get(L, headers=READ).json()
    assert learning["kind"] == "learning"
    assert learning["card"]["topics"][0]["id"] == "sampling"

    assert client.get(f"{C}/nope", headers=READ).status_code == 404
    # The X-Workbench header is required on reads too
    assert client.get("/agent/v1/index").status_code == 403
    assert client.get(P).status_code == 403


def test_find_returns_matches_with_what_they_are_linked_to(agent_env) -> None:
    client, _ = agent_env

    found = _post(client, "/agent/v1/find", {"text": "the local EKF converged"}).json()
    assert found["matches"][0]["id"] == "ekf-local"
    assert found["matches"][0]["path"] == ["Nested Rover", "Build", "Navigation", "EKF"]
    rover = next(c for c in found["cards"] if c["id"] == "demo-nested-rover")
    assert rover["version"] == _version(client, P)
    # Field Trials shares no word with the text: it comes in because it needs the EKF
    everything = found["matches"] + found["linked"]
    assert "field-trials" in {i["id"] for i in everything}

    # Limited to one card; a card's own version changes only with that card
    found = _post(
        client, "/agent/v1/find", {"text": "sampling", "card_id": "demo-signal-processing"}
    ).json()
    assert {m["card"] for m in found["matches"]} == {"demo-signal-processing"}

    assert _post(client, "/agent/v1/find", {"text": "zzqx"}).json()["matches"] == []
    assert _post(client, "/agent/v1/find", {"text": " "}).status_code == 400
    assert _post(client, "/agent/v1/find", {}).status_code == 400
    assert _post(client, "/agent/v1/find", {"text": "x", "card_id": "nope"}).status_code == 404


def test_find_sees_a_save_at_once(agent_env) -> None:
    client, laptop_data = agent_env
    text = {"text": "lidar calibration"}
    assert "lidar" not in str(_post(client, "/agent/v1/find", text).json()["matches"])
    _assert_ok(_save(client, P, {"name": "Lidar calibration", "parent_id": "build"}), laptop_data)
    assert _post(client, "/agent/v1/find", text).json()["matches"][0]["id"] == "lidar-calibration"


def test_changes_are_saved_together_in_one_commit(agent_env) -> None:
    client, laptop_data = agent_env
    commits = lambda: _count_commits(laptop_data)  # noqa: E731
    before = commits()

    body = _assert_ok(
        _save(
            client,
            P,
            {"item_id": "ekf-local", "status": "done", "notes": "Converges in the field."},
            {"item_id": "navigation", "summary": "Localization stack"},
            {"name": "Wheel odometry", "parent_id": "navigation", "new_id": "odom"},
            {
                "name": "Slip detection",
                "parent_id": "odom",
                "status": "in_progress",
                "depends_on": ["ekf-local", "encoder-driver"],
            },
            # Named by the change before it: dependencies are set once every item exists
            {"name": "Encoder driver", "parent_id": "odom"},
        ),
        laptop_data,
        "web(demo-nested-rover): add odom, slip-detection, encoder-driver; "
        "status done, notes: ekf-local; summary: navigation; ekf done",
    )
    assert commits() == before + 1
    assert [a["id"] for a in body["applied"]] == [
        "ekf-local",
        "navigation",
        "odom",
        "slip-detection",
        "encoder-driver",
    ]
    assert body["parents"] == [{"id": "ekf", "status": "done"}]
    assert body["version"] == _version(client, P)
    # Field Trials needed the item that is now done, so the chat is asked about it
    assert "field-trials" in {i["id"] for i in body["still_open"]}
    assert not {"ekf-local", "odom"} & {i["id"] for i in body["still_open"]}

    nav = _remote_yaml(laptop_data, ROVER)["phases"][0]["components"][0]
    assert nav["summary"] == "Localization stack"
    odom = _find_component_in([nav], "odom")
    assert _ids([odom]) == ["odom", "slip-detection", "encoder-driver"]
    assert odom["components"][0]["depends_on"] == ["ekf-local", "encoder-driver"]


def _count_commits(laptop_data: Path) -> int:
    _remote_head(laptop_data)  # fetches
    log = run_git(["rev-list", "--count", "origin/main"], cwd=laptop_data)
    return int(log.stdout)


def test_single_changes_keep_their_plain_commit_subjects(agent_env) -> None:
    client, laptop_data = agent_env
    _assert_ok(
        _save(client, P, {"item_id": "ekf-local", "status": "done"}),
        laptop_data,
        "web(demo-nested-rover/ekf-local): status done; ekf done, navigation done, build done",
    )
    _assert_ok(
        _save(client, P, {"name": "Deployment"}),
        laptop_data,
        "web(demo-nested-rover): add phase deployment",
    )
    _assert_ok(
        _save(client, RK, {"name": "Rank loss", "parent_id": "singularities"}),
        laptop_data,
        "web(learning/demo-robotics-kinematics/singularities): add subtopic rank-loss",
    )
    _assert_ok(
        _save(client, RK, {"item_id": "rank-loss", "status": "done", "notes": "SVD view helps"}),
        laptop_data,
        "web(learning/demo-robotics-kinematics/rank-loss): status done, notes; singularities done",
    )

    # A suggestion in the project's inbox
    body = _assert_ok(
        _post(client, SUGGEST, {"name": "Try a UKF", "summary": "Compare", "under": "ekf"}),
        laptop_data,
        "web(demo-nested-rover): suggest try-a-ukf",
    )
    assert _remote_yaml(laptop_data, ROVER)["suggestions"] == [
        {
            "id": body["suggestion_id"],
            "name": "Try a UKF",
            "summary": "Compare",
            "under": "ekf",
            "added": datetime.date.today().isoformat(),
        }
    ]


def test_a_save_needs_the_current_version(agent_env) -> None:
    """A chat cannot save to a card it has not read, or that has changed since it read it."""
    client, laptop_data = agent_env
    read = _version(client, P)
    done = {"item_id": "ekf-local", "status": "done"}
    _, head = _remote_head(laptop_data)

    assert _post(client, f"{P}/changes", {"changes": [done]}).status_code == 400
    for not_read in ("abcdef1234", _version(client, L)):
        resp = _save(client, P, done, version=not_read)
        assert resp.status_code == 409 and "Read it first" in resp.json()["detail"]
    assert _remote_head(laptop_data)[1] == head

    _assert_ok(
        _save(client, P, {"item_id": "ekf", "notes": "New filter"}, {"name": "Docking"}),
        laptop_data,
    )
    _, head = _remote_head(laptop_data)
    resp = _save(client, P, done, version=read)
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    current = _version(client, P)
    assert "ekf: notes changed" in detail and "docking is new: Docking" in detail
    assert f"with version {current}" in detail
    assert _remote_head(laptop_data)[1] == head
    _assert_ok(_save(client, P, done, version=current), laptop_data)

    # A change to another card does not get in the way
    read = _version(client, P)
    _assert_ok(_save(client, L, {"item_id": "aliasing", "status": "done"}), laptop_data)
    assert _version(client, P) == read


def test_a_save_sees_moves_and_changes_to_the_card_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not only the items' own fields: also where they are, and the card's name, status and so on."""
    state, laptop_data = _seed_state(tmp_path, monkeypatch)
    state.sync_once()
    client = TestClient(create_agent_app(state))
    dashboard = TestClient(create_app(state=state, enable_background_loop=False))
    api = "/api/projects/demo-nested-rover"

    def refused(url: str, body: dict, expected: str) -> None:
        read = _version(client, P)
        resp = _post(dashboard, f"{api}{url}", body)
        assert resp.status_code == 200, resp.text
        head = _remote_head(laptop_data)[1]
        resp = _save(client, P, {"item_id": "ekf", "notes": "From the chat"}, version=read)
        assert resp.status_code == 409, f"{url} went unnoticed"
        assert expected in resp.json()["detail"]
        assert _remote_head(laptop_data)[1] == head

    refused(
        "/items/ekf/move",
        {"parent_id": "testing", "position": 0},
        "ekf moved: navigation -> testing",
    )
    refused("/items/ekf/move", {"parent_id": "testing", "position": 1}, "order in testing changed")
    refused("/items/testing/move", {"parent_id": None, "position": 0}, "order in top level changed")
    refused("/fields", {"description": "A rover"}, "the project itself: description changed")
    refused("/status", {"status": "paused"}, "the project itself: status active -> paused")

    # An idea filed in the inbox changes nothing the save is about
    read = _version(client, P)
    _assert_ok(_post(client, SUGGEST, {"name": "Try a UKF"}), laptop_data)
    _assert_ok(_save(client, P, {"item_id": "ekf", "notes": "Fine"}, version=read), laptop_data)


def test_new_items_that_look_like_existing_ones_are_refused(agent_env) -> None:
    client, laptop_data = agent_env
    _, head = _remote_head(laptop_data)
    again = {"name": "Field trial", "parent_id": "build"}
    resp = _save(client, P, {"item_id": "ekf", "status": "done"}, again)
    assert resp.status_code == 409
    assert "'Field trial' looks like 'Field Trials' (field-trials)" in resp.json()["detail"]
    assert _remote_head(laptop_data)[1] == head  # the good change was not saved either

    _assert_ok(_save(client, P, {**again, "different_from": ["field-trials"]}), laptop_data)

    # Learning paths reuse names under different topics; only the same topic counts there
    _assert_ok(_save(client, RK, {"name": "Exercises", "parent_id": "singularities"}), laptop_data)
    _assert_ok(_save(client, RK, {"name": "Exercises", "parent_id": "body-jacobian"}), laptop_data)
    resp = _save(client, RK, {"name": "Exercises", "parent_id": "body-jacobian"})
    assert resp.status_code == 409


def test_replaced_notes_are_returned(agent_env) -> None:
    client, laptop_data = agent_env
    _assert_ok(_save(client, P, {"item_id": "ekf", "notes": "Old state"}), laptop_data)
    body = _assert_ok(_save(client, P, {"item_id": "ekf", "notes": "New state"}), laptop_data)
    assert body["applied"][0]["old_notes"] == "Old state"


def test_items_are_deleted_and_restored_in_place(agent_env) -> None:
    client, laptop_data = agent_env
    original = _remote_yaml(laptop_data, ROVER)
    _, head = _remote_head(laptop_data)

    url = f"{P}/items/navigation"
    # Field Trials needs an item inside it
    resp = _post(client, f"{url}/delete", {"name": "Navigation"})
    assert resp.status_code == 422 and "field-trials -> ekf-local" in resp.json()["detail"]
    wrong = _post(client, f"{P}/items/testing/delete", {"name": "Build"})
    assert wrong.status_code == 409 and "is named 'Testing'" in wrong.json()["detail"]
    assert _post(client, f"{P}/items/testing/delete", {}).status_code == 400
    assert _post(client, f"{P}/items/nope/delete", {"name": "x"}).status_code == 404
    assert _post(client, f"{P}/items/ekf/restore", {}).status_code == 409  # not deleted
    assert _post(client, f"{P}/items/never-there/restore", {}).status_code == 404
    assert _remote_head(laptop_data)[1] == head

    body = _assert_ok(
        _post(client, f"{P}/items/testing/delete", {"name": "testing"}),
        laptop_data,
        "web(demo-nested-rover/testing): delete (and 1 nested item(s))",
    )
    assert body["removed"] == ["field-trials", "testing"]
    # An item inside a deleted one comes back with it, not alone
    resp = _post(client, f"{P}/items/field-trials/restore", {})
    assert resp.status_code == 409 and "'testing', is deleted too" in resp.json()["detail"]

    _assert_ok(_post(client, f"{url}/delete", {"name": "Navigation"}), laptop_data)
    _assert_ok(
        _post(client, f"{url}/restore", {}),
        laptop_data,
        "web(demo-nested-rover/navigation): restore (and 2 nested item(s))",
    )
    _assert_ok(_post(client, f"{P}/items/testing/restore", {}), laptop_data)
    restored = _remote_yaml(laptop_data, ROVER)
    assert restored["phases"] == original["phases"]


def test_an_item_deleted_many_commits_ago_is_restored(agent_env) -> None:
    client, laptop_data = agent_env
    original = _remote_yaml(laptop_data, ROVER)
    _assert_ok(_post(client, f"{P}/items/testing/delete", {"name": "Testing"}), laptop_data)
    for n in range(8):
        _assert_ok(_save(client, P, {"item_id": "ekf", "notes": f"Note {n}"}), laptop_data)
    _assert_ok(_post(client, f"{P}/items/testing/restore", {}), laptop_data)
    assert _remote_yaml(laptop_data, ROVER)["phases"][1] == original["phases"][1]


def test_a_restored_item_drops_needs_that_are_gone(agent_env) -> None:
    client, laptop_data = agent_env
    delete = lambda item, name: _post(client, f"{P}/items/{item}/delete", {"name": name})  # noqa: E731
    _assert_ok(delete("field-trials", "Field Trials"), laptop_data)
    _assert_ok(delete("ekf-local", "Local EKF"), laptop_data)
    _assert_ok(_post(client, f"{P}/items/field-trials/restore", {}), laptop_data)
    testing = _remote_yaml(laptop_data, ROVER)["phases"][1]
    assert testing["components"][0]["id"] == "field-trials"
    assert "depends_on" not in testing["components"][0]


def test_learning_items_are_deleted_and_restored(agent_env) -> None:
    client, laptop_data = agent_env
    original = _remote_yaml(laptop_data, RK_FILE)["topics"]
    item = f"{RK}/items/singularities"
    _assert_ok(
        _post(client, f"{item}/delete", {"name": _name(original, "singularities")}), laptop_data
    )
    assert "singularities" not in _ids(_remote_yaml(laptop_data, RK_FILE)["topics"], "subtopics")
    _assert_ok(_post(client, f"{item}/restore", {}), laptop_data)
    assert _remote_yaml(laptop_data, RK_FILE)["topics"] == original


def _name(nodes: list[dict], item_id: str) -> str:
    stack = list(nodes)
    while stack:
        node = stack.pop()
        if node["id"] == item_id:
            return node["name"]
        stack += node.get("subtopics") or []
    raise AssertionError(item_id)


def test_cards_are_created_deleted_and_restored(agent_env) -> None:
    client, laptop_data = agent_env
    body = _assert_ok(
        _post(client, C, {"kind": "learning", "name": "Tyre Models", "description": "Pacejka"}),
        laptop_data,
        "web(learning/tyre-models): new learning path Tyre Models",
    )
    assert (body["id"], body["kind"]) == ("tyre-models", "learning")
    # The version it returns is good for the first save
    _assert_ok(
        _save(client, f"{C}/tyre-models", {"name": "Slip ratio"}, version=body["version"]),
        laptop_data,
    )
    _assert_ok(
        _post(
            client,
            C,
            {
                "kind": "project",
                "name": "Rover battery pack",
                "parent": "demo-nested-rover",
                "under": "build",
            },
        ),
        laptop_data,
        "web(rover-battery-pack): new project Rover battery pack under demo-nested-rover/build",
    )
    child = _remote_yaml(laptop_data, "projects/rover-battery-pack/project.yaml")
    assert (child["parent"], child["under"], child["origin"]) == (
        "demo-nested-rover",
        "build",
        "manual",
    )

    _, head = _remote_head(laptop_data)
    for refused, code, says in [
        ({"kind": "learning", "name": "Tyre models"}, 409, "already exists"),
        ({"kind": "project", "name": "Tyre Models"}, 409, "already exists"),
        ({"kind": "project", "name": "The tyre model"}, 409, "looks like 'Tyre Models'"),
        ({"kind": "learning", "name": "X y", "parent": "tyre-models", "under": "z"}, 400, "Only"),
        ({"kind": "project", "name": "X y", "parent": "nope", "under": "z"}, 422, "nope"),
        ({"kind": "project", "name": "X y", "parent": "demo-nested-rover"}, 400, "together"),
        ({"kind": "list", "name": "X y"}, 400, "'kind'"),
        ({"kind": "project", "name": " "}, 400, "'name'"),
        ({"kind": "project", "name": "X y", "status": "done"}, 400, "Unsupported"),
    ]:
        resp = _post(client, C, refused)
        assert resp.status_code == code and says in resp.json()["detail"], (refused, resp.text)
    wrong = _post(client, f"{C}/tyre-models/delete", {"name": "Nested Rover"})
    assert wrong.status_code == 409
    assert _remote_head(laptop_data)[1] == head

    body = _assert_ok(
        _post(client, f"{C}/tyre-models/delete", {"name": "tyre models"}),
        laptop_data,
        "web(learning/tyre-models): move to bin",
    )
    assert body["purge_at"] and body["entry"].startswith("tyre-models--")
    index = client.get("/agent/v1/index", headers=READ).json()
    assert [(b["id"], b["kind"]) for b in index["bin"]] == [("tyre-models", "learning")]
    # Creating it again points at the bin
    resp = _post(client, C, {"kind": "learning", "name": "Tyre models"})
    assert resp.status_code == 409 and "in the bin" in resp.json()["detail"]
    _assert_ok(
        _post(client, f"{C}/tyre-models/restore", {}),
        laptop_data,
        "web(learning/tyre-models): restore from bin",
    )
    path = _remote_yaml(laptop_data, "learning/tyre-models/path.yaml")
    assert path["topics"][0]["name"] == "Slip ratio"
    assert _post(client, f"{C}/tyre-models/restore", {}).status_code == 404


def test_disallowed_writes_and_routes_are_rejected(agent_env) -> None:
    client, laptop_data = agent_env
    _, head_before = _remote_head(laptop_data)

    add = {"name": "X thing"}
    refused_changes = [
        ([], 400),
        ("done", 400),
        (["done"], 400),
        ([add] * 41, 400),
        ([{}], 400),
        ([{"item_id": "navigation"}], 400),
        # No renames, moves, explicit positions or other fields
        ([{"item_id": "navigation", "name": "Renamed"}], 400),
        ([{"item_id": "navigation", "parent_id": "testing"}], 400),
        ([{"item_id": "navigation", "description": "y"}], 400),
        ([{**add, "position": 0}], 400),
        ([{"item_id": "navigation", "notes": 5}], 400),
        ([{"item_id": "navigation", "depends_on": "ekf"}], 400),
        ([{"item_id": "../x", "status": "done"}], 400),
        ([{"item_id": "build", "status": "finished"}], 400),
        ([{"item_id": "build", "status": ["done"]}], 400),
        ([{"item_id": "build", "depends_on": ["ekf"]}], 400),
        ([{"item_id": "no-such-item", "status": "done"}], 404),
        ([{**add, "parent_id": "no-such-item"}], 404),
        ([{**add, "parent_id": "build", "depends_on": ["no-such-item"]}], 404),
        ([{**add, "new_id": "ekf"}], 422),
        ([{"item_id": "ekf-local", "depends_on": ["field-trials"]}], 422),  # a circle
        ([{"item_id": "ekf", "notes": "n" * 1001}], 422),
        ([{"item_id": "ekf", "notes": "see /Users/someone/secret.txt"}], 422),
        # One bad change saves none of them
        ([{"item_id": "ekf-local", "status": "done"}, {"item_id": "nope", "notes": "x"}], 404),
    ]
    version = _version(client, P)
    for changes, code in refused_changes:
        resp = _post(client, f"{P}/changes", {"version": version, "changes": changes})
        assert resp.status_code == code, (changes, resp.text)
        assert isinstance(resp.json()["detail"], str)
    # Learning items cannot be parked
    assert _save(client, L, {"item_id": "aliasing", "status": "parked"}).status_code == 400
    for body, code in [
        ({"name": "X", "status": "done"}, 400),
        ({"summary": "no name"}, 400),
        ({"name": "X", "under": "no-such-item"}, 404),
    ]:
        assert _post(client, SUGGEST, body).status_code == code, body

    # Headers: X-Workbench is required; writes must be JSON
    good = {"version": version, "changes": [{"item_id": "build", "status": "done"}]}
    assert _post(client, f"{P}/changes", good, headers=None).status_code == 403
    resp = client.post(
        f"{P}/changes", headers={**READ, "Content-Type": "text/plain"}, content=json.dumps(good)
    )
    assert resp.status_code == 415

    # Every other dashboard write (and the dashboard API itself) does not exist here
    missing_routes = [
        f"{P}/items/ekf/move",
        f"{P}/items/ekf/fields",
        f"{P}/status",
        f"{P}/fields",
        f"{P}/parent",
        f"{SUGGEST}/x/keep",
        f"{SUGGEST}/x/dismiss",
        # The bin can be filled and restored from, never emptied
        f"{P}/purge",
        "/agent/v1/bin/project/demo-nested-rover--20261209T143005Z/purge",
        "/api/projects/demo-nested-rover/delete",
        "/agent/v1/today",
        "/agent/v1/today/enabled",
        "/agent/v1/sync",
        "/api/projects/demo-nested-rover/items/build/status",
        "/api/sync",
    ]
    for url in missing_routes:
        assert _post(client, url, {"status": "done"}).status_code == 404, url
    assert client.delete(f"{P}/items/ekf", headers=WRITE_HEADERS).status_code == 404
    for url in ("/api/snapshot", "/docs", "/openapi.json", "/"):
        assert client.get(url, headers=READ).status_code == 404, url

    assert _remote_head(laptop_data)[1] == head_before


def test_settings_from_env() -> None:
    assert agent_socket_settings_from_env({}) is None
    assert agent_socket_settings_from_env({"WORKBENCH_AGENT_SOCKET": " "}) is None
    settings = agent_socket_settings_from_env(
        {
            "WORKBENCH_AGENT_SOCKET": "/agent/agent.sock",
            "WORKBENCH_AGENT_SOCKET_UID": "1001",
            "WORKBENCH_AGENT_SOCKET_GID": "",
        }
    )
    assert settings == AgentSocketSettings(Path("/agent/agent.sock"), uid=1001, gid=None)
    with pytest.raises(ValueError, match="WORKBENCH_AGENT_SOCKET_GID"):
        agent_socket_settings_from_env(
            {"WORKBENCH_AGENT_SOCKET": "/a.sock", "WORKBENCH_AGENT_SOCKET_GID": "mcpsvc"}
        )


@pytest.fixture
def short_dir():
    """A directory with a short path: Unix socket paths are limited to about 100 bytes."""
    with tempfile.TemporaryDirectory(prefix="wba-") as d:
        yield Path(d)


def test_bind_refuses_to_replace_a_non_socket(short_dir: Path) -> None:
    path = short_dir / "agent.sock"
    path.write_text("not a socket", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not a socket"):
        bind_agent_socket(AgentSocketSettings(path))
    assert path.read_text(encoding="utf-8") == "not a socket"


def test_server_serves_agent_api_on_unix_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_dir: Path
) -> None:
    state, laptop_data = _seed_state(tmp_path, monkeypatch)
    sock_path = short_dir / "agent" / "agent.sock"
    sock_path.parent.mkdir()
    # A socket file left behind by an earlier run is replaced
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(sock_path))
    stale.close()
    assert sock_path.exists()

    monkeypatch.setenv("WORKBENCH_AGENT_SOCKET", str(sock_path))
    monkeypatch.setenv("WORKBENCH_AGENT_SOCKET_UID", str(os.getuid()))
    monkeypatch.setenv("WORKBENCH_AGENT_SOCKET_GID", str(os.getgid()))
    app = create_app(state=state, enable_background_loop=False)

    with TestClient(app) as dashboard:
        st = sock_path.lstat()
        assert stat.S_ISSOCK(st.st_mode)
        assert stat.S_IMODE(st.st_mode) == 0o600
        assert (st.st_uid, st.st_gid) == (os.getuid(), os.getgid())

        transport = httpx.HTTPTransport(uds=str(sock_path))
        with httpx.Client(transport=transport, base_url="http://agent", timeout=60) as agent:
            index = agent.get("/agent/v1/index", headers={"X-Workbench": "1"})
            assert index.status_code == 200, index.text
            assert any(p["id"] == "demo-nested-rover" for p in index.json()["projects"])
            assert agent.get("/api/snapshot", headers={"X-Workbench": "1"}).status_code == 404

            version = agent.get(P, headers=READ).json()["version"]
            resp = agent.post(
                f"{P}/changes",
                headers=WRITE_HEADERS,
                json={
                    "version": version,
                    "changes": [{"item_id": "build", "status": "in_progress"}],
                },
            )
            _assert_ok(resp, laptop_data, "web(demo-nested-rover/build): status in_progress")

        # The dashboard sees the agent's write in its one shared snapshot
        snap = dashboard.get("/api/snapshot").json()
        rover = next(p for p in snap["projects"] if p["id"] == "demo-nested-rover")
        assert rover["phases"][0]["status"] == "in_progress"

    assert not sock_path.exists()


def test_no_socket_when_not_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state, _ = _seed_state(tmp_path, monkeypatch)
    app = create_app(state=state, enable_background_loop=False, web_dist=tmp_path / "no-web")
    with TestClient(app) as dashboard:
        assert dashboard.get("/api/status").json()["last_error"] is None
        # The agent routes are never part of the dashboard app itself
        assert dashboard.get("/agent/v1/index", headers={"X-Workbench": "1"}).status_code == 404
    assert not any(state.state_dir.rglob("*.sock"))
