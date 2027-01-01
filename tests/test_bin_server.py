"""The bin on the server: delete / restore / purge endpoints, the snapshot's `bin` list, and
purging expired entries from the background sync loop."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench.demo import init_demo_environment
from workbench.gitops import (
    commit_all,
    create_worktree,
    push_head_to_branch,
    remove_worktree,
    run_git,
)
from workbench.server.app import create_app
from workbench.server.sync import ServerState
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

WRITE_HEADERS = {"X-Workbench": "1", "Content-Type": "application/json"}
WS = "demo-weather-station"
CHILD = """schema_version: 1
id: shield-lab
name: Shield Lab
status: active
parent: demo-weather-station
under: radiation-shield
origin: manual
updated: 2026-12-01
phases: []
"""


def _remote_head(data: Path) -> str:
    run_git(["fetch", "origin", "main"], cwd=data)
    return run_git(["log", "origin/main", "-n1", "--format=%s"], cwd=data).stdout.strip()


def _remote_files(data: Path, prefix: str) -> list[str]:
    run_git(["fetch", "origin", "main"], cwd=data)
    out = run_git(["ls-tree", "-r", "--name-only", "origin/main", prefix], cwd=data).stdout
    return out.splitlines()


def _remote_yaml(data: Path, rel: str) -> dict:
    run_git(["fetch", "origin", "main"], cwd=data)
    return to_plain_python(
        load_yaml_str_roundtrip(run_git(["show", f"origin/main:{rel}"], cwd=data).stdout)
    )


def _edit_remote(data: Path, tmp_path: Path, edit, message: str) -> None:
    wt = tmp_path / f"wt-{abs(hash(message))}"
    run_git(["fetch", "origin", "main"], cwd=data)
    create_worktree(data, wt, ref="origin/main")
    edit(wt)
    commit_all(wt, message)
    assert push_head_to_branch(wt, branch="main")
    remove_worktree(data, wt)


def _seed_links(wt: Path) -> None:
    (wt / "projects" / "shield-lab").mkdir(parents=True)
    (wt / "projects" / "shield-lab" / "project.yaml").write_text(CHILD, encoding="utf-8")
    lp = wt / "learning" / "demo-signal-processing" / "path.yaml"
    text = lp.read_text(encoding="utf-8")
    lp.write_text(text.replace("topics:", f"related_projects:\n  - {WS}\ntopics:", 1), "utf-8")


@pytest.fixture
def bin_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    info = init_demo_environment(tmp_path / "demo")
    data = Path(info["laptop_data_dir"])
    monkeypatch.setenv("HOME", str(Path(info["laptop_home"])))
    _edit_remote(data, tmp_path, _seed_links, "seed links")
    state = ServerState(
        remote_url=str(Path(info["remote_bare"])),
        state_dir=tmp_path / "server_state",
        branch="main",
        bin_retention_days=14,
    )
    app = create_app(state=state, enable_background_loop=False)
    with TestClient(app) as client:
        assert client.get("/api/status").json()["last_error"] is None
        yield client, data, state


def _post(client: TestClient, url: str, body: dict):
    return client.post(url, headers=WRITE_HEADERS, json=body)


def test_delete_restore_purge_endpoints(bin_env) -> None:
    client, data, _state = bin_env
    assert client.get("/api/snapshot").json()["bin"] == []
    assert any(
        lp.get("related_projects") == [WS] for lp in client.get("/api/snapshot").json()["learning"]
    )

    # confirm is required; unknown ids are 404
    assert _post(client, f"/api/projects/{WS}/delete", {}).status_code == 400
    assert _post(client, f"/api/projects/{WS}/delete", {"confirm": True, "x": 1}).status_code == 400
    assert _post(client, "/api/projects/nope/delete", {"confirm": True}).status_code == 404

    resp = _post(client, f"/api/projects/{WS}/delete", {"confirm": True})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True and body["detached"] == ["shield-lab"]
    assert re.fullmatch(rf"{WS}--\d{{8}}T\d{{6}}Z", body["entry"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", body["purge_at"])
    snap = body["snapshot"]
    assert WS not in [p["id"] for p in snap["projects"]]
    assert "parent" not in next(p for p in snap["projects"] if p["id"] == "shield-lab")
    sp = next(lp for lp in snap["learning"] if lp["id"] == "demo-signal-processing")
    assert sp["related_projects"] == []
    assert snap["bin"] == [
        {
            "kind": "project",
            "entry": body["entry"],
            "id": WS,
            "name": "Weather Station",
            "deleted_at": snap["bin"][0]["deleted_at"],
            "purge_at": body["purge_at"],
            "days_left": 14,
            "detached": ["shield-lab"],
        }
    ]
    assert _remote_head(data) == f"delete({WS}): move to bin; detached shield-lab"

    # A learning path, deleted later, is listed first
    time.sleep(1.1)
    resp = _post(client, "/api/learning/demo-control-theory/delete", {"confirm": True})
    assert resp.status_code == 200, resp.text
    lp_entry = resp.json()["entry"]
    assert resp.json()["detached"] == []
    assert [e["entry"] for e in resp.json()["snapshot"]["bin"]] == [lp_entry, body["entry"]]
    assert _remote_head(data) == "delete(learning/demo-control-theory): move to bin"

    # Restore: bad kind / unknown entry / unknown keys
    assert _post(client, f"/api/bin/other/{body['entry']}/restore", {}).status_code == 404
    assert _post(client, f"/api/bin/learning/{body['entry']}/restore", {}).status_code == 404
    assert _post(client, f"/api/bin/project/{body['entry']}/restore", {"a": 1}).status_code == 400
    resp = _post(client, f"/api/bin/project/{body['entry']}/restore", {})
    assert resp.status_code == 200, resp.text
    assert resp.json()["kind"] == "project" and resp.json()["id"] == WS
    assert WS in [p["id"] for p in resp.json()["snapshot"]["projects"]]
    assert [e["entry"] for e in resp.json()["snapshot"]["bin"]] == [lp_entry]
    assert _remote_head(data) == f"restore({WS}): from bin"

    # 409 while an active entry uses the id
    resp = _post(client, f"/api/projects/{WS}/delete", {"confirm": True})
    second = resp.json()["entry"]
    head = _remote_head(data)

    def recreate(wt: Path) -> None:
        (wt / "projects" / WS).mkdir()
        (wt / "projects" / WS / "project.yaml").write_text(
            CHILD.replace("shield-lab", WS)
            .replace("Shield Lab", "WS2")
            .replace(f"parent: {WS}\nunder: radiation-shield\n", ""),
            encoding="utf-8",
        )

    _edit_remote(data, Path(data).parent.parent / "tmpwt", recreate, "recreate ws")
    resp = _post(client, f"/api/bin/project/{second}/restore", {})
    assert resp.status_code == 409, resp.text
    assert "active project" in resp.json()["detail"]
    assert _remote_head(data) == "recreate ws" != head

    # Purge one entry now
    assert _post(client, f"/api/bin/learning/{lp_entry}/purge", {}).status_code == 400
    resp = _post(client, f"/api/bin/learning/{lp_entry}/purge", {"confirm": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert [e["entry"] for e in resp.json()["snapshot"]["bin"]] == [second]
    assert _remote_head(data) == "purge(learning/demo-control-theory): delete permanently"
    assert (
        _post(client, f"/api/bin/learning/{lp_entry}/purge", {"confirm": True}).status_code == 404
    )
    assert _remote_files(data, "bin/learning") == []


def _expire_all(wt: Path) -> None:
    for deleted in (wt / "bin").glob("*/*/deleted.yaml"):
        text = deleted.read_text(encoding="utf-8")
        deleted.write_text(
            re.sub(r"purge_at: .*", "purge_at: '2020-01-01T00:00:00Z'", text), "utf-8"
        )


def test_snapshot_days_left_and_background_purge(bin_env, tmp_path: Path) -> None:
    client, data, state = bin_env
    resp = _post(client, "/api/projects/demo-old-game/delete", {"confirm": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["snapshot"]["bin"][0]["days_left"] == 14
    _post(client, "/api/projects/demo-notes-sync/delete", {"confirm": True})

    from workbench.server.writes import purge_expired_bin

    # Nothing expired: no commit
    head = _remote_head(data)
    assert purge_expired_bin(state) == 0
    assert _remote_head(data) == head

    _edit_remote(data, tmp_path, _expire_all, "expire everything")
    assert state.sync_once(force=True)
    assert [e["days_left"] for e in client.get("/api/snapshot").json()["bin"]] == [0, 0]

    # The background loop purges them in one commit
    app = create_app(state=state, poll_seconds=0.05)
    with TestClient(app) as loop_client:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and loop_client.get("/api/snapshot").json()["bin"]:
            time.sleep(0.1)
        assert loop_client.get("/api/snapshot").json()["bin"] == []
    assert _remote_head(data) == "purge: 2 bin entries past 14 days"
    assert _remote_files(data, "bin/projects") == []
    # The ignore list stays after the purge
    assert _remote_yaml(data, "bin/ignored-repos.yaml")["repos"]


def test_retention_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from workbench.server import app as app_module

    monkeypatch.setenv("WORKBENCH_BIN_RETENTION_DAYS", "7")
    assert app_module._bin_retention_days() == 7
    monkeypatch.setenv("WORKBENCH_BIN_RETENTION_DAYS", "soon")
    assert app_module._bin_retention_days() == 30
    monkeypatch.delenv("WORKBENCH_BIN_RETENTION_DAYS")
    assert app_module._bin_retention_days() == 30


def test_old_suggestions_are_removed_in_the_background(bin_env, tmp_path: Path) -> None:
    client, data, state = bin_env
    rel = "projects/demo-robot-arm/project.yaml"

    from workbench.server.writes import purge_expired_suggestions

    # The demo's suggestions are new: no commit
    head = _remote_head(data)
    assert len(_remote_yaml(data, rel)["suggestions"]) == 3
    assert purge_expired_suggestions(state) == 0
    assert _remote_head(data) == head

    def age_two(wt: Path) -> None:
        path = wt / rel
        path.write_text(re.sub(r"added: .*", "added: 2026-01-01", path.read_text(), count=2))

    _edit_remote(data, tmp_path, age_two, "age two suggestions")
    before = _remote_yaml(data, rel)
    with TestClient(create_app(state=state, poll_seconds=0.05)):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not _remote_head(data).startswith("purge"):
            time.sleep(0.1)
    assert _remote_head(data) == "purge: 2 suggestions past 2 days"
    after = _remote_yaml(data, rel)
    assert after == {**before, "suggestions": before["suggestions"][2:]}
