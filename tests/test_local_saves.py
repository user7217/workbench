"""Local saves: the server saves to its own copy at once and exchanges with GitHub afterwards."""

from __future__ import annotations

import datetime
import json
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from workbench import bin as wbbin
from workbench import edits
from workbench.discovery.register import DiscoveredRepoCandidate
from workbench.edits import EditError
from workbench.gitops import (
    clone_repo,
    commit_all,
    init_bare_repo,
    init_repo,
    push_head_to_branch,
    run_git,
)
from workbench.merge import Clash
from workbench.server.app import create_app
from workbench.server.sync import ServerState
from workbench.server.writes import (
    add_suggestion,
    delete_project,
    delete_project_item,
    purge_expired_suggestions,
    save_discovered_repos,
    set_today,
    settle_clash,
    update_project_fields,
    update_project_item_fields,
    update_project_item_status,
)
from workbench.server.writes._transaction import _run_transaction
from workbench.server.writes.structure import restore_item
from workbench.yamlio import dump_yaml_roundtrip, load_yaml_roundtrip

HEADERS = {"X-Workbench": "1"}


def _card(card: str, *items: str, extra: str = "") -> str:
    parts = "".join(
        f"      - id: {card}-{i}\n        name: {i}\n        status: not_started\n" for i in items
    )
    return (
        f"schema_version: 1\nid: {card}\nname: {card.title()}\ndescription: ''\nstatus: active\n"
        f"origin: manual\nupdated: 2026-10-01\n{extra}repos: []\nlinks: []\nphases:\n"
        f"  - id: {card}-main\n    name: Main\n    status: not_started\n    components:\n{parts}"
    )


