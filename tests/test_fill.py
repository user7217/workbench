"""Filling cards from repos: what is read, how a reply becomes items, `workbench fill`, the daily
scan, and the AI settings (`workbench ai`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workbench.agents import card_filler, repo_facts, updater
from workbench.cli import app
from workbench.config import (
    DEFAULT_UPDATER_COMMAND,
    WorkbenchLocalConfig,
    is_ai_excluded,
    load_local_config,
    save_local_config,
)
from workbench.demo import init_demo_environment
from workbench.gitops import init_repo, run_git
from workbench.models import Project
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

BLANK = "demo-notes-sync"
FILLED = "demo-weather-station"
runner = CliRunner()


def _reply(**over: object) -> str:
    card = {
        "description": "Syncs notes between machines.",
        "areas": [
            {
                "name": "Sync engine",
                "summary": "Moves notes",
                "parts": [
                    {"name": "File watcher", "status": "done", "summary": "", "evidence": "README"},
                    {"name": "Conflict merge", "status": "not_started", "evidence": "TODO.md"},
                ],
            }
        ],
    }
    return json.dumps({**card, **over})


# ---------------------------------------------------------------------------
# Reading a repo
# ---------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "robot"
    init_repo(path)
    files = {
        "README.md": "# Robot\nFollows a line.\npassword: hunter2hunter2\nMail me@corp.example.org\n",
        "docs/ROADMAP.md": "- [ ] Climb stairs\n",
        "src/drive.py": "x = 1  # TODO: brake on slopes\n",
        "node_modules/a/index.js": "// TODO: not ours\n",
        "photo.png": "x",
        "exports/jane.doe@corp.example.org.txt": "x",
    }
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text, encoding="utf-8")
    run_git(["add", "-A"], cwd=path)
    run_git(["commit", "-m", "Drive forward"], cwd=path)
    return path


def test_facts_hold_what_the_repo_says_but_nothing_private(repo: Path) -> None:
    facts = repo_facts.collect(repo, "robot", read_todos=True) or ""
    for expected in ("Follows a line.", "Climb stairs", "Drive forward", "brake on slopes"):
        assert expected in facts
    for unwanted in ("hunter2", "corp.example.org", "node_modules", "photo.png"):
        assert unwanted not in facts
    assert "brake on slopes" not in (repo_facts.collect(repo, "robot", read_todos=False) or "")


def test_facts_come_from_a_temporary_clone_when_the_repo_is_not_here(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repo_facts, "github_url", lambda _slug, _data: f"file://{repo}")
    repos = [{"name": "robot", "github": "me/robot", "root_commit": "0" * 40}]
    cfg = WorkbenchLocalConfig()
    assert "Climb stairs" in (repo_facts.facts_for(repos, {}, cfg) or "")
    monkeypatch.setattr(repo_facts, "github_url", lambda _slug, _data: f"file://{repo}-gone")
    assert repo_facts.facts_for(repos, {}, cfg) is None
    assert repo_facts.facts_for([{"name": "x", "root_commit": "0" * 40}], {}, cfg) is None


def test_clones_use_the_same_way_in_as_the_data_repo() -> None:
    assert repo_facts.github_url("me/x", "git@github.com:me/data.git") == "git@github.com:me/x.git"
    https = repo_facts.github_url("me/x", "https://github.com/me/data")
    assert https == "https://github.com/me/x.git"


# ---------------------------------------------------------------------------
# The reply
# ---------------------------------------------------------------------------


def _blank_doc() -> object:
    return load_yaml_str_roundtrip(
        "schema_version: 1\nid: notes\nname: Notes\ndescription: ''\nstatus: active\n"
        "updated: '2026-12-01'\nuses_phases: true\nphases: []\ntopics: []\n"
    )


def test_a_blank_card_gets_areas_parts_and_a_reminder_to_check() -> None:
    doc = _blank_doc()
    card = card_filler.parse_reply(f"```json\n{_reply()}\n```")
    assert card_filler.apply_card(doc, "notes", card, "2026-12-24") == 3
    project = Project.model_validate(to_plain_python(doc))
    assert project.description == "Syncs notes between machines."
    assert not project.uses_phases and project.topics[0].status == "in_progress"
    assert [(c.id, c.status) for c in project.all_components()] == [
        ("file-watcher", "done"),
        ("conflict-merge", "not_started"),
    ]
    assert [s.name for s in project.suggestions] == [card_filler.CHECK_NAME]


def test_unusable_entries_are_left_out_and_bad_replies_refused() -> None:
    areas = [
        {"name": "Empty", "parts": []},
        "not an area",
        {
            "name": "Tools",
            "parts": [
                {"name": "Backup", "status": "finished"},
                {"name": "Log", "status": "done", "summary": "Writes /Users/me/x.log"},
                {"status": "done"},
            ],
        },
    ]
    card = card_filler.parse_reply(_reply(areas=areas, description="Lives in ~/notes/app"))
    assert card.description == "" and len(card.skipped) == 2
    assert [(a.name, [p["name"] for p in a.parts]) for a in card.areas] == [("Tools", ["Backup"])]
    assert card.areas[0].parts[0]["status"] == "in_progress"  # not a status Workbench knows
    for bad in ("sorry", "{broken}", '{"areas": "x"}', "[]", "null", '"text"', "[1, 2]", "{}"):
        with pytest.raises(updater.UpdaterError):
            card_filler.parse_reply(bad)


def test_only_what_is_missing_is_kept_for_a_card_with_items() -> None:
    doc = _blank_doc()
    card_filler.apply_card(doc, "notes", card_filler.parse_reply(_reply()), "2026-12-24")
    again = card_filler.only_missing(doc, card_filler.parse_reply(_reply(description="Other")))
    assert again.description == "" and again.areas == []
    assert "- File watcher" in card_filler.build_prompt(doc, "facts")


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """A demo laptop whose AI is a fake: `prompts` holds what it was asked, `reply` its answer."""
    info = init_demo_environment(tmp_path / "demo")
    monkeypatch.setenv("HOME", info["laptop_home"])
    env = {**info, "prompts": [], "reply": _reply()}

    def fake_agent(_command: str, prompt: str) -> str:
        env["prompts"].append(prompt)
        if isinstance(env["reply"], Exception):
            raise env["reply"]
        return env["reply"]

    monkeypatch.setattr(updater, "run_agent", fake_agent)
    monkeypatch.setattr(updater, "command_available", lambda *_: True)
    return env


def _config(**changes: object) -> None:
    cfg = load_local_config()
    for key, value in changes.items():
        setattr(cfg, key, value)
    save_local_config(cfg)


def _project(demo: dict, project_id: str) -> Project:
    data = Path(demo["laptop_data_dir"])
    run_git(["fetch", "origin", "main"], cwd=data)
    text = run_git(["show", f"origin/main:projects/{project_id}/project.yaml"], cwd=data).stdout
    return Project.model_validate(to_plain_python(load_yaml_str_roundtrip(text)))


def test_fill_lists_blank_cards_and_fills_the_chosen_one(demo: dict) -> None:
    none = runner.invoke(app, ["fill"], input="\n")
    assert none.exit_code == 0 and BLANK in none.output and FILLED not in none.output
    assert demo["prompts"] == []
    assert runner.invoke(app, ["fill"], input="9\n").exit_code == 1

    tried = runner.invoke(app, ["fill", "--dry-run", BLANK])
    assert "[done] File watcher (README)" in tried.output
    assert not _project(demo, BLANK).topics

    done = runner.invoke(app, ["fill"], input="1\n")
    assert done.exit_code == 0, done.output
    assert "3 item(s) added (undo: workbench undo " in done.output
    assert [t.id for t in _project(demo, BLANK).topics] == ["sync-engine"]

    sha = done.output.rsplit("workbench undo ", 1)[1].split(")")[0]
    assert runner.invoke(app, ["undo", sha]).exit_code == 0
    assert not _project(demo, BLANK).topics


def test_fill_asks_before_adding_to_a_card_that_has_items(demo: dict) -> None:
    before = _project(demo, FILLED)
    kept = runner.invoke(app, ["fill", FILLED], input="n\n")
    assert kept.exit_code == 0 and "nothing added" in kept.output
    assert _project(demo, FILLED) == before

    added = runner.invoke(app, ["fill", FILLED], input="y\n")
    assert added.exit_code == 0, added.output
    after = _project(demo, FILLED)
    assert after.description == before.description
    assert after.phases[:-1] == before.phases and after.phases[-1].id == "sync-engine"
    assert after.suggestions == before.suggestions  # no reminder on a card in use


def test_fill_says_why_a_card_was_not_filled(demo: dict) -> None:
    assert runner.invoke(app, ["fill", "nope"]).exit_code == 1
    demo["reply"] = updater.UpdaterError("login expired")
    failed = runner.invoke(app, ["fill", BLANK])
    assert failed.exit_code == 1 and "failed: login expired" in failed.output
    _config(ai_exclude=[BLANK])
    prompts = len(demo["prompts"])
    assert "kept away from the AI" in runner.invoke(app, ["fill", BLANK]).output
    assert len(demo["prompts"]) == prompts
    _config(updater_command="")
    assert "workbench ai" in runner.invoke(app, ["fill", BLANK]).output


def test_daily_scan_fills_new_cards_only_when_allowed(demo: dict) -> None:
    assert runner.invoke(app, ["discover"]).exit_code == 0
    assert demo["prompts"] == []  # off by default

    _config(fill_new_cards=True)
    demo["reply"] = updater.UpdaterError("login expired")
    assert "failed: login expired" in runner.invoke(app, ["discover"]).output
    demo["reply"] = json.dumps({"description": "", "areas": []})
    assert "nothing to add" in runner.invoke(app, ["discover"]).output  # a failure is tried again
    asked = len(demo["prompts"])
    demo["reply"] = _reply()
    runner.invoke(app, ["discover"])
    assert len(demo["prompts"]) == asked  # an empty repo is left alone for a week

    (Path(demo["laptop_home"]) / ".workbench" / "fill-tried.json").unlink()
    filled = runner.invoke(app, ["discover"])
    assert filled.exit_code == 0 and f"{BLANK}: 3 item(s) added" in filled.output
    assert _project(demo, BLANK).topics
    asked = len(demo["prompts"])
    runner.invoke(app, ["discover"])
    assert len(demo["prompts"]) == asked


# ---------------------------------------------------------------------------
# The settings
# ---------------------------------------------------------------------------


def test_ai_command_changes_the_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    save_local_config(WorkbenchLocalConfig(data_repo_url="x"))

    own = runner.invoke(app, ["ai"], input="command\nmy-ai --json\nn\ny\nme/a, me/b\n")
    assert own.exit_code == 0 and "not installed yet" in own.output
    cfg = load_local_config()
    assert (cfg.updater_command, cfg.update_mode) == ("my-ai --json", "session")
    assert cfg.fill_new_cards and cfg.ai_exclude == ["me/a", "me/b"]

    runner.invoke(app, ["ai"], input="\n\n\n\n\n")  # Enter keeps everything
    assert load_local_config() == cfg

    assert runner.invoke(app, ["ai"], input="claude\ny\ny\nnone\n").exit_code == 0
    cfg = load_local_config()
    assert (cfg.updater_command, cfg.update_mode) == (DEFAULT_UPDATER_COMMAND, "headless")
    assert cfg.ai_exclude == []

    assert runner.invoke(app, ["ai"], input="none\n").exit_code == 0
    cfg = load_local_config()
    assert (cfg.updater_command, cfg.update_mode, cfg.fill_new_cards) == ("", "session", False)
    assert cfg.data_repo_url == "x"


def test_excluded_by_repo_or_project_id() -> None:
    cfg = WorkbenchLocalConfig(ai_exclude=["Me/Secret", "notes"])
    assert is_ai_excluded(cfg, "x", [{"github": "me/secret"}])
    assert is_ai_excluded(cfg, "notes", [])
    assert not is_ai_excluded(cfg, "x", [{"name": "local"}])
