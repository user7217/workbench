"""Quick per-message updates: show --brief/--item, set/add, focus, commit kinds, history filters,
fingerprint-based hook decisions, and the two-skill installer."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
import typer
from typer.testing import CliRunner

from workbench import commitmsg
from workbench.agents.hooks import evaluate_hook_input, mark_repo_seen
from workbench.agents.install import run_install
from workbench.cli import app
from workbench.config import load_local_config, save_local_config
from workbench.demo import init_demo_environment
from workbench.gitops import commit_all, get_head_commit, get_root_commit, run_git
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

runner = CliRunner()
WS = "demo-weather-station"


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Demo environment with HOME pointed at the laptop and the LLM reviewer off."""
    info = init_demo_environment(tmp_path / "demo")
    home = Path(info["laptop_home"])
    monkeypatch.setenv("HOME", str(home))
    cfg = load_local_config(home_dir=home)
    cfg.privacy_review = "off"
    save_local_config(cfg, home_dir=home)
    info["home"] = home
    info["data"] = Path(info["laptop_data_dir"])
    info["ws_repo"] = Path(info["code_dir"]) / "weather-station"
    return info


def _remote_subjects(data: Path, n: int = 1) -> list[str]:
    run_git(["fetch", "origin", "main"], cwd=data)
    out = run_git(["log", f"-n{n}", "--format=%s", "origin/main"], cwd=data).stdout
    return out.splitlines()


def _remote_sha(data: Path) -> str:
    run_git(["fetch", "origin", "main"], cwd=data)
    return run_git(["rev-parse", "origin/main"], cwd=data).stdout.strip()


def _remote_project(data: Path, project_id: str) -> dict:
    run_git(["fetch", "origin", "main"], cwd=data)
    text = run_git(["show", f"origin/main:projects/{project_id}/project.yaml"], cwd=data).stdout
    return to_plain_python(load_yaml_str_roundtrip(text))


def _find(nodes: list[dict], item_id: str) -> dict | None:
    for node in nodes:
        if node["id"] == item_id:
            return node
        found = _find(node.get("components") or [], item_id)
        if found is not None:
            return found
    return None


def _invoke(args: list[str]):
    res = runner.invoke(app, args)
    assert res.exit_code == 0, res.output
    return res


# ---------------------------------------------------------------------------
# show --brief / --item
# ---------------------------------------------------------------------------


