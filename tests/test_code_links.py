"""Commits linked to the items they built: finding new commits, naming items, storing refs, and
one background update that links a commit end to end."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workbench.agents import code_links, updater
from workbench.agents.code_links import NewCommit
from workbench.cli import app
from workbench.config import load_local_config, save_local_config
from workbench.demo import init_demo_environment
from workbench.gitops import get_head_commit, run_git
from workbench.models import Project
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

WS = "demo-weather-station"


@pytest.mark.parametrize(
    ("subject", "item"),
    [
        ("fix(app): retry lost packets (radio-link)", "radio-link"),
        ("Retry lost packets (radio-link) (#12)", "radio-link"),
        ("Retry lost packets (#12)", None),
        ("fix(radio-link): retry lost packets", None),
        ("Retry lost packets (see Notes)", None),
    ],
)
def test_named_item_is_the_id_in_parentheses_at_the_end(subject: str, item: str | None) -> None:
    assert code_links.named_item(subject) == item


def test_split_named_leaves_commits_of_unknown_items_to_the_agent() -> None:
    commits = [NewCommit("a1", "x (radio)"), NewCommit("b2", "y (ghost)"), NewCommit("c3", "z")]
    named, rest = code_links.split_named(commits, {"radio"})
    assert named == {"a1": "radio"}
    assert [c.sha for c in rest] == ["b2", "c3"]


def _commit(repo: Path, name: str, subject: str) -> str:
    (repo / name).write_text(subject, encoding="utf-8")
    run_git(["add", name], cwd=repo)
    run_git(["commit", "-m", subject], cwd=repo)
    head = get_head_commit(repo, "HEAD")
    assert head
    return head


def test_link_commits_adds_each_once_to_components_and_drops_the_oldest() -> None:
    doc = load_yaml_str_roundtrip(
        """\
schema_version: 1
id: demo
name: Demo
status: active
updated: '2026-10-01'
phases:
  - id: build
    name: Build
    components:
      - id: radio
        name: Radio link
"""
    )
    many = {f"{i:012x}": "radio" for i in range(1, code_links.MAX_REFS + 3)}
    # A phase has no refs, and an item can be gone by the time the update runs
    added = code_links.link_commits(doc, {**many, "f" * 12: "build", "e" * 12: "ghost"})
    assert len(added) == len(many)
    assert code_links.link_commits(doc, {f"{9:012x}": "radio"}) == []
    plain = to_plain_python(doc)
    refs = plain["phases"][0]["components"][0]["refs"]
    assert refs == list(many)[-code_links.MAX_REFS :]
    assert "refs" not in plain["phases"][0]
    Project.model_validate(plain)


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    info = init_demo_environment(tmp_path / "demo")
    home = Path(info["laptop_home"])
    monkeypatch.setenv("HOME", str(home))
    cfg = load_local_config(home_dir=home)
    cfg.privacy_review = "off"
    save_local_config(cfg, home_dir=home)
    return {**info, "home": home, "repo": Path(info["code_dir"]) / "weather-station"}


def test_background_update_links_named_and_picked_commits(
    demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import workbench.cli.agents as cli

    monkeypatch.setattr(cli, "JOB_START_DELAY_SECONDS", 0)
    repo = demo["repo"]
    before = get_head_commit(repo, "HEAD")
    named = _commit(repo, "a.txt", "Raise the transmit power (radio-tx)")
    picked = _commit(repo, "b.txt", "Seal the box")
    assert [c.sha for c in code_links.new_commits(repo, before)] == [named[:12], picked[:12]]
    assert code_links.new_commits(repo, None) == []
    assert code_links.new_commits(repo, "0" * 40) == []  # gone after a rebase

    prompts: list[str] = []

    def fake_agent(_command: str, prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps({"summary": "", "commits": {"A": "sensor-board"}})

    monkeypatch.setattr(updater, "run_agent", fake_agent)
    transcript = tmp_path / "t.jsonl"
    lines = [
        {"type": "user", "message": {"role": "user", "content": "commit it"}},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Committed."}]},
        },
    ]
    transcript.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps(
            {
                "payload": {"transcript_path": str(transcript)},
                "repo_top": str(repo),
                "previous_commit": before,
                "head": picked,
            }
        ),
        encoding="utf-8",
    )
    res = CliRunner().invoke(app, ["auto-update", "--job", str(job)])
    assert res.exit_code == 0, res.output
    asked = prompts[0].split("Rules:")[0]
    assert "A: Seal the box" in asked and "transmit power" not in asked  # only the unnamed one

    data = Path(demo["laptop_data_dir"])
    run_git(["fetch", "origin", "main"], cwd=data)
    text = run_git(["show", f"origin/main:projects/{WS}/project.yaml"], cwd=data).stdout
    project = Project.model_validate(to_plain_python(load_yaml_str_roundtrip(text)))
    refs = {c.id: c.refs for c in project.all_components() if c.refs}
    assert refs["radio-tx"][-1] == named[:12]
    assert refs["sensor-board"][-1] == picked[:12]
