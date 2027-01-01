"""Headless per-message updater: transcript reading, reply parsing, applying a plan, the hook's
headless branch, and `workbench auto-update` end to end with a fake agent command."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from workbench.agents import choices, updater
from workbench.agents.code_links import NewCommit
from workbench.agents.hooks import evaluate_hook_input
from workbench.cli import app
from workbench.config import load_local_config, save_local_config
from workbench.demo import init_demo_environment
from workbench.gitops import run_git
from workbench.yamlio import load_yaml_str_roundtrip, to_plain_python

runner = CliRunner()
WS = "demo-weather-station"


def _line(entry: dict) -> str:
    return json.dumps(entry) + "\n"


def _user(text, **extra) -> str:
    return _line({"type": "user", "message": {"role": "user", "content": text}, **extra})


def _assistant(text: str, **extra) -> str:
    return _line(
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
            **extra,
        }
    )


def _tool_result() -> str:
    return _line(
        {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]},
        }
    )


# ---------------------------------------------------------------------------
# Reading the last exchange
# ---------------------------------------------------------------------------


def test_claude_transcript_gives_last_user_message_and_its_reply(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    path.write_text(
        _user("first ask")
        + _assistant("first answer")
        + _user("fix the radio <system-reminder>ignore me</system-reminder>")
        + _assistant("Looking.")
        + _tool_result()
        + _user("meta note", isMeta=True)
        + _assistant("subagent chatter", isSidechain=True)
        + _assistant("Fixed it; tests pass.")
        + "not json\n",
        encoding="utf-8",
    )
    ex = updater.exchange_from_hook({"transcript_path": str(path)})
    assert ex is not None
    assert ex.user == "fix the radio"
    assert ex.reply == "Looking.\n\nFixed it; tests pass."
    assert ex.previous_reply == "first answer"


def test_transcript_size_pins_the_turn_the_hook_fired_for(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    path.write_text(_user("message one") + _assistant("reply one"), encoding="utf-8")
    size_at_hook = path.stat().st_size
    with path.open("a", encoding="utf-8") as fh:
        fh.write(
            _assistant("reply one, flushed late") + _user("message two") + _assistant("reply two")
        )
    ex = updater.exchange_from_hook({"transcript_path": str(path)}, transcript_size=size_at_hook)
    assert ex is not None
    assert ex.user == "message one"
    assert ex.reply == "reply one\n\nreply one, flushed late"


def test_gemini_payload_and_missing_transcript() -> None:
    ex = updater.exchange_from_hook({"prompt": "add a test", "prompt_response": "Added."})
    assert ex is not None and (ex.user, ex.reply) == ("add a test", "Added.")
    assert updater.exchange_from_hook({"transcript_path": "/nope/missing.jsonl"}) is None
    assert updater.exchange_from_hook({}) is None


def test_cut_keeps_both_ends() -> None:
    text = "A" * 50 + "B" * 50
    out = updater.cut(text, 20)
    assert out.startswith("A" * 8) and out.endswith("B" * 12) and "[... cut ...]" in out
    assert updater.cut("short", 20) == "short"


# ---------------------------------------------------------------------------
# Parsing and applying the agent's reply
# ---------------------------------------------------------------------------


def _doc() -> object:
    return load_yaml_str_roundtrip(
        """\
id: demo
name: Demo
status: active
updated: '2026-10-01'
phases:
  - id: build
    name: Build
    status: in_progress
    components:
      - id: radio
        name: Radio link
        status: in_progress
