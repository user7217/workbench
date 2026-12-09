"""The bin from the CLI (delete, restore, bin, bin empty, purging on every CLI write) against a
demo remote, and discovery skipping the repos of deleted projects."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workbench.cli import app
from workbench.config import load_local_config, save_local_config
from workbench.demo import init_demo_environment
from workbench.discovery.local import run_local_discovery
from workbench.discovery.register import DiscoveredRepoCandidate, register_discovered_repos
from workbench.gitops import (
    commit_all,
    create_worktree,
    get_root_commit,
    push_head_to_branch,
    remove_worktree,
    run_git,
)
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

runner = CliRunner()
WS = "demo-weather-station"


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    info = init_demo_environment(tmp_path / "demo")
    home = Path(info["laptop_home"])
    monkeypatch.setenv("HOME", str(home))
    info["home"] = home
    info["data"] = Path(info["laptop_data_dir"])
    info["ws_repo"] = Path(info["code_dir"]) / "weather-station"
    return info


def _invoke(args: list[str], input: str | None = None):
    res = runner.invoke(app, args, input=input)
    assert res.exit_code == 0, res.output
    return res


def _remote_subjects(data: Path, n: int) -> list[str]:
    run_git(["fetch", "origin", "main"], cwd=data)
    return run_git(["log", f"-n{n}", "--format=%s", "origin/main"], cwd=data).stdout.splitlines()


def _remote_files(data: Path, prefix: str) -> list[str]:
    run_git(["fetch", "origin", "main"], cwd=data)
    out = run_git(["ls-tree", "-r", "--name-only", "origin/main", prefix], cwd=data).stdout
    return out.splitlines()


def _remote_yaml(data: Path, rel: str) -> dict:
    run_git(["fetch", "origin", "main"], cwd=data)
    return to_plain_python(
        load_yaml_str_roundtrip(run_git(["show", f"origin/main:{rel}"], cwd=data).stdout)
    )


def _expire_entry(data: Path, tmp_path: Path, entry_rel: str) -> None:
    """Rewrite a bin entry's purge_at into the past directly on the remote."""
    wt = tmp_path / "wt_expire"
    run_git(["fetch", "origin", "main"], cwd=data)
    create_worktree(data, wt, ref="origin/main")
    deleted = wt / entry_rel / "deleted.yaml"
    text = deleted.read_text(encoding="utf-8")
    deleted.write_text(
        re.sub(r"purge_at: .*", "purge_at: '2020-01-01T00:00:00Z'", text), encoding="utf-8"
    )
    commit_all(wt, "expire a bin entry")
    assert push_head_to_branch(wt, branch="main")
    remove_worktree(data, wt)


def test_delete_list_restore_and_empty(demo: dict) -> None:
    data = demo["data"]
    origin_before = _remote_yaml(data, f"projects/{WS}/project.yaml")["origin"]
    _invoke(["new", "Shield Lab", "--parent", WS, "--under", "radiation-shield"])

    # Without --yes it asks; "n" leaves everything as it was
    head = _remote_subjects(data, 1)
    res = runner.invoke(app, ["delete", WS], input="n\n")
    assert res.exit_code == 1 and "Move project" in res.output
    assert _remote_subjects(data, 1) == head

    res = _invoke(["delete", WS], input="y\n")
    line = res.output.strip().splitlines()[-1]
    assert re.fullmatch(
        rf"Moved {WS} to the bin \(permanently deleted after \d{{4}}-\d{{2}}-\d{{2}}\); "
        r"detached: shield-lab \([0-9a-f]{8}\)",
        line,
    ), line
    assert _remote_subjects(data, 1) == [f"delete({WS}): move to bin; detached shield-lab"]
    files = _remote_files(data, "bin")
    entry = files[-1].split("/")[2]
    assert re.fullmatch(rf"{WS}--\d{{8}}T\d{{6}}Z", entry)
    assert sorted(files) == sorted(
        [
            "bin/ignored-repos.yaml",
            f"bin/projects/{entry}/deleted.yaml",
            f"bin/projects/{entry}/project.yaml",
        ]
    )
    assert _remote_files(data, f"projects/{WS}") == []
    assert "parent" not in _remote_yaml(data, "projects/shield-lab/project.yaml")
    ignored = _remote_yaml(data, "bin/ignored-repos.yaml")["repos"]
    assert [r["github"] for r in ignored] == ["demouser/weather-station"]

    listing = _invoke(["bin"]).output.strip().splitlines()
    assert len(listing) == 1
    assert re.fullmatch(
        rf"project {WS} Weather Station deleted \S+ purge \S+ \(30 days left\)", listing[0]
    ), listing
    hist = _invoke(["history", "--kind", "delete"]).output
    assert f"delete({WS})" in hist
    assert f"delete({WS})" in _invoke(["history", WS, "-n", "3"]).output

    # A deleted id is gone for the other commands
    res = runner.invoke(app, ["set", WS, "radio-tx", "--status", "done"])
    assert res.exit_code == 1

    res = _invoke(["restore", WS])
    assert re.fullmatch(rf"Restored {WS} from the bin \([0-9a-f]{{8}}\)", res.output.strip())
    assert _remote_subjects(data, 1) == [f"restore({WS}): from bin"]
    restored = _remote_yaml(data, f"projects/{WS}/project.yaml")
    assert restored["origin"] == origin_before
    assert _remote_files(data, "bin/projects") == []
    assert _remote_yaml(data, "bin/ignored-repos.yaml")["repos"] == []
    # The detached child stays top-level
    assert "parent" not in _remote_yaml(data, "projects/shield-lab/project.yaml")
    assert _invoke(["bin"]).output.strip() == "The bin is empty."

    # A learning path, then emptying the whole bin
    res = _invoke(["delete", "demo-signal-processing", "--yes"])
    assert res.output.startswith("Moved demo-signal-processing to the bin")
    assert _remote_subjects(data, 1) == ["delete(learning/demo-signal-processing): move to bin"]
    assert any(f.endswith("/topics/aliasing.md") for f in _remote_files(data, "bin/learning"))
    assert "No bin entries past their purge date." in _invoke(["bin", "empty"]).output
    res = runner.invoke(app, ["bin", "empty", "--all"], input="n\n")
    assert res.exit_code == 1
    res = _invoke(["bin", "empty", "--all", "--yes"])
    assert re.fullmatch(r"Purged 1 bin entry \([0-9a-f]{8}\)", res.output.strip())
    assert _remote_subjects(data, 1) == ["purge: empty the bin (1 bin entry)"]
    assert _remote_files(data, "bin/learning") == []