class World:
    """A data repo "on GitHub", another computer with a clone of it, and the server."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.remote = tmp / "remote.git"
        init_bare_repo(self.remote)
        seed = tmp / "seed"
        init_repo(seed)
        (seed / "workbench.yaml").write_text("schema_version: 1\n")
        for card in ("alpha", "beta"):
            file = seed / f"projects/{card}/project.yaml"
            file.parent.mkdir(parents=True)
            file.write_text(_card(card, "one", "two", "three"))
        commit_all(seed, "create(alpha): start")
        run_git(["remote", "add", "origin", str(self.remote)], cwd=seed)
        assert push_head_to_branch(seed)
        self.laptop = tmp / "laptop"
        clone_repo(str(self.remote), self.laptop)
        self.state = self.start()

    def start(self) -> ServerState:
        state = ServerState(str(self.remote), self.tmp / "state", local_saves=True)
        if not state.load_local_copy():
            assert state.sync_once()
        return state

    def offline(self) -> None:
        self.remote.rename(self.tmp / "away.git")

    def online(self) -> None:
        (self.tmp / "away.git").rename(self.remote)

    def push(self, edit: Callable[[Path], None], message: str = "update(alpha): x") -> None:
        """An edit made on the other computer, on top of what GitHub has."""
        for _attempt in range(10):
            run_git(["fetch", "origin", "main"], cwd=self.laptop)
            run_git(["reset", "--hard", "origin/main"], cwd=self.laptop)
            edit(self.laptop)
            commit_all(self.laptop, message)
            if push_head_to_branch(self.laptop):
                return
        raise AssertionError("the server kept pushing first")

    def push_item(self, card: str, item: str, **values: Any) -> None:
        def edit(root: Path) -> None:
            path = root / f"projects/{card}/project.yaml"
            doc = load_yaml_roundtrip(path)
            edits.locate_project_item(doc, item).node.update(values)
            dump_yaml_roundtrip(doc, path)

        self.push(edit)

    def item(self, card: str, item: str) -> dict[str, Any] | None:
        for project in self.state.get_snapshot_dict()["projects"]:
            if project["id"] == card:
                spot = edits.locate_project_item(project, item)
                return spot and spot.node
        return None

    def github(self, args: list[str]) -> str:
        return run_git(args, cwd=self.remote).stdout.strip()

    def in_step(self) -> bool:
        local = run_git(["rev-parse", self.state.local_ref], cwd=self.state.repo_dir).stdout.strip()
        return local == self.github(["rev-parse", "main"]) == self.state.last_good_commit


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


# -- saving and sending ----------------------------------------------------------------------------


def test_a_save_works_without_github_and_is_sent_later(world: World) -> None:
    world.offline()
    snap = update_project_item_status(world.state, "alpha", "alpha-one", "done")
    saved = snap["commit"]
    assert world.item("alpha", "alpha-one")["status"] == "done"
    assert not world.state.sync_once()
    backup = world.state.get_status_dict()["backup"]
    assert backup["pending"] == 1 and backup["since"] and backup["error"]
    # Not a problem with the data, so not reported as one
    assert world.state.get_status_dict()["last_error"] is None

    world.online()
    assert world.state.sync_once()
    assert world.state.get_status_dict()["backup"] == {"pending": 0, "since": None, "error": None}
    assert world.in_step() and world.github(["rev-parse", "main"]) == saved


def test_unsent_saves_survive_a_restart(world: World) -> None:
    world.offline()
    update_project_item_status(world.state, "alpha", "alpha-one", "done")
    (world.state.snapshot_path).unlink()
    world.state = world.start()
    assert world.item("alpha", "alpha-one")["status"] == "done"
    assert world.state.get_status_dict()["backup"]["pending"] == 1
    world.online()
    assert world.state.sync_once() and world.in_step()


def test_a_save_that_breaks_the_data_changes_nothing(world: World) -> None:
    before = world.state.get_snapshot_dict()
    with pytest.raises(EditError):
        update_project_item_fields(
            world.state, "alpha", "alpha-one", {"notes": "in /Users/jane/secret"}
        )
    assert world.state.get_snapshot_dict() == before
    assert world.state.sync_once() and world.in_step()


def test_saves_keep_their_commit_when_github_has_changes_too(world: World) -> None:
    saved = update_project_item_status(world.state, "alpha", "alpha-one", "done")["commit"]
    world.push_item("alpha", "alpha-two", notes="from the laptop")
    assert world.state.sync_once() and world.in_step()
    assert world.item("alpha", "alpha-one")["status"] == "done"
    assert world.item("alpha", "alpha-two")["notes"] == "from the laptop"
    assert world.state.read_clashes() == []
    # Still a commit of the history, so `workbench undo <commit>` finds it
    assert saved in world.github(["log", "--format=%H", "main"]).split()
    # The other computer can go on from it
    world.push_item("alpha", "alpha-three", notes="more")
    assert world.state.sync_once() and world.in_step()


def test_new_commits_on_github_are_taken_over(world: World) -> None:
    world.push_item("beta", "beta-one", status="done")
    assert world.state.sync_once() and world.in_step()
    assert world.item("beta", "beta-one")["status"] == "done"


def test_broken_data_on_github_does_not_stop_saves(world: World) -> None:
    good = (world.laptop / "projects/beta/project.yaml").read_text()
    path = "projects/beta/project.yaml"
    world.push(lambda root: (root / path).write_text(good.replace("active", "nonsense")) and None)
    update_project_item_status(world.state, "alpha", "alpha-one", "done")
    assert not world.state.sync_once()
    status = world.state.get_status_dict()
    assert status["backup"]["pending"] == 1 and "project.yaml" in status["last_error"]["file"]
    assert world.item("alpha", "alpha-one")["status"] == "done"

    world.push(lambda root: (root / path).write_text(good) and None)
    assert world.state.sync_once() and world.in_step()
    assert world.state.get_status_dict()["last_error"] is None


def test_a_deleted_item_can_be_restored_before_and_after_sending(world: World) -> None:
    delete_project_item(world.state, "alpha", "alpha-one", {"confirm": True})
    restore_item(world.state, "project", "alpha", "alpha-one")
    delete_project_item(world.state, "alpha", "alpha-one", {"confirm": True})
    world.push_item("alpha", "alpha-two", notes="x")
    assert world.state.sync_once()
    restore_item(world.state, "project", "alpha", "alpha-one")
    assert world.item("alpha", "alpha-one") is not None


def test_repositories_found_on_github_are_saved_locally(world: World) -> None:
    world.offline()
    found = [DiscoveredRepoCandidate("Rover", "a" * 40, "someone/rover")]
    assert save_discovered_repos(world.state, found) == ["rover"]
    assert save_discovered_repos(world.state, found) == []
    assert world.state.get_status_dict()["backup"]["pending"] == 1


# -- clashes ---------------------------------------------------------------------------------------


def _clash(world: World) -> dict[str, Any]:
    update_project_item_fields(world.state, "alpha", "alpha-one", {"notes": "from the page"})
    world.push_item("alpha", "alpha-one", notes="from the laptop")
    assert world.state.sync_once() and world.in_step()
    (clash,) = world.state.get_status_dict()["clashes"]
    assert (clash["here"], clash["there"]) == ("from the page", "from the laptop")
    assert world.item("alpha", "alpha-one")["notes"] == "from the page"
    return clash


def test_a_clash_can_be_settled_either_way(world: World) -> None:
    clash = _clash(world)
    settle_clash(world.state, clash["id"], {"use": "there"})
    assert world.item("alpha", "alpha-one")["notes"] == "from the laptop"
    assert world.state.get_status_dict()["clashes"] == []
    with pytest.raises(EditError):
        settle_clash(world.state, clash["id"], {"use": "here"})
    assert world.state.sync_once() and world.in_step()


def test_keeping_the_version_here_saves_nothing(world: World) -> None:
    clash = _clash(world)
    before = world.state.last_good_commit
    settle_clash(world.state, clash["id"], {"use": "here"})
    assert world.state.last_good_commit == before
    assert world.state.read_clashes() == []


@pytest.mark.parametrize("use", ["here", "there"])
def test_two_names_for_one_link_can_be_settled(world: World, use: str) -> None:
    def label(text: str) -> Callable[[Path], None]:
        def edit(root: Path) -> None:
            path = root / "projects/alpha/project.yaml"
            doc = load_yaml_roundtrip(path)
            doc["links"] = [{"label": text, "url": "https://example.com/a"}]
            dump_yaml_roundtrip(doc, path)

        return edit

    world.push(label("Docs"))
    assert world.state.sync_once()
    world.push(label("Manual"))
    link = {"label": "Guide", "url": "https://example.com/a"}

    def save(root: Path) -> str:
        label("Guide")(root)
        return "edit(alpha): rename the link"

    _run_transaction(world.state, "test", save)
    assert world.state.sync_once()
    [clash] = world.state.read_clashes()
    settle_clash(world.state, clash["id"], {"use": use})
    assert world.state.read_clashes() == []
    [alpha] = [p for p in world.state.get_snapshot_dict()["projects"] if p["id"] == "alpha"]
    assert alpha["links"] == [{**link, "label": "Guide" if use == "here" else "Manual"}]


def test_two_places_for_one_item_can_be_settled(world: World) -> None:
    from workbench.server.writes import move_project_item

    move_project_item(
        world.state, "alpha", "alpha-three", {"parent_id": "alpha-one", "position": 0}
    )

    def move(root: Path) -> None:
        path = root / "projects/alpha/project.yaml"
        doc = load_yaml_roundtrip(path)
        parts = doc["phases"][0]["components"]
        parts[1]["components"] = [parts.pop(2)]
        dump_yaml_roundtrip(doc, path)

    world.push(move)
    assert world.state.sync_once()
    (clash,) = world.state.read_clashes()
    assert clash["field"] == "place"
    settle_clash(world.state, clash["id"], {"use": "there"})
    assert "alpha-three" in edits.collect_item_ids(world.item("alpha", "alpha-two"))


def test_two_halves_of_a_loop_keep_the_whole_card_here(world: World) -> None:
    from workbench.server.writes._transaction import _commit_edit

    def needs(doc: Any) -> None:
        edits.set_project_item_dependencies(doc, "alpha", "alpha-one", ["alpha-two"])

    _commit_edit(world.state, "project", "alpha", needs, "edit(alpha/alpha-one): depends_on")
    world.push_item("alpha", "alpha-two", depends_on=["alpha-one"])
    assert world.state.sync_once() and world.in_step()
    (clash,) = world.state.read_clashes()
    assert clash["field"] == "file" and clash["card_name"] == "Alpha"
    # The page does not need the whole file
    assert world.state.get_status_dict()["clashes"][0]["there"] is None
    settle_clash(world.state, clash["id"], {"use": "there"})
    assert world.item("alpha", "alpha-two")["depends_on"] == ["alpha-one"]


# -- whole cards -------------------------------------------------------------------------------------


def _delete_card(root: Path) -> None:
    wbbin.move_to_bin(root, "project", "alpha")


def _restored(world: World) -> None:
    from workbench.server.writes import restore_card

    restore_card(world.state, "alpha")


@pytest.mark.parametrize("deleted_here", [True, False])
def test_edits_to_a_deleted_card_go_with_it_into_the_bin(world: World, deleted_here: bool) -> None:
    if deleted_here:
        delete_project(world.state, "alpha", {"confirm": True})
        world.push_item("alpha", "alpha-one", notes="late edit")
    else:
        update_project_item_fields(world.state, "alpha", "alpha-one", {"notes": "late edit"})
        world.push(_delete_card)
    assert world.state.sync_once() and world.in_step()
    assert world.item("alpha", "alpha-one") is None
    (clash,) = world.state.read_clashes()
    assert (clash["kind"], clash["card_name"]) == ("kept", "Alpha")
    _restored(world)
    assert world.item("alpha", "alpha-one")["notes"] == "late edit"


def test_a_card_deleted_on_both_sides_is_in_the_bin_once(world: World) -> None:
    delete_project(world.state, "alpha", {"confirm": True})
    time.sleep(1.1)  # another second, so another name in the bin
    world.push(_delete_card)
    assert world.state.sync_once() and world.in_step()
    assert len(world.state.get_snapshot_dict()["bin"]) == 1


def test_a_child_of_a_deleted_project_stands_on_its_own(world: World) -> None:
    delete_project(world.state, "alpha", {"confirm": True})

    def attach(root: Path) -> None:
        path = root / "projects/beta/project.yaml"
        doc = load_yaml_roundtrip(path)
        doc["parent"], doc["under"] = "alpha", "alpha-one"
        dump_yaml_roundtrip(doc, path)

    world.push(attach)
    assert world.state.sync_once() and world.in_step()
    beta = next(p for p in world.state.get_snapshot_dict()["projects"] if p["id"] == "beta")
    assert "parent" not in beta
    assert [c["field"] for c in world.state.read_clashes()] == ["parent"]


def test_todays_list_is_combined(world: World) -> None:
    day = {"day": "2026-10-02", "entries": [{"kind": "project", "id": "alpha"}]}
    set_today(world.state, day)
    text = (
        "schema_version: 1\nday: 2026-10-03\nentries:\n"
        "  - kind: project\n    id: beta\n    added: 2026-10-03\n"
    )
    world.push(lambda root: (root / "today.yaml").write_text(text) and None)
    assert world.state.sync_once() and world.in_step()
    today = world.state.get_snapshot_dict()["today"]
    assert {e["id"] for e in today["entries"]} == {"alpha", "beta"}


# -- the app -----------------------------------------------------------------------------------------


def _until(check: Callable[[], bool], seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return False


def test_the_app_sends_each_save_by_itself(world: World) -> None:
    # No polling, so only the save itself can have started it
    with TestClient(create_app(state=world.state, poll_seconds=0)) as client:
        body = {"status": "done"}
        res = client.post("/api/projects/alpha/items/alpha-one/status", json=body, headers=HEADERS)
        assert res.status_code == 200
        saved = res.json()["snapshot"]["commit"]
        assert _until(lambda: world.github(["rev-parse", "main"]) == saved)
        assert _until(lambda: client.get("/api/status").json()["backup"]["pending"] == 0)


def test_the_app_starts_and_retries_without_github(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("workbench.server.app.RETRY_SECONDS", 0.1)
    world.offline()
    with TestClient(create_app(state=world.state, poll_seconds=0)) as client:
        update_project_fields(world.state, "alpha", {"description": "offline"})
        assert _until(lambda: bool(client.get("/api/status").json()["backup"]["error"]))
        world.online()
        assert _until(world.in_step)


def test_a_clash_is_settled_over_http(world: World) -> None:
    clash = _clash(world)
    with TestClient(create_app(state=world.state, enable_background_loop=False)) as client:
        url = f"/api/clashes/{clash['id']}"
        assert client.post(url, json={"use": "both"}, headers=HEADERS).status_code == 400
        res = client.post(url, json={"use": "there"}, headers=HEADERS)
        assert res.status_code == 200 and res.json()["status"]["clashes"] == []
        assert client.post(url, json={"use": "there"}, headers=HEADERS).status_code == 404


def test_turning_local_saves_off_sends_what_is_left(world: World) -> None:
    world.offline()
    update_project_item_status(world.state, "alpha", "alpha-one", "done")
    world.online()
    state = ServerState(str(world.remote), world.tmp / "state")
    with TestClient(create_app(state=state, enable_background_loop=False)) as client:
        assert "done" in world.github(["show", "main:projects/alpha/project.yaml"])
        assert client.get("/api/status").json()["backup"] is None


def test_turning_local_saves_off_without_github_loses_nothing(world: World) -> None:
    # Both sides have new commits, so GitHub's version alone would lack the save made here
    world.push_item("beta", "beta-one", status="done")
    update_project_item_status(world.state, "alpha", "alpha-one", "done")
    world.offline()
    world.state = ServerState(str(world.remote), world.tmp / "state")
    with TestClient(create_app(state=world.state, poll_seconds=0)) as client:
        assert client.get("/api/status").json()["backup"]["pending"] == 1
        assert world.item("alpha", "alpha-one")["status"] == "done"
        world.online()
        assert _until(world.in_step)
    assert world.item("beta", "beta-one")["status"] == "done"
    # Everything is sent, so the next start is without local saves
    state = ServerState(str(world.remote), world.tmp / "state")
    with TestClient(create_app(state=state, enable_background_loop=False)) as client:
        assert client.get("/api/status").json()["backup"] is None


def test_saves_and_fetches_at_the_same_time_do_not_disturb_each_other(world: World) -> None:
    stop = threading.Event()
    failed: list[str | None] = []

    def exchange() -> None:
        while not stop.is_set():
            if not world.state.sync_once():
                failed.append(world.state.backup.error)

    thread = threading.Thread(target=exchange)
    thread.start()
    try:
        for i in range(12):
            update_project_item_fields(world.state, "alpha", "alpha-one", {"notes": f"note {i}"})
            if i % 4 == 0:
                world.push_item("beta", "beta-one", notes=f"laptop {i}")
    finally:
        stop.set()
        thread.join()
    assert failed == []
    assert world.state.sync_once() and world.in_step()
    assert world.item("alpha", "alpha-one")["notes"] == "note 11"
    assert world.item("beta", "beta-one")["notes"] == "laptop 8"


def test_the_setting_turns_it_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKBENCH_STATE_DIR", str(tmp_path / "s"))
    monkeypatch.setenv("WORKBENCH_LOCAL_SAVES", "1")
    assert create_app().state.workbench.local_saves
    monkeypatch.setenv("WORKBENCH_LOCAL_SAVES", "0")
    assert not create_app().state.workbench.local_saves


def test_a_lost_clash_file_is_not_an_error(world: World) -> None:
    world.state.clashes_path.write_text("not json")
    assert world.state.read_clashes() == []
    world.state.clashes_path.write_text(json.dumps({"no": "list"}))
    assert world.state.read_clashes() == []


def test_a_damaged_clash_does_not_stop_sending(world: World) -> None:
    good = Clash("value", "projects/alpha/project.yaml", None, "name", "a", "b").to_dict()
    wrong = [{"id": []}, {"item": 3}, {"kind": "x"}, {"path": None}, {"field": "place"}]
    damaged = [{}, {"id": "x"}, 3, *({**good, **w} for w in wrong)]
    world.state.clashes_path.write_text(json.dumps(damaged))
    clash = _clash(world)
    assert [c["id"] for c in world.state.read_clashes()] == [clash["id"]]
    assert world.in_step()


def test_the_first_start_without_github_reports_it(world: World) -> None:
    shutil.rmtree(world.tmp / "state")
    world.offline()
    state = ServerState(str(world.remote), world.tmp / "state", local_saves=True)
    assert not state.sync_once()
    assert state.get_status_dict()["last_error"]
    with pytest.raises(EditError) as err:
        update_project_item_status(state, "alpha", "alpha-one", "done")
    assert err.value.status_code == 503


def test_old_suggestions_are_removed_from_the_servers_copy(world: World) -> None:
    add_suggestion(world.state, "alpha", {"name": "Dark mode"})
    day = datetime.date.today()
    assert purge_expired_suggestions(world.state, day + datetime.timedelta(days=2)) == 0
    assert purge_expired_suggestions(world.state, day + datetime.timedelta(days=3)) == 1
    alpha = next(p for p in world.state.get_snapshot_dict()["projects"] if p["id"] == "alpha")
    assert not alpha.get("suggestions")
    assert world.state.sync_once()
    assert world.in_step()