"""
    )


def _picks(*commits: NewCommit) -> choices.Choices:
    return choices.choices_for(to_plain_python(_doc()), "demo", commits)


def test_parse_reply_tolerates_fences_and_rejects_garbage() -> None:
    text = '{"summary": "radio done", "changes": [{"item": "radio", "status": "done"}]}'
    plan = choices.parse_reply(f"```json\n{text}\n```", _picks())
    assert plan.summary == "radio done"
    assert plan.ops == [{"op": "set", "item": "radio", "status": "done"}]
    for bad in ("no json here", "[1]", '{"changes": "nope"}'):
        with pytest.raises(updater.UpdaterError):
            choices.parse_reply(bad, _picks())
    many = json.dumps({"changes": [{"item": "radio", "notes": "x"}] * 20})
    assert len(choices.parse_reply(many, _picks()).ops) == updater.MAX_OPS


def test_reply_becomes_operations_on_the_picked_items() -> None:
    commits = (NewCommit("a" * 12, "first"), NewCommit("b" * 12, "second"))
    reply = {
        "summary": "s",
        "changes": [
            {"item": "radio", "status": "", "notes": "Works."},
            {"item": "build"},  # nothing to change
        ],
        "new": [
            {"under": "radio", "name": "Retry logic", "needs": ["radio"]},
            {"under": "Retry logic", "name": "Backoff"},  # an item added just above
            {"under": 0, "name": "Docs"},
        ],
        "suggest": [{"under": 0, "name": "Solar", "summary": "No mains"}],
        "commits": {"A": "radio", "B": "ghost", "C": "radio"},
    }
    plan = choices.parse_reply(json.dumps(reply), _picks(*commits))
    assert plan.ops == [
        {"op": "set", "item": "radio", "notes": "Works."},
        {"op": "add", "under": "radio", "name": "Retry logic", "depends_on": ["radio"]},
        {"op": "add", "under": "retry-logic", "name": "Backoff"},
        {"op": "add", "under": None, "name": "Docs"},
    ]
    assert plan.suggestions == [{"under": None, "name": "Solar", "summary": "No mains"}]
    assert plan.commits == {"a" * 12: "radio"}
    assert updater.unknown_ids(_doc(), "demo", plan) == []


def test_prompt_lists_every_item_and_gives_only_open_and_matching_ones_in_full() -> None:
    finished = [
        {"id": f"old-{i}", "name": f"Old {i}", "status": "done", "notes": f"Archive note {i}"}
        for i in range(20)
    ]
    finished.append({"id": "gps", "name": "GPS", "status": "done", "notes": "Fix takes 40 s"})
    doc = to_plain_python(_doc())
    doc["phases"][0]["components"] += finished
    doc["phases"][0]["components"][0]["notes"] = "Range not measured"
    doc["suggestions"] = [{"id": "solar", "name": "Solar charging"}]
    picks = choices.choices_for(doc, "demo", (NewCommit("a" * 12, "speed up the gps"),))
    exchange = updater.Exchange(user="make the gps faster", reply="Done.")
    prompt = choices.build_prompt(doc, picks, exchange, "gps.c | 2 +-", "demo/radio")
    assert "  old-7 [done] Old 7\n" in prompt and "Archive note" not in prompt
    assert "Fix takes 40 s" in prompt and "Range not measured" in prompt
    assert "Already suggested: Solar charging" in prompt and "worked on last: radio" in prompt
    assert "A: speed up the gps" in prompt
    without = choices.build_prompt(doc, choices.choices_for(doc, "demo"), exchange, "", None)
    assert "commits" not in without.split("Rules:")[0]


def test_apply_plan_sets_adds_and_files_suggestions() -> None:
    doc = _doc()
    plan = updater.Plan(
        summary="radio done, retry logic next",
        ops=[
            {"op": "set", "item": "radio", "status": "done", "notes": "Range test passed."},
            {
                "op": "add",
                "under": "radio",
                "name": "Retry logic",
                "summary": "Resend lost packets",
            },
            {"op": "add", "under": "retry-logic", "name": "Backoff timer", "depends_on": ["radio"]},
        ],
        suggestions=[
            {"name": "Solar charging", "summary": "Run without mains", "under": "build"},
            {"name": "Radio link"},  # already an item
        ],
    )
    applied = updater.apply_plan(doc, "demo", plan, "2026-10-29")
    plain = to_plain_python(doc)
    radio = plain["phases"][0]["components"][0]
    # Done first, then reopened by the unfinished part added under it (edits.roll_up_project)
    assert radio["status"] == "in_progress" and radio["notes"] == "Range test passed."
    retry = radio["components"][0]
    assert (retry["id"], retry["status"]) == ("retry-logic", "not_started")
    assert retry["components"][0]["depends_on"] == ["radio"]
    assert plain["suggestions"] == [
        {
            "id": "solar-charging",
            "name": "Solar charging",
            "summary": "Run without mains",
            "under": "build",
            "added": "2026-10-29",
        }
    ]
    assert applied.changes == [
        "radio: done, notes updated",
        "add retry-logic under radio",
        "add backoff-timer under retry-logic",
        "suggest solar-charging",
    ]
    assert len(applied.skipped) == 1 and "already on the dashboard" in applied.skipped[0]
    assert updater.commit_scope_and_summary("demo", plan, applied) == (
        "demo",
        "radio done, retry logic next",
    )


def test_apply_plan_skips_anything_but_set_and_add_on_existing_items() -> None:
    doc = _doc()
    plan = updater.Plan(
        summary="",
        ops=[
            {"op": "remove", "item": "radio"},
            {"op": "set", "item": "radio", "name": "Renamed"},  # renaming is not allowed
            {"op": "set", "item": "ghost", "status": "done"},
            {"op": "set", "item": "radio", "status": "finished"},
            {"op": "add", "name": "Top level phase"},  # needs an existing parent
            {"op": "add", "under": "build", "name": "Radio link"},  # duplicate name
            {"op": "set", "item": "radio", "notes": "x" * 5000},
        ],
        suggestions=[{"name": "Somewhere", "under": "ghost"}],
    )
    applied = updater.apply_plan(doc, "demo", plan, "2026-10-29")
    plain = to_plain_python(doc)
    radio = plain["phases"][0]["components"][0]
    assert radio["name"] == "Radio link" and radio["status"] == "in_progress"
    assert len(radio["notes"]) == 1000 and radio["notes"].endswith("...")
    assert "suggestions" not in plain
    assert len(applied.skipped) == 7
    assert applied.changes == ["radio: notes updated"]
    assert updater.commit_scope_and_summary("demo", plan, applied) == (
        "demo/radio",
        "radio: notes updated",
    )


def test_text_the_privacy_scan_refuses_costs_only_its_own_entry() -> None:
    doc = _doc()
    plan = updater.Plan(
        summary="see ~/secret/notes.txt",
        ops=[
            {"op": "set", "item": "radio", "notes": "Log is in /Users/someone/log.txt"},
            {"op": "add", "under": "build", "name": "Antenna"},
        ],
        suggestions=[{"name": "Clean up", "summary": "Empty ~/tmp/radio"}],
    )
    applied = updater.apply_plan(doc, "demo", plan, "2026-12-24")
    assert applied.changes == ["add antenna under build"]
    assert len(applied.skipped) == 2 and all("contains local_path" in s for s in applied.skipped)
    assert updater.commit_scope_and_summary("demo", plan, applied)[1] == "add antenna under build"


# ---------------------------------------------------------------------------
# Hook: headless branch
# ---------------------------------------------------------------------------


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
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


def _set_mode(home: Path, mode: str, command: str | None = None) -> None:
    cfg = load_local_config(home_dir=home)
    cfg.update_mode = mode  # type: ignore[assignment]
    if command is not None:
        cfg.updater_command = command
    save_local_config(cfg, home_dir=home)


def test_headless_hook_starts_one_job_per_change_and_never_blocks(
    demo: dict, tmp_path: Path
) -> None:
    home, repo = demo["home"], demo["ws_repo"]
    _set_mode(home, "headless", f"{sys.executable} -c pass")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_user("hi") + _assistant("hello"), encoding="utf-8")
    payload = json.dumps(
        {
            "session_id": "s1",
            "cwd": str(repo),
            "transcript_path": str(transcript),
            "stop_hook_active": False,
        }
    )
    jobs: list[dict] = []

    def hook() -> str | None:
        return evaluate_hook_input(
            payload, home_dir=home, launcher=lambda job, h, e: jobs.append(job)
        )

    # Never seen: a job starts, the session is not blocked
    assert hook() is None
    assert len(jobs) == 1
    assert jobs[0]["transcript_size"] == transcript.stat().st_size
    assert jobs[0]["repo_top"] == str(repo.resolve()) or Path(jobs[0]["repo_top"]).samefile(repo)

    # Same state again: nothing to do
    assert hook() is None
    assert len(jobs) == 1

    # A file changes: one more job, previous HEAD passed along; a new commit too (no review prompt)
    (repo / "notes.txt").write_text("x", encoding="utf-8")
    assert hook() is None
    assert len(jobs) == 2
    run_git(["add", "notes.txt"], cwd=repo)
    run_git(["commit", "-m", "notes"], cwd=repo)
    assert hook() is None
    assert len(jobs) == 3
    assert jobs[2]["previous_commit"] == jobs[1]["head"]


def test_headless_hook_guards_and_fallbacks(demo: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    home, repo = demo["home"], demo["ws_repo"]
    payload = json.dumps({"session_id": "s2", "cwd": str(repo), "stop_hook_active": False})
    jobs: list[dict] = []
    launcher = lambda job, h, e: jobs.append(job)  # noqa: E731

    # Inside the updater's own agent run: never act
    _set_mode(home, "headless", f"{sys.executable} -c pass")
    monkeypatch.setenv(updater.UPDATER_ENV_VAR, "1")
    assert evaluate_hook_input(payload, home_dir=home, launcher=launcher) is None
    monkeypatch.delenv(updater.UPDATER_ENV_VAR)
    assert jobs == []

    # Off: nothing at all
    _set_mode(home, "off")
    assert evaluate_hook_input(payload, home_dir=home, launcher=launcher) is None
    assert jobs == []

    # Headless with a command that is not installed: falls back to asking the session
    _set_mode(home, "headless", "no-such-agent-cli -p")
    out = evaluate_hook_input(payload, home_dir=home, launcher=launcher)
    assert out is not None and json.loads(out)["decision"] == "block"
    assert jobs == []


# ---------------------------------------------------------------------------
# workbench auto-update end to end
# ---------------------------------------------------------------------------


def _fake_agent(tmp_path: Path, reply: dict) -> str:
    """An updater command that ignores the prompt (saved for inspection) and prints `reply`."""
    script = tmp_path / "fake_agent.py"
    script.write_text(
        "import sys, pathlib\n"
        f"pathlib.Path({str(tmp_path / 'prompt.txt')!r}).write_text(sys.stdin.read())\n"
        f"print({json.dumps(reply)!r})\n",
        encoding="utf-8",
    )
    return f"{sys.executable} {script}"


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


def test_auto_update_job_records_the_message_in_one_commit(
    demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import workbench.cli.agents as cli

    monkeypatch.setattr(cli, "JOB_START_DELAY_SECONDS", 0)
    home, repo, data = demo["home"], demo["ws_repo"], demo["data"]
    reply = {
        "summary": "radio range test passed",
        "changes": [
            {
                "item": "radio-tx",
                "status": "done",
                "notes": "Range test passed; next: duty cycle",
            }
        ],
        "suggest": [
            {"name": "Solar charging", "summary": "Run without mains", "under": "enclosure"}
        ],
    }
    _set_mode(home, "headless", _fake_agent(tmp_path, reply))
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        _user("run the range test") + _assistant("Range test passed."), encoding="utf-8"
    )
    (repo / "radio.c").write_text("// tx\n", encoding="utf-8")

    job = home / ".workbench" / "jobs" / "1.json"
    job.parent.mkdir(parents=True, exist_ok=True)
    job.write_text(
        json.dumps(
            {
                "payload": {"transcript_path": str(transcript)},
                "repo_top": str(repo),
                "focus": None,
                "previous_commit": None,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)  # the job must not depend on the cwd
    res = runner.invoke(app, ["auto-update", "--job", str(job)])
    assert res.exit_code == 0, res.output
    assert not job.exists()

    log = (home / ".workbench" / "logs" / "updater.log").read_text(encoding="utf-8")
    assert f"{WS} update({WS}/radio-tx): radio range test passed (" in log

    prompt = (tmp_path / "prompt.txt").read_text(encoding="utf-8")
    assert "run the range test" in prompt and "Range test passed." in prompt
    assert "radio-tx [" in prompt  # the items to pick from
    assert "radio.c" in prompt  # repo changes

    proj = _remote_project(data, WS)
    radio = _find(
        proj["phases"][0]["components"]
        + [c for p in proj["phases"] for c in p.get("components", [])],
        "radio-tx",
    )
    assert radio is not None and radio["status"] == "done"
    assert [s["id"] for s in proj["suggestions"]] == ["solar-charging"]
    subject = run_git(["log", "-n1", "--format=%s", "origin/main"], cwd=data).stdout.strip()
    assert subject == f"update({WS}/radio-tx): radio range test passed"


def test_auto_update_dry_run_and_nothing_to_record(
    demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, repo, data = demo["home"], demo["ws_repo"], demo["data"]
    before = run_git(["rev-parse", "origin/main"], cwd=data).stdout.strip()
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_user("rename a variable") + _assistant("Renamed."), encoding="utf-8")
    monkeypatch.chdir(repo)

    _set_mode(
        home,
        "headless",
        _fake_agent(
            tmp_path, {"summary": "x", "changes": [{"item": "radio-tx", "status": "done"}]}
        ),
    )
    res = runner.invoke(app, ["auto-update", "--transcript", str(transcript), "--dry-run"])
    assert res.exit_code == 0, res.output
    assert "--- prompt" in res.output and "would record: radio-tx: done" in res.output

    _set_mode(
        home,
        "headless",
        _fake_agent(tmp_path, {"summary": "", "changes": [], "new": [], "suggest": []}),
    )
    res = runner.invoke(app, ["auto-update", "--transcript", str(transcript)])
    assert res.exit_code == 0, res.output
    assert "Workbench: no update needed" in res.output

    run_git(["fetch", "origin", "main"], cwd=data)
    assert run_git(["rev-parse", "origin/main"], cwd=data).stdout.strip() == before


# ---------------------------------------------------------------------------
# Ids the agent made up, and empty entries
# ---------------------------------------------------------------------------


def test_project_id_or_null_as_parent_adds_a_top_level_area_even_in_an_empty_entry() -> None:
    doc = load_yaml_str_roundtrip(
        "id: demo\nname: Demo\nstatus: active\nupdated: '2026-10-01'\nphases: []\n"
    )
    plan = updater.Plan(
        summary="",
        ops=[
            {"op": "add", "under": "demo", "name": "Chat drawer", "status": "in_progress"},
            {"op": "add", "under": None, "name": "Lab sheets", "depends_on": ["chat-drawer"]},
            {"op": "add", "under": "chat-drawer", "name": "Resizable split"},
        ],
        suggestions=[{"name": "Dark mode", "under": "demo"}],
    )
    assert updater.unknown_ids(doc, "demo", plan) == []
    applied = updater.apply_plan(doc, "demo", plan, "2026-12-21")
    plain = to_plain_python(doc)
    assert applied.skipped == []
    assert [p["id"] for p in plain["phases"]] == ["chat-drawer", "lab-sheets"]
    assert plain["phases"][0]["components"][0]["id"] == "resizable-split"
    assert "under" not in plain["suggestions"][0]


def test_unknown_ids_lists_every_made_up_id_once() -> None:
    plan = updater.Plan(
        summary="",
        ops=[
            {"op": "set", "item": "demo", "status": "done"},  # the project is not an item
            {"op": "add", "under": "ghost", "name": "New part", "depends_on": ["radio", "gone"]},
            {"op": "set", "item": "new-part", "status": "done"},  # added just above
        ],
        suggestions=[{"name": "Idea", "under": "ghost"}],
    )
    assert updater.unknown_ids(_doc(), "demo", plan) == ["demo", "ghost", "gone"]


def _job(home: Path, repo: Path, transcript: Path) -> Path:
    job = home / ".workbench" / "jobs" / "1.json"
    job.parent.mkdir(parents=True, exist_ok=True)
    payload = {"transcript_path": str(transcript)}
    job.write_text(json.dumps({"payload": payload, "repo_top": str(repo)}), encoding="utf-8")
    return job


def test_made_up_id_gets_one_retry_with_the_real_ids(
    demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import workbench.cli.agents as cli

    monkeypatch.setattr(cli, "JOB_START_DELAY_SECONDS", 0)
    replies = [
        {"summary": "radio done", "changes": [{"item": item, "status": "done"}]}
        for item in (WS, "radio-tx")
    ]
    prompts: list[str] = []

    def fake_agent(_command: str, prompt: str) -> str:
        prompts.append(prompt)
        return json.dumps(replies[len(prompts) - 1])

    monkeypatch.setattr(updater, "run_agent", fake_agent)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_user("finish the radio") + _assistant("Done."), encoding="utf-8")
    res = runner.invoke(
        app, ["auto-update", "--job", str(_job(demo["home"], demo["ws_repo"], transcript))]
    )
    assert res.exit_code == 0, res.output
    assert len(prompts) == 2
    assert f"these ids do not exist: {WS}." in prompts[1] and "radio-tx" in prompts[1]
    log = (demo["home"] / ".workbench" / "logs" / "updater.log").read_text(encoding="utf-8")
    assert f"update({WS}/radio-tx): radio done" in log and "skipped" not in log


# ---------------------------------------------------------------------------
# Health of the background updates
# ---------------------------------------------------------------------------


def test_failing_updates_are_counted_reported_once_a_day_and_cleared_by_a_success(
    demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import workbench.cli.agents as cli

    monkeypatch.setattr(cli, "JOB_START_DELAY_SECONDS", 0)
    home, repo = demo["home"], demo["ws_repo"]
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(_user("hi") + _assistant("Hello."), encoding="utf-8")
    path = updater.health_path(home)

    def run() -> None:
        res = runner.invoke(app, ["auto-update", "--job", str(_job(home, repo, transcript))])
        assert res.exit_code == 0, res.output

    def hook_message() -> str | None:
        res = runner.invoke(app, ["hook-check"], input=json.dumps({"cwd": str(tmp_path)}))
        return json.loads(res.output)["systemMessage"] if res.output.strip() else None

    def expired(_command: str, _prompt: str) -> str:
        raise updater.UpdaterError("updater command exited with code 1: OAuth session expired")

    monkeypatch.setattr(updater, "run_agent", expired)
    run()
    run()
    health = updater.read_health(path)
    assert health is not None and health["failures"] == 2

    message = hook_message()
    assert message is not None
    assert "2 updates failed" in message and "OAuth session expired" in message
    assert hook_message() is None  # already told today

    empty = json.dumps({"summary": "", "changes": [], "new": [], "suggest": []})
    monkeypatch.setattr(updater, "run_agent", lambda _command, _prompt: empty)
    run()
    assert updater.read_health(path) is None and not path.exists()


def test_status_reports_failing_updates_only_when_the_server_knows_the_health_file(
    tmp_path: Path,
) -> None:
    from workbench.server.sync import ServerState

    path = tmp_path / "updater-health.json"
    updater.record_failure(path, "login expired", "2026-12-15T14:50:34")
    known = ServerState(remote_url="", state_dir=tmp_path, updater_health=path)
    assert known.get_status_dict()["updater_error"] == {
        "failures": 1,
        "since": "2026-12-15T14:50:34",
        "message": "login expired",
    }
    unset = ServerState(remote_url="", state_dir=tmp_path)
    assert unset.get_status_dict()["updater_error"] is None


# ---------------------------------------------------------------------------
# Failed updates are tried again
# ---------------------------------------------------------------------------


@pytest.fixture
def jobs(demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Jobs:
    import workbench.cli.agents as cli

    monkeypatch.setattr(cli, "JOB_START_DELAY_SECONDS", 0)
    return Jobs(demo, tmp_path, monkeypatch)


class Jobs:
    """Jobs for messages that mention an item; the pretend agent marks that item done."""

    def __init__(self, demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home, self.repo, self.data = demo["home"], demo["ws_repo"], demo["data"]
        self.tmp = tmp_path
        self.folder = updater.jobs_dir(self.home)
        self.broken: set[str] = set()
        self.prompts: list[str] = []
        monkeypatch.setattr(updater, "run_agent", self.agent)

    def agent(self, _command: str, prompt: str) -> str:
        self.prompts.append(prompt)
        message = prompt.split("User message:")[1]
        if "all" in self.broken or any(word in message for word in self.broken):
            raise updater.UpdaterError("login expired")
        item = message.split("finish ")[1].split()[0]
        return json.dumps({"summary": item, "changes": [{"item": item, "status": "done"}]})

    def write(self, name: str, item: str) -> Path:
        transcript = self.tmp / f"{name}.jsonl"
        transcript.write_text(_user(f"finish {item} now") + _assistant("Done."), encoding="utf-8")
        job = self.folder / f"{name}.json"
        job.parent.mkdir(parents=True, exist_ok=True)
        data = {"payload": {"transcript_path": str(transcript)}, "repo_top": str(self.repo)}
        job.write_text(json.dumps(data), encoding="utf-8")
        return job

    def run(self, name: str, item: str) -> None:
        res = runner.invoke(app, ["auto-update", "--job", str(self.write(name, item))])
        assert res.exit_code == 0, res.output

    def waiting(self) -> list[str]:
        return sorted(p.stem for p in self.folder.iterdir())

    def log(self) -> str:
        return updater.log_path(self.home).read_text(encoding="utf-8")

    def status(self, item: str) -> str:
        found = _find(_remote_project(self.data, WS)["phases"], item)
        assert found is not None
        return found["status"]


def test_failed_updates_are_recorded_after_the_next_one_that_works(jobs: Jobs) -> None:
    (jobs.repo / "later.c").write_text("//", encoding="utf-8")
    jobs.broken = {"all"}
    jobs.run("1", "radio-tx")
    jobs.run("2", "enclosure")
    assert jobs.waiting() == ["1", "2"]
    jobs.broken = set()
    jobs.prompts.clear()
    jobs.run("3", "sensor-board")
    assert jobs.waiting() == []
    assert jobs.status("radio-tx") == "done"
    assert jobs.log().count("[late]") == 2
    own, *late = jobs.prompts
    assert choices.LATE_NOTE not in own and "later.c" in own
    # The files changed after those messages, so they are not offered as their work
    assert all(choices.LATE_NOTE in p and "later.c" not in p for p in late)
    assert updater.read_health(updater.health_path(jobs.home)) is None


def test_an_update_that_never_works_is_given_up_and_holds_up_no_other(jobs: Jobs) -> None:
    jobs.broken = {"radio-tx"}
    jobs.run("1", "radio-tx")
    jobs.run("2", "sensor-board")
    assert jobs.waiting() == ["1"]
    # Work is still missing, although the newest update worked
    assert updater.read_health(updater.health_path(jobs.home)) is not None
    jobs.broken = {"all"}
    jobs.run("3", "sensor-board")
    jobs.broken = {"radio-tx"}
    jobs.run("4", "sensor-board")  # the new one is tried before the one that failed twice
    assert jobs.waiting() == ["1"]
    jobs.run("5", "sensor-board")
    assert jobs.waiting() == []
    assert jobs.log().count("[given up]") == 1


def test_jobs_left_by_a_shutdown_are_run_but_not_ones_still_waiting(jobs: Jobs) -> None:
    left, fresh = jobs.write("left", "radio-tx"), jobs.write("fresh", "radio-tx")
    hours_ago = time.time() - 2 * updater.ABANDONED_SECONDS
    os.utime(left, (hours_ago, hours_ago))
    jobs.run("1", "sensor-board")
    assert jobs.waiting() == ["fresh"]
    fresh.unlink()


def test_a_failed_update_is_not_kept_for_ever(tmp_path: Path) -> None:
    job = tmp_path / "1.json"
    job.write_text("{}", encoding="utf-8")
    assert updater.finish_job(job, {}, "failed: x", now=0)
    kept = updater.read_job(job)
    assert kept == {"retries": 0, "first_failed_at": 0}
    assert not updater.finish_job(job, kept, "failed: x", now=updater.MAX_WAIT_SECONDS + 1)
    assert not job.exists()


def test_private_details_never_reach_the_prompt() -> None:
    key = "sk-" + "a1B2" * 8
    texts = [key, "me@mail.test", "/Users/someone/x.txt", "192.168.1.20", "hunter2"]
    private = (
        f"use {key} and mail me@mail.test about /Users/someone/x.txt on 192.168.1.20\n"
        "password: hunter2"
    )
    # Long enough to be cut in the middle of the key
    exchange = updater.Exchange(
        user=private, reply="x" * 3184 + " " + key + " y" * 8000, previous_reply=private
    )
    picks = choices.choices_for(
        to_plain_python(_doc()), "demo", (NewCommit("a" * 12, "mail me@mail.test"),)
    )
    prompt = choices.build_prompt(to_plain_python(_doc()), picks, exchange, private, None)
    assert [t for t in texts if t in prompt] == []
    assert key[:12] not in prompt and key[-12:] not in prompt
    assert "use [removed] and mail [removed] about [removed] on [removed]" in prompt