def test_restore_refuses_an_active_id_and_unknown_entries(demo: dict) -> None:
    _invoke(["delete", "demo-old-game", "--yes"])
    _invoke(["new", "Demo Old Game"])
    res = runner.invoke(app, ["restore", "demo-old-game"])
    assert res.exit_code == 1
    assert "an active project with that id exists" in res.output
    res = runner.invoke(app, ["restore", "nothing-here"])
    assert res.exit_code == 1 and "no bin entry 'nothing-here'" in res.output
    res = runner.invoke(app, ["delete", "nothing-here", "--yes"])
    assert res.exit_code == 1 and "no project or learning path" in res.output


def test_today_entries_go_with_a_deleted_project(demo: dict) -> None:
    data = demo["data"]
    assert any(e["id"] == "demo-robot-arm" for e in _remote_yaml(data, "today.yaml")["entries"])
    _invoke(["delete", "demo-robot-arm", "--yes"])
    entries = _remote_yaml(data, "today.yaml")["entries"]
    assert [e["id"] for e in entries] == ["demo-robotics-kinematics"]
    ignored = _remote_yaml(data, "bin/ignored-repos.yaml")["repos"]
    assert [r["github"] for r in ignored] == [
        "demouser/robot-arm-firmware",
        "demouser/robot-arm-planner",
    ]


def test_cli_writes_purge_expired_entries_in_their_own_commit(demo: dict, tmp_path: Path) -> None:
    data, home = demo["data"], demo["home"]
    cfg = load_local_config(home_dir=home)
    cfg.bin_retention_days = 3
    save_local_config(cfg, home_dir=home)

    res = _invoke(["delete", "demo-old-game", "--yes"])
    assert "permanently deleted after" in res.output
    _invoke(["delete", "demo-notes-sync", "--yes"])
    deleted = [f for f in _remote_files(data, "bin/projects") if f.endswith("deleted.yaml")]
    old_game = next(f for f in deleted if "demo-old-game--" in f)
    meta = _remote_yaml(data, old_game)
    assert meta["purge_at"][:10] > meta["deleted_at"][:10]

    # Nothing expired yet: a write makes one commit
    _invoke(["set", WS, "radio-tx", "--notes", "first"])
    assert _remote_subjects(data, 1)[0].startswith(f"update({WS}/radio-tx)")

    _expire_entry(data, tmp_path, str(Path(old_game).parent))
    res = _invoke(["set", WS, "radio-tx", "--notes", "second"])
    assert "purged 1 expired bin entry" in res.output
    subjects = _remote_subjects(data, 2)
    assert subjects[0] == "purge: 1 bin entry past 3 days"
    assert subjects[1].startswith(f"update({WS}/radio-tx)")
    remaining = _remote_files(data, "bin/projects")
    assert not any("demo-old-game--" in f for f in remaining)
    assert any("demo-notes-sync--" in f for f in remaining)


def test_discovery_skips_repos_of_deleted_projects_and_link_takes_them_back(
    demo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, home, ws_repo = demo["data"], demo["home"], demo["ws_repo"]
    ws_root = get_root_commit(ws_repo)
    assert ws_root
    _invoke(["delete", WS, "--yes"])

    # Local discovery registers the one new repo but not the deleted project's
    registered = run_local_discovery(data_repo_dir=data, config=load_local_config(home_dir=home))
    assert registered == ["demo-habit-tracker"]

    # GitHub discovery goes through the same registration: matched by name or root commit
    by_name = DiscoveredRepoCandidate("weather-station", "f" * 40, "DemoUser/Weather-Station")
    by_root = DiscoveredRepoCandidate("ws-copy", ws_root, None)
    fresh = DiscoveredRepoCandidate("brand-new", "e" * 40, "demouser/brand-new")
    assert register_discovered_repos(data, [by_name, by_root, fresh]) == ["brand-new"]

    # `workbench link` attaches the repo by hand and takes it off the ignore list
    monkeypatch.chdir(ws_repo)
    _invoke(["link", "--id", "demo-budget-cli"])
    assert _remote_subjects(data, 1) == [
        "link(demo-budget-cli): add repo weather-station, stop ignoring it in discovery"
    ]
    assert _remote_yaml(data, "bin/ignored-repos.yaml")["repos"] == []