def test_show_brief_item_and_child_projects(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(demo["ws_repo"])

    # Plain show is unchanged: the whole file
    full = _invoke(["show"]).output
    assert full == (demo["data"] / "projects" / WS / "project.yaml").read_text(encoding="utf-8")

    brief = _invoke(["show", "--brief"]).output.splitlines()
    assert brief[0] == f"[project] {WS}  active  Weather Station"
    assert "  enclosure  not_started  Weatherproof Enclosure" in brief
    assert "    radiation-shield  not_started  Radiation shield" in brief
    assert all(len(line.split("  ")) >= 3 for line in brief)

    item = _invoke(["show", "--id", WS, "--item", "enclosure"]).output
    node = to_plain_python(load_yaml_str_roundtrip(item))
    assert node["id"] == "enclosure"
    assert [c["id"] for c in node["components"]] == ["radiation-shield", "mast-clamp"]

    sub = _invoke(["show", "--id", WS, "--item", "enclosure", "--brief"]).output.splitlines()
    assert sub == [
        "enclosure  not_started  Weatherproof Enclosure",
        "  radiation-shield  not_started  Radiation shield",
        "  mast-clamp  not_started  Stainless mast mount",
    ]

    missing = runner.invoke(app, ["show", "--id", WS, "--item", "nope"])
    assert missing.exit_code == 1
    assert "not found" in missing.output

    # A child project is listed under the item it sits under
    _invoke(["new", "Shield Lab", "--parent", WS, "--under", "radiation-shield"])
    brief = _invoke(["show", "--id", WS, "--brief"]).output.splitlines()
    idx = brief.index("    radiation-shield  not_started  Radiation shield")
    assert brief[idx + 1] == "      [project] shield-lab  active  Shield Lab"


# ---------------------------------------------------------------------------
# set / add / focus
# ---------------------------------------------------------------------------


def test_set_updates_one_item_on_quick_path(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    data, home, ws_repo = demo["data"], demo["home"], demo["ws_repo"]
    # The LLM reviewer would fail every push; set/add skip it (deterministic checks still run).
    cfg = load_local_config(home_dir=home)
    cfg.privacy_review = "required"
    cfg.reviewer_command = "false"
    save_local_config(cfg, home_dir=home)
    monkeypatch.chdir(ws_repo)

    t0 = time.perf_counter()
    res = _invoke(
        [
            "set",
            WS,
            "radio-tx",
            "--status",
            "done",
            "--notes",
            "Range test passed; next: duty cycle",
        ]
    )
    elapsed = time.perf_counter() - t0
    sha = _remote_sha(data)
    assert res.output.strip() == f"Updated {WS}/radio-tx: status done, notes ({sha[:8]})"
    assert elapsed < 10
    comp = _find(_remote_project(data, WS)["phases"][1]["components"], "radio-tx")
    assert (comp["status"], comp["notes"]) == ("done", "Range test passed; next: duty cycle")
    assert _remote_subjects(data) == [f"update({WS}/radio-tx): status done, notes"]

    # Focus and the hook's seen state are recorded: the hook does not prompt right after
    assert _invoke(["focus"]).output.strip() == f"Focus: {WS}/radio-tx"
    payload = json.dumps({"session_id": "s-set", "cwd": str(ws_repo), "stop_hook_active": False})
    assert evaluate_hook_input(payload, home_dir=home) is None

    # Phase status + name; empty string clears an optional field
    _invoke(["set", WS, "enclosure", "--status", "in_progress", "--name", "Enclosure"])
    _invoke(["set", WS, "radio-tx", "--notes", ""])
    proj = _remote_project(data, WS)
    assert (proj["phases"][2]["status"], proj["phases"][2]["name"]) == ("in_progress", "Enclosure")
    assert "notes" not in _find(proj["phases"][1]["components"], "radio-tx")
    assert _remote_subjects(data) == [f"update({WS}/radio-tx): clear notes"]

    # A no-op pushes nothing
    head = _remote_sha(data)
    res = _invoke(["set", WS, "radio-tx", "--status", "done"])
    assert res.output.startswith(f"Unchanged {WS}/radio-tx")
    assert _remote_sha(data) == head

    # Rejections push nothing and leave no worktree behind
    for args in (
        ["set", WS, "radio-tx"],
        ["set", WS, "radio-tx", "--status", "finished"],
        ["set", WS, "nope", "--status", "done"],
        ["set", "no-such-project", "radio-tx", "--status", "done"],
        ["set", WS, "radio-tx", "--name", ""],
        ["set", WS, "radio-tx", "--summary", "key AKIAIOSFODNN7EXAMPLE"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 1, (args, res.output)
    assert _remote_sha(data) == head
    work = home / ".workbench" / "work"
    assert not work.exists() or not any(work.iterdir())


def test_add_component_and_new_phase(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    data, ws_repo = demo["data"], demo["ws_repo"]
    monkeypatch.chdir(ws_repo)

    # Under a component (creates its nested components list)
    res = _invoke(
        [
            "add",
            WS,
            "--under",
            "radio-tx",
            "--name",
            "Fix Float timeout",
            "--summary",
            "rtk_sim never drops to Float",
            "--notes",
            "Needs a sim hook",
        ]
    )
    sha = _remote_sha(data)
    assert res.output.strip() == f"Added {WS}/fix-float-timeout under radio-tx ({sha[:8]})"
    radio = _find(_remote_project(data, WS)["phases"][1]["components"], "radio-tx")
    assert radio["components"] == [
        {
            "id": "fix-float-timeout",
            "name": "Fix Float timeout",
            "status": "not_started",
            "summary": "rtk_sim never drops to Float",
            "notes": "Needs a sim hook",
        }
    ]
    assert _remote_subjects(data) == [f"update({WS}/radio-tx): add fix-float-timeout"]
    assert _invoke(["focus"]).output.strip() == f"Focus: {WS}/radio-tx"

    # Same name again gets a -2 suffix; an explicit id that is taken is refused
    res = _invoke(
        [
            "add",
            WS,
            "--under",
            "enclosure",
            "--name",
            "Fix Float timeout",
            "--status",
            "in_progress",
        ]
    )
    assert f"{WS}/fix-float-timeout-2 under enclosure" in res.output
    dup = runner.invoke(app, ["add", WS, "--under", "enclosure", "--name", "X", "--id", "radio-tx"])
    assert dup.exit_code == 1 and "already used" in dup.output
    missing = runner.invoke(app, ["add", WS, "--under", "nope", "--name", "X"])
    assert missing.exit_code == 1 and "not found" in missing.output

    # No --under: a new phase
    res = _invoke(["add", WS, "--name", "Field deployment"])
    assert f"Added {WS}/field-deployment as a new phase" in res.output
    assert _remote_project(data, WS)["phases"][-1]["id"] == "field-deployment"
    assert _remote_subjects(data) == [f"update({WS}): add phase field-deployment"]
    assert _invoke(["focus"]).output.strip() == f"Focus: {WS}/field-deployment"


def test_depends_on_on_add_and_set(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quick commands can link items: --depends-on on add and set, with checks."""
    data, ws_repo = demo["data"], demo["ws_repo"]
    monkeypatch.chdir(ws_repo)

    _invoke(
        [
            "add",
            WS,
            "--under",
            "radio-tx",
            "--name",
            "Range test",
            "--depends-on",
            "sensor-board, i2c-driver",
        ]
    )
    node = _find(_remote_project(data, WS)["phases"][1]["components"], "range-test")
    assert node["depends_on"] == ["sensor-board", "i2c-driver"]

    res = _invoke(["set", WS, "range-test", "--depends-on", "sensor-board"])
    assert "depends_on" in res.output
    assert _find(_remote_project(data, WS)["phases"][1]["components"], "range-test")[
        "depends_on"
    ] == ["sensor-board"]
    assert _remote_subjects(data) == [f"update({WS}/range-test): depends_on"]

    _invoke(["set", WS, "range-test", "--depends-on", ""])
    assert "depends_on" not in _find(
        _remote_project(data, WS)["phases"][1]["components"], "range-test"
    )
    assert _remote_subjects(data) == [f"update({WS}/range-test): clear depends_on"]

    head = _remote_sha(data)
    for args, expected in (
        (["set", WS, "range-test", "--depends-on", "no-such-item"], "not a component"),
        (["set", WS, "range-test", "--depends-on", "range-test"], "itself"),
        (["set", WS, "enclosure", "--depends-on", "sensor-board"], "only be set on components"),
    ):
        bad = runner.invoke(app, args)
        assert bad.exit_code == 1 and expected in bad.output, bad.output
    assert _remote_sha(data) == head  # nothing pushed


def test_focus_command(demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert "Not in a git repository" in _invoke(["focus"]).output
    assert "nothing set" in _invoke(["focus", "--set", WS]).output

    monkeypatch.chdir(demo["ws_repo"])
    assert _invoke(["focus"]).output.strip() == "No focus set for this repo."
    assert (
        _invoke(["focus", "--set", f"{WS}/enclosure"]).output.strip()
        == f"Focus set to {WS}/enclosure"
    )
    assert _invoke(["focus"]).output.strip() == f"Focus: {WS}/enclosure"
    assert runner.invoke(app, ["focus", "--set", "Bad Id"]).exit_code == 1
    assert runner.invoke(app, ["focus", "--set", "a/b/c"]).exit_code == 1
    assert runner.invoke(app, ["focus", "--set", WS, "--clear"]).exit_code == 1
    assert _invoke(["focus", "--clear"]).output.strip() == "Focus cleared."
    assert _invoke(["focus"]).output.strip() == "No focus set for this repo."


# ---------------------------------------------------------------------------
# Learning paths: the same set / add / show, at any depth
# ---------------------------------------------------------------------------

RK = "demo-robotics-kinematics"


def _remote_learning(data: Path, path_id: str) -> dict:
    run_git(["fetch", "origin", "main"], cwd=data)
    text = run_git(["show", f"origin/main:learning/{path_id}/path.yaml"], cwd=data).stdout
    return to_plain_python(load_yaml_str_roundtrip(text))


def _find_sub(nodes: list[dict], item_id: str) -> dict | None:
    for node in nodes:
        if node["id"] == item_id:
            return node
        found = _find_sub(node.get("subtopics") or [], item_id)
        if found is not None:
            return found
    return None


def test_show_learning_path_brief_and_item(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(demo["ws_repo"])
    full = _invoke(["show", "--id", RK]).output
    assert full == (demo["data"] / "learning" / RK / "path.yaml").read_text(encoding="utf-8")

    brief = _invoke(["show", "--id", RK, "--brief"]).output.splitlines()
    assert brief[0] == f"[learning] {RK}  active  Modern Robotics & Rigid-Body Kinematics"
    assert "  poe-kinematics  in_progress  Product of Exponentials Formula" in brief
    i = brief.index("    body-jacobian  in_progress  Space & Body Manipulator Jacobians")
    assert brief[i + 1 : i + 4] == [
        "      adjoint-map  done  Adjoint Map Between Frames",
        "      manipulability  in_progress  Manipulability Ellipsoids",
        "      singularities  not_started  Kinematic Singularities",
    ]

    sub = _invoke(["show", "--id", RK, "--item", "body-jacobian", "--brief"]).output.splitlines()
    assert sub[0] == "body-jacobian  in_progress  Space & Body Manipulator Jacobians"
    assert sub[1] == "  adjoint-map  done  Adjoint Map Between Frames"

    node = to_plain_python(
        load_yaml_str_roundtrip(_invoke(["show", "--id", RK, "--item", "singularities"]).output)
    )
    assert (node["id"], node["depends_on"]) == ("singularities", ["manipulability"])

    missing = runner.invoke(app, ["show", "--id", RK, "--item", "nope"])
    assert missing.exit_code == 1 and f"not found in learning path '{RK}'" in missing.output
    unknown = _invoke(["show", "--id", "no-such-thing"]).output
    assert "no project or learning path 'no-such-thing'" in unknown


def test_set_and_add_on_a_learning_path_at_any_depth(
    demo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = demo["data"]
    monkeypatch.chdir(demo["ws_repo"])

    res = _invoke(["set", RK, "manipulability", "--status", "done", "--notes", "SVD clicked"])
    sha = _remote_sha(data)
    assert res.output.strip() == f"Updated {RK}/manipulability: status done, notes ({sha[:8]})"
    assert _remote_subjects(data) == [f"update(learning/{RK}/manipulability): status done, notes"]
    assert _invoke(["focus"]).output.strip() == f"Focus: {RK}/manipulability"

    # Finishing the last open part rolls up through every ancestor
    res = _invoke(["set", RK, "singularities", "--status", "done"])
    assert res.output.startswith(
        f"Updated {RK}/singularities: status done; body-jacobian done, poe-kinematics done ("
    )
    path = _remote_learning(data, RK)
    poe = next(t for t in path["topics"] if t["id"] == "poe-kinematics")
    assert poe["status"] == "done"
    assert _find_sub(path["topics"], "manipulability")["notes"] == "SVD clicked"

    # Add three levels down, with a dependency; the open part reopens its parents
    res = _invoke(
        [
            "add",
            RK,
            "--under",
            "singularities",
            "--name",
            "Rank loss",
            "--summary",
            "When J drops rank",
            "--depends-on",
            "adjoint-map",
        ]
    )
    sha = _remote_sha(data)
    # (stderr warns that the reopened parents' statuses moved backwards)
    assert res.stdout.strip() == f"Added {RK}/rank-loss under singularities ({sha[:8]})"
    assert _remote_subjects(data) == [f"update(learning/{RK}/singularities): add rank-loss"]
    path = _remote_learning(data, RK)
    assert _find_sub(path["topics"], "singularities")["subtopics"] == [
        {
            "id": "rank-loss",
            "name": "Rank loss",
            "status": "not_started",
            "summary": "When J drops rank",
            "depends_on": ["adjoint-map"],
        }
    ]
    assert _find_sub(path["topics"], "body-jacobian")["status"] == "in_progress"
    assert _invoke(["focus"]).output.strip() == f"Focus: {RK}/singularities"

    # depends_on replaced and cleared; text fields at depth
    _invoke(["set", RK, "rank-loss", "--depends-on", "manipulability", "--name", "Rank deficiency"])
    node = _find_sub(_remote_learning(data, RK)["topics"], "rank-loss")
    assert (node["name"], node["depends_on"]) == ("Rank deficiency", ["manipulability"])
    _invoke(["set", RK, "rank-loss", "--depends-on", ""])
    assert "depends_on" not in _find_sub(_remote_learning(data, RK)["topics"], "rank-loss")
    assert _remote_subjects(data) == [f"update(learning/{RK}/rank-loss): clear depends_on"]

    # No --under: a new topic
    res = _invoke(["add", RK, "--name", "Dynamics", "--status", "in_progress"])
    assert f"Added {RK}/dynamics as a new topic" in res.output
    assert _remote_learning(data, RK)["topics"][-1]["id"] == "dynamics"
    assert _remote_subjects(data) == [f"update(learning/{RK}): add topic dynamics"]

    head = _remote_sha(data)
    for args, expected in (
        (["set", RK, "rank-loss", "--status", "parked"], "no parked"),
        (["add", RK, "--under", "dynamics", "--name", "X", "--status", "parked"], "no parked"),
        (["set", RK, "poe-kinematics", "--depends-on", "space-poe"], "only be set on subtopics"),
        (["set", RK, "rank-loss", "--depends-on", "rank-loss"], "itself"),
        (["set", RK, "rank-loss", "--depends-on", "nope"], f"workbench show --id {RK} --brief"),
        (["set", RK, "nope", "--status", "done"], f"workbench show --id {RK} --brief"),
        (["add", RK, "--under", "nope", "--name", "X"], "not found in learning path"),
        (["add", RK, "--under", "dynamics", "--name", "X", "--id", "space-poe"], "already used"),
        (["set", "no-such-thing", "x", "--status", "done"], "no project or learning path"),
    ):
        bad = runner.invoke(app, args)
        assert bad.exit_code == 1 and expected in bad.output, (args, bad.output)
    assert _remote_sha(data) == head  # nothing pushed
    work = demo["home"] / ".workbench" / "work"
    assert not work.exists() or not any(work.iterdir())


def test_an_id_used_by_a_project_and_a_learning_path_is_refused(tmp_path: Path) -> None:
    from workbench.cli._common import entity_file

    (tmp_path / "projects" / "x").mkdir(parents=True)
    (tmp_path / "projects" / "x" / "project.yaml").write_text("id: x\n", encoding="utf-8")
    assert entity_file(tmp_path, "x") == ("project", tmp_path / "projects" / "x" / "project.yaml")
    (tmp_path / "learning" / "x").mkdir(parents=True)
    (tmp_path / "learning" / "x" / "path.yaml").write_text("id: x\n", encoding="utf-8")
    with pytest.raises(typer.Exit):
        entity_file(tmp_path, "x")
    assert entity_file(tmp_path, "y") is None


def test_new_refuses_an_id_the_other_kind_already_uses(
    demo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(demo["ws_repo"])
    head = _remote_sha(demo["data"])
    res = runner.invoke(app, ["new", "Demo Robotics Kinematics"])
    assert res.exit_code == 1 and "learning path with id" in res.output
    res = runner.invoke(app, ["new", "Demo Weather Station", "--learning"])
    assert res.exit_code == 1 and "project with id" in res.output
    assert _remote_sha(demo["data"]) == head


# ---------------------------------------------------------------------------
# Commit messages and history filters
# ---------------------------------------------------------------------------


def test_commitmsg_helpers() -> None:
    assert commitmsg.build_message("update", "status done", "p/i") == "update(p/i): status done"
    assert (
        commitmsg.build_message("archive", "2 empty\nproject(s)") == "archive: 2 empty project(s)"
    )
    with pytest.raises(ValueError):
        commitmsg.build_message("nope", "x")
    parsed = commitmsg.parse_message("edit(learning/dsp/aliasing): status done")
    assert parsed == commitmsg.ParsedMessage("edit", "learning/dsp/aliasing", "status done")
    assert commitmsg.parse_message("archive: 3 empty project(s)").scope is None
    assert commitmsg.parse_message("Mark x done via dashboard") is None
    assert commitmsg.parse_message("fix(p): not a workbench kind") is None
    assert commitmsg.scope_for_paths(["projects/a/project.yaml"]) == "a"
    assert (
        commitmsg.scope_for_paths(["learning/l/path.yaml", "learning/l/topics/t.md"])
        == "learning/l"
    )
    assert commitmsg.scope_for_paths(["projects/a/project.yaml", "projects/b/project.yaml"]) is None
    assert commitmsg.review_message("Record session", "a") == "review(a): Record session"
    assert commitmsg.review_message("Record session", None) == "review: Record session"
    assert commitmsg.review_message("update(a/b): status done", "a") == "update(a/b): status done"
    assert commitmsg.scope_matches("p/item", "p") and commitmsg.scope_matches("p", "p")
    assert not commitmsg.scope_matches("p-2/item", "p")
    assert not commitmsg.scope_matches(None, "p")


def test_commit_kinds_and_history_filters(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    data, ws_repo = demo["data"], demo["ws_repo"]
    monkeypatch.chdir(ws_repo)

    _invoke(["new", "Lab Notebook"])
    assert _remote_subjects(data) == ["create(lab-notebook): new project Lab Notebook"]
    _invoke(["new", "Kalman Filters", "--learning"])
    assert _remote_subjects(data) == [
        "create(learning/kalman-filters): new learning path Kalman Filters"
    ]
    _invoke(["set", WS, "radio-tx", "--status", "done"])

    # push: free text gets review(<project>); a message with a known kind is kept
    wt_file = Path(_invoke(["begin"]).output.strip())
    wt_file.write_text(
        wt_file.read_text(encoding="utf-8").replace("Weather Station", "Weather Station Mk2", 1),
        encoding="utf-8",
    )
    _invoke(["push", str(wt_file), "-m", "Reconcile after radio work"])
    assert _remote_subjects(data) == [f"review({WS}): Reconcile after radio work"]

    _invoke(["attach", "--id", "demo-budget-cli", "--parent", WS, "--under", "enclosure"])
    assert _remote_subjects(data) == [f"attach(demo-budget-cli): under {WS}/enclosure"]
    _invoke(["detach", "--id", "demo-budget-cli"])
    assert _remote_subjects(data) == [f"detach(demo-budget-cli): from {WS}"]

    # undo reverts and keeps the reverted commit's scope
    detach_sha = _remote_sha(data)
    _invoke(["undo", detach_sha])
    assert _remote_subjects(data) == [
        f"undo(demo-budget-cli): revert {detach_sha[:8]} (detach(demo-budget-cli): from {WS})"
    ]

    def history(*args: str) -> list[str]:
        return [line.split(" ", 1)[1] for line in _invoke(["history", *args]).output.splitlines()]

    assert history("--kind", "update") == [f"update({WS}/radio-tx): status done"]
    assert history("--kind", "create,review") == [
        f"review({WS}): Reconcile after radio work",
        "create(learning/kalman-filters): new learning path Kalman Filters",
        "create(lab-notebook): new project Lab Notebook",
    ]
    assert history("--project", WS) == [
        f"review({WS}): Reconcile after radio work",
        f"update({WS}/radio-tx): status done",
    ]
    assert history("--project", f"{WS}/radio-tx") == [f"update({WS}/radio-tx): status done"]
    assert history("--project", "learning/kalman-filters") == [
        "create(learning/kalman-filters): new learning path Kalman Filters"
    ]
    assert history("--project", "demo-budget-cli", "-n", "2") == [
        f"undo(demo-budget-cli): revert {detach_sha[:8]} (detach(demo-budget-cli): from {WS})",
        f"detach(demo-budget-cli): from {WS}",
    ]
    # Unfiltered history keeps the old --oneline output, legacy messages included
    assert "Seed initial demo Workbench metadata" in _invoke(["history", "-n", "50"]).output
    bad = runner.invoke(app, ["history", "--kind", "bogus"])
    assert bad.exit_code == 1 and "unknown kind" in bad.output


# ---------------------------------------------------------------------------
# Hook decisions
# ---------------------------------------------------------------------------


def test_hook_decisions_review_update_no_loop_and_speed(
    demo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, ws_repo = demo["home"], demo["ws_repo"]
    payload = json.dumps({"session_id": "s-1", "cwd": str(ws_repo), "stop_hook_active": False})
    timings: list[float] = []

    def stop() -> dict | None:
        t0 = time.perf_counter()
        out = evaluate_hook_input(payload, home_dir=home)
        timings.append(time.perf_counter() - t0)
        return json.loads(out) if out else None

    # Never seen -> review
    out = stop()
    assert out and out["decision"] == "block" and "workbench-review skill" in out["reason"]
    assert stop() is None  # ignored prompt: same state, no loop

    # Seen and nothing changed -> allow
    assert mark_repo_seen(ws_repo, home_dir=home)
    assert stop() is None

    # A file edit -> update reason with the focus hint
    monkeypatch.chdir(ws_repo)
    _invoke(["focus", "--set", f"{WS}/radio-tx"])
    (ws_repo / "README.md").write_text("changed\n", encoding="utf-8")
    out = stop()
    assert out is not None
    assert out["reason"] == (
        "Before finishing, run the workbench-update skill: record what this message changed "
        f"in Workbench (focus: {WS}/radio-tx), or run `workbench hook-check --mark-seen` if "
        "nothing worth recording changed."
    )
    assert stop() is None  # agent ignores it: not prompted again for the same state

    # The state changes again (untracked file, then an edit to it) -> prompted again each time
    (ws_repo / "notes.txt").write_text("a\n", encoding="utf-8")
    assert "workbench-update" in stop()["reason"]
    (ws_repo / "notes.txt").write_text("ab\n", encoding="utf-8")
    assert "workbench-update" in stop()["reason"]

    # hook-check --mark-seen -> allow
    _invoke(["hook-check", "--mark-seen"])
    assert stop() is None

    # A new commit -> review (with focus hint), once
    commit_all(ws_repo, "Telemetry work")
    out = stop()
    assert out["reason"] == (
        "Before finishing, run the workbench-review skill: a new commit landed, so reconcile "
        f"this project's Workbench entry (focus: {WS}/radio-tx)."
    )
    assert stop() is None
    assert max(timings) < 1.0, timings


def test_hook_upgrade_from_state_without_fingerprints(demo: dict) -> None:
    """Old state.json (last_seen_commit only): no prompt right after upgrade, even on a dirty tree."""
    home, ws_repo = demo["home"], demo["ws_repo"]
    root, head = get_root_commit(ws_repo), get_head_commit(ws_repo)
    (ws_repo / "README.md").write_text("dirty before upgrade\n", encoding="utf-8")
    state_path = home / ".workbench" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "repos": {root: {"last_seen_commit": head, "updated_at": 1.0}},
                "sessions": {
                    "old": {"prompted_at": time.time(), "prompted_head": head, "root_commit": root}
                },
            }
        ),
        encoding="utf-8",
    )

    def stop(sid: str) -> str | None:
        return evaluate_hook_input(
            json.dumps({"session_id": sid, "cwd": str(ws_repo), "stop_hook_active": False}),
            home_dir=home,
        )

    assert stop("new") is None
    assert json.loads(state_path.read_text())["repos"][root]["last_seen_fingerprint"].startswith(
        head
    )
    (ws_repo / "README.md").write_text("edited after upgrade\n", encoding="utf-8")
    assert "workbench-update" in json.loads(stop("new"))["reason"]
    # An old session entry (prompted_head only) at a different state is prompted normally
    assert stop("old") is not None


# ---------------------------------------------------------------------------
# Installer
# ---------------------------------------------------------------------------


def test_installer_installs_both_skills_and_removes_only_our_old_ones(tmp_path: Path) -> None:
    home = tmp_path / "home"
    skills = home / ".claude" / "skills"
    commands = home / ".gemini" / "commands"
    (skills / "workbench").mkdir(parents=True)
    (skills / "workbench" / "SKILL.md").write_text(
        "---\nname: workbench\ndescription: old\n---\nbody\n", encoding="utf-8"
    )
    commands.mkdir(parents=True)
    (commands / "workbench.toml").write_text(
        'description = "Record this session\'s work and remaining tasks in Workbench"\n\nprompt = "x"\n',
        encoding="utf-8",
    )
    run_install(home, claude=True, gemini=True)

    repo_root = Path(__file__).resolve().parent.parent
    for name in ("workbench-update", "workbench-review"):
        installed = skills / name / "SKILL.md"
        assert (
            installed.read_text()
            == (
                repo_root / "src" / "workbench" / "agents" / "assets" / "claude" / name / "SKILL.md"
            ).read_text()
        )
        assert (commands / f"{name}.toml").read_text() == (
            repo_root
            / "src"
            / "workbench"
            / "agents"
            / "assets"
            / "gemini"
            / "commands"
            / f"{name}.toml"
        ).read_text()
    assert not (skills / "workbench").exists()
    assert not (commands / "workbench.toml").exists()

    # A user's own skill/command with the same names is never touched
    home2 = tmp_path / "home2"
    own_skill = home2 / ".claude" / "skills" / "workbench" / "SKILL.md"
    own_skill.parent.mkdir(parents=True)
    own_skill.write_text("---\nname: my-workbench\n---\nmine\n", encoding="utf-8")
    own_cmd = home2 / ".gemini" / "commands" / "workbench.toml"
    own_cmd.parent.mkdir(parents=True)
    own_cmd.write_text('description = "My own thing"\nprompt = "y"\n', encoding="utf-8")
    run_install(home2, claude=True, gemini=True)
    assert own_skill.read_text() == "---\nname: my-workbench\n---\nmine\n"
    assert own_cmd.exists()

    # Our old skill next to other files: SKILL.md goes, the folder (with the user's file) stays
    home3 = tmp_path / "home3"
    old = home3 / ".claude" / "skills" / "workbench"
    old.mkdir(parents=True)
    (old / "SKILL.md").write_text("---\nname: workbench\n---\n", encoding="utf-8")
    (old / "extra.md").write_text("keep", encoding="utf-8")
    run_install(home3, claude=True)
    assert not (old / "SKILL.md").exists() and (old / "extra.md").exists()


def test_undo_is_refused_when_it_would_break_the_data(
    demo: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = demo["data"]
    monkeypatch.chdir(demo["ws_repo"])
    _invoke(["add", WS, "--under", "enclosure", "--name", "Vent"])
    added = _remote_sha(data)
    _invoke(["set", WS, "mast-clamp", "--depends-on", "vent"])
    before = _remote_sha(data)

    res = runner.invoke(app, ["undo", added])
    assert res.exit_code != 0
    assert "vent" in res.output
    assert _remote_sha(data) == before
    assert not list((demo["home"] / ".workbench" / "work").glob("undo-*"))

    # Once nothing needs it any more, the same undo works and says nothing about dates
    _invoke(["undo", before])
    assert "edited by agent" not in _invoke(["undo", added]).output
    assert _find(_remote_project(data, WS)["phases"], "vent") is None


class _Server(BaseHTTPRequestHandler):
    calls: ClassVar[list[tuple[str, str | None]]] = []

    def do_POST(self) -> None:
        self.calls.append((self.path, self.headers.get("X-Workbench")))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


def test_the_server_is_told_after_a_push(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(demo["ws_repo"])
    server = HTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cfg = load_local_config(home_dir=demo["home"])
    cfg.server_url = f"http://127.0.0.1:{server.server_port}/"
    save_local_config(cfg, home_dir=demo["home"])
    _invoke(["set", WS, "radio-tx", "--status", "done"])
    assert _Server.calls == [("/api/sync", "1")]
    server.shutdown()
    server.server_close()

    # A server that is off is no problem
    _invoke(["set", WS, "radio-tx", "--status", "in_progress"])
    assert len(_Server.calls) == 1
