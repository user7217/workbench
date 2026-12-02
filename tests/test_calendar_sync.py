"""Calendar sync: which titles change, trusting only the tool log, and the server worker."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench import calendar_sync as cs
from workbench.agents import updater
from workbench.calendar_choices import CalendarChoices
from workbench.config import WorkbenchLocalConfig, load_local_config, save_local_config
from workbench.server.app import create_app
from workbench.server.sync import ServerState

CAL = "demo-calendar"
TODAY = datetime.date(2026, 1, 10)
NOW = datetime.datetime(2026, 1, 10, 12, 0, tzinfo=datetime.UTC)
ON = {"french", "robot"}
AGENT_MADE = "workbench: french/past\nworkbench-created-by: claude"
CFG = WorkbenchLocalConfig(calendar_id=CAL, calendar_delay_seconds=60)
SNAPSHOT = {
    "commit": "abc1234",
    "projects": [
        {
            "id": "robot",
            "status": "active",
            "phases": [{"id": "arm", "status": "not_started", "components": []}],
        }
    ],
    "learning": [
        {
            "id": "french",
            "status": "active",
            "topics": [
                {
                    "id": "verbs",
                    "status": "in_progress",
                    "subtopics": [{"id": "past", "status": "done"}],
                }
            ],
        }
    ],
}


def event(event_id, title, tag="french/past", day="2026-01-10", **extra):
    return {
        "id": event_id,
        "summary": title,
        "description": f"Study block\nworkbench: {tag}",
        "organizer": {"self": True},
        "start": {"dateTime": f"{day}T18:00:00+05:30"},
        **extra,
    }


def test_done_refs_includes_nested_items_only_when_done():
    assert cs.done_refs(SNAPSHOT) == {"french/past"}


def test_plan_ticks_finished_and_unticks_reopened():
    events = [
        event("a", "Past tense"),
        event("b", "✅ Arm", tag="robot/arm"),
        event("c", "✅ Past tense"),
        event("d", "Arm", tag="robot/arm"),
    ]
    assert cs.plan_changes(events, {"french/past"}, CAL, NOW, ON) == [
        cs.Change("a", "✅ Past tense"),
        cs.Change("b", "Arm"),
    ]


@pytest.mark.parametrize(
    "skipped",
    [
        event("a", "Later session", day="2026-01-11"),
        event("a", "Invite", organizer={"email": "someone@example.com"}),
        event("a", "Cancelled", status="cancelled"),
        event("a", "Other item", tag="french/past-perfect"),
        event("a", "No tag", description="french/past"),
    ],
)
def test_plan_leaves_other_events_alone(skipped):
    assert cs.plan_changes([skipped], {"french/past"}, CAL, NOW, ON) == []


def log_of(*calls, text="OK"):
    """A stream-json log with the given (tool, input, result) calls."""
    lines = []
    for number, (tool, args, result) in enumerate(calls):
        use = {"type": "tool_use", "id": str(number), "input": args}
        use["name"] = CFG.calendar_tool_prefix + tool
        answer = {"type": "tool_result", "tool_use_id": str(number)}
        answer["content"] = [{"type": "text", "text": json.dumps(result)}]
        lines += [{"message": {"content": [use]}}, {"message": {"content": [answer]}}]
    lines.append({"type": "result", "result": text})
    return "\n".join(json.dumps(line) for line in lines)


def list_args():
    return {
        "calendarId": CAL,
        "startTime": "2025-12-27T00:00:00",
        "endTime": "2026-03-11T00:00:00",
        "fullText": "workbench:",
        "pageSize": 250,
    }


def edit_args(event_id="a", title="✅ Past tense"):
    return {"calendarId": CAL, "eventId": event_id, "summary": title, "notificationLevel": "NONE"}


def fake_agent(monkeypatch, *logs):
    commands, queue = [], list(logs)

    def run_agent(command, prompt, timeout_seconds=0):
        commands.append(command)
        return queue.pop(0)

    monkeypatch.setattr(updater, "run_agent", run_agent)
    return commands


def test_sync_reads_then_edits_with_one_tool_each(monkeypatch):
    commands = fake_agent(
        monkeypatch,
        log_of(("list_events", list_args(), {"events": [event("a", "Past tense")]})),
        log_of(("update_event", edit_args(), {"summary": "✅ Past tense"})),
    )
    assert cs.sync(CFG, SNAPSHOT, ON, now=NOW) == [cs.Change("a", "✅ Past tense")]
    assert "list_events" in commands[0] and "update_event" not in commands[0]
    assert "update_event" in commands[1] and "delete_event" not in commands[1]


@pytest.mark.parametrize(
    "edit_log",
    [
        # The agent only says it worked
        log_of(text="I updated the calendar."),
        # The calendar answers with the old title
        log_of(("update_event", edit_args(), {"summary": "Past tense"})),
        # An edit nobody asked for
        log_of(("update_event", edit_args("zzz"), {"summary": "✅ Past tense"})),
    ],
)
def test_sync_fails_without_proof(monkeypatch, edit_log):
    fake_agent(
        monkeypatch,
        log_of(("list_events", list_args(), {"events": [event("a", "Past tense")]})),
        edit_log,
    )
    with pytest.raises(cs.CalendarSyncError):
        cs.sync(CFG, SNAPSHOT, ON, now=NOW)


@pytest.mark.parametrize(
    "read_log",
    [
        log_of(text="There are no events."),
        log_of(("list_events", {**list_args(), "calendarId": "another"}, {"events": []})),
        log_of(("list_events", list_args(), {"events": [], "nextPageToken": "more"})),
    ],
)
def test_unproven_or_partial_read_fails(monkeypatch, read_log):
    fake_agent(monkeypatch, read_log)
    with pytest.raises(cs.CalendarSyncError):
        cs.sync(CFG, SNAPSHOT, ON, now=NOW)


def test_dry_run_never_edits(monkeypatch):
    commands = fake_agent(
        monkeypatch,
        log_of(("list_events", list_args(), {"events": [event("a", "Past tense")]})),
    )
    assert len(cs.sync(CFG, SNAPSHOT, ON, now=NOW, dry_run=True)) == 1
    assert len(commands) == 1


def test_plan_ignores_entries_that_are_off():
    events = [event("a", "Past tense"), event("b", "✅ Arm", tag="robot/arm")]
    assert cs.plan_changes(events, {"french/past"}, CAL, NOW, set()) == []


def test_switching_off_removes_only_upcoming_agent_made_events():
    def made(event_id, day, description=AGENT_MADE, **extra):
        return event(event_id, event_id, day=day, description=description, **extra)

    events = [
        made("later-day", "2026-01-12"),
        made("later-today", "2026-01-10"),  # 18:00+05:30 is 12:30 UTC, after NOW
        made("past", "2026-01-09"),
        made("by-hand", "2026-01-12", description="workbench: french/past"),
        made("invite", "2026-01-12", organizer={"email": "someone@example.com"}),
        made("undated", "2026-01-12", start={}),
    ]
    changes = cs.plan_changes(events, set(), CAL, NOW, set(), {"french"})
    assert [(c.event_id, c.delete) for c in changes] == [
        ("later-day", True),
        ("later-today", True),
    ]


def test_nothing_on_the_calendar_never_runs_the_agent(monkeypatch):
    commands = fake_agent(monkeypatch)
    assert cs.sync(CFG, SNAPSHOT, set(), now=NOW) == []
    assert commands == []


def removal_logs(delete_result, delete_id="a"):
    listing = {**list_args(), "endTime": "2027-01-10T00:00:00"}
    found = event("a", "Past tense", day="2026-01-12", description=AGENT_MADE)
    gone = {"calendarId": CAL, "eventId": delete_id, "notificationLevel": "NONE"}
    return (
        log_of(("list_events", listing, {"events": [found]})),
        log_of(("delete_event", gone, delete_result)),
    )


def test_removal_is_confirmed_from_the_log(monkeypatch):
    commands = fake_agent(monkeypatch, *removal_logs({"id": "a", "status": "cancelled"}))
    assert cs.sync(CFG, SNAPSHOT, set(), {"french"}, now=NOW)[0].delete
    assert "delete_event" in commands[1] and "update_event" not in commands[1]


@pytest.mark.parametrize(
    "logs",
    [
        removal_logs({"id": "a", "status": "confirmed"}),
        removal_logs({"status": "cancelled"}, "zzz"),
    ],
)
def test_unproven_or_unexpected_removal_fails(monkeypatch, logs):
    fake_agent(monkeypatch, *logs)
    with pytest.raises(cs.CalendarSyncError):
        cs.sync(CFG, SNAPSHOT, set(), {"french"}, now=NOW)


def test_choices_old_off_new_follow_default_and_then_stick(tmp_path: Path):
    choices = CalendarChoices(tmp_path / "calendar.json")
    assert choices.reconcile(["old"], default=True) == {"old": False}
    assert choices.reconcile(["old", "new-on"], default=True)["new-on"] is True
    later = choices.reconcile(["old", "new-on", "new-off"], default=False)
    assert later == {"old": False, "new-on": True, "new-off": False}
    choices.set("old", True)
    choices.set("new-off", False)  # already off: nothing to remove
    assert choices.pending() == ({"old", "new-on"}, set())
    choices.set("new-on", False)
    assert choices.pending() == ({"old"}, {"new-on"})
    choices.set("new-on", True)  # undone before a sync ran
    assert choices.pending() == ({"old", "new-on"}, set())
    choices.set("new-on", False)
    choices.removed({"new-on"})
    assert choices.pending() == ({"old"}, set())


def test_worker_waits_batches_retries_and_remembers(tmp_path: Path):
    now, runs, failing = [0.0], [], [True]
    choices = CalendarChoices(tmp_path / "calendar.json")
    choices.reconcile(["french"], default=False)

    def run(cfg, snapshot, included, removed, choices=None):
        runs.append((set(included), set(removed)))
        if failing[0]:
            raise cs.CalendarSyncError("offline")
        return []

    def worker():
        return cs.CalendarSyncWorker(
            CFG,
            lambda: SNAPSHOT,
            choices,
            tmp_path / "synced",
            run,
            lambda: now[0],
            lambda: TODAY,
        )

    def later(w, seconds=61):
        w.tick()
        now[0] += seconds
        return w.tick()

    first = worker()
    assert not later(first) and runs == []  # nothing is on the calendar
    choices.set("french", True)
    assert not first.tick() and runs == []  # waits for more changes
    now[0] += 61
    assert not first.tick() and len(runs) == 1  # fails
    now[0] += 9
    assert not first.tick() and len(runs) == 1  # not retried at once
    failing[0] = False
    now[0] += cs.RETRY_SECONDS
    assert first.tick() and len(runs) == 2
    assert not first.tick() and len(runs) == 2  # nothing changed
    assert not later(worker()) and len(runs) == 2  # remembered across restarts

    choices.set("french", False)
    failing[0] = True
    assert not later(first) and choices.pending()[1] == {"french"}  # kept until it works
    failing[0] = False
    now[0] += cs.RETRY_SECONDS
    assert first.tick() and runs[-1] == (set(), {"french"})
    assert choices.pending() == (set(), set())


def test_config_round_trip_and_off_by_default(tmp_path: Path):
    assert load_local_config(home_dir=tmp_path).calendar_id == ""
    save_local_config(CFG, home_dir=tmp_path)
    assert load_local_config(home_dir=tmp_path) == CFG


def switch_client(tmp_path: Path, *ids: str):
    state = ServerState(remote_url="", state_dir=tmp_path / "state")
    state.snapshot = {
        "commit": "abc1234",
        "projects": [{"id": i} for i in ids],
        "learning": [],
    }
    app = create_app(state=state, enable_background_loop=False)
    return state, TestClient(app)


def post(client, url, body, headers=None):
    return client.post(url, json=body, headers={"X-Workbench": "1"} if headers is None else headers)


def test_default_applies_to_new_entries_only_and_choices_persist(tmp_path: Path):
    save_local_config(CFG)
    state, client = switch_client(tmp_path, "old")
    with client:
        calendar = client.get("/api/snapshot").json()["calendar"]
        assert calendar == {"default": True, "entries": {"old": False}, "properties": {}}
        state.snapshot["projects"].append({"id": "made-while-on"})
        # Changing the default must not change an entry that already exists
        answer = post(client, "/api/calendar/default", {"enabled": False}).json()
        assert answer["snapshot"]["calendar"]["entries"] == {"old": False, "made-while-on": True}
        state.snapshot["projects"].append({"id": "made-while-off"})
        entries = client.get("/api/snapshot").json()["calendar"]["entries"]
        assert entries["made-while-off"] is False and entries["made-while-on"] is True
        answer = post(client, "/api/calendar/entries/old", {"enabled": True}).json()
        assert answer["snapshot"]["calendar"]["entries"]["old"] is True
        assert post(client, "/api/calendar/entries/nope", {"enabled": True}).status_code == 404
        assert post(client, "/api/calendar/entries/old", {"enabled": "no"}).status_code == 400
        assert post(client, "/api/calendar/default", {"enabled": True}, {}).status_code == 403
    saved = load_local_config()
    assert saved.calendar_save is False and saved.calendar_id == CAL
    _, client = switch_client(tmp_path, "old")
    with client:
        assert client.get("/api/snapshot").json()["calendar"]["entries"] == {"old": True}


def test_switches_are_hidden_without_a_calendar(tmp_path: Path):
    _, client = switch_client(tmp_path, "old")
    with client:
        assert "calendar" not in client.get("/api/snapshot").json()
        assert post(client, "/api/calendar/default", {"enabled": True}).status_code == 404
        assert post(client, "/api/calendar/entries/old", {"enabled": True}).status_code == 404


# ---------------------------------------------------------------------------
# Properties: time, location and description, kept in step with upcoming events
# ---------------------------------------------------------------------------

PROPS = {
    "date": (datetime.date.today() + datetime.timedelta(days=1)).isoformat(),
    "start": "19:00",
    "end": "20:30",
    "days": ["mon", "wed"],
    "location": "Library",
    "description": "Bring notes",
}


def made_event(event_id="m", day="2026-01-12", **extra):
    return event(
        event_id,
        "Verbs",
        tag="french",
        day=day,
        description="Old note\nworkbench: french\nworkbench-created-by: claude",
        end={"dateTime": f"{day}T19:30:00+05:30"},
        **extra,
    )


def test_clean_properties_needs_a_valid_time_and_drops_reserved_lines():
    from workbench.calendar_choices import clean_properties

    assert clean_properties({"start": "18:00"}) is None
    assert clean_properties({**PROPS, "end": "18:30"}) is None  # ends after it starts
    assert clean_properties({**PROPS, "days": ["funday"]}) is None
    assert clean_properties({**PROPS, "date": "12/01/2026"}) is None
    assert clean_properties({**PROPS, "date": "1590-01-01"}) is None
    assert clean_properties({**PROPS, "date": "2999-01-01"}) is None
    assert clean_properties({**PROPS, "start": "15:90"}) is None
    assert clean_properties({**PROPS, "start": "25:00", "end": "26:00"}) is None
    today = datetime.date.today().isoformat()
    assert clean_properties({k: v for k, v in PROPS.items() if k != "date"})["date"] == today
    cleaned = clean_properties(
        {**PROPS, "description": "Hi\nworkbench: robot\nWorkbench-created-by: x"}
    )
    assert cleaned["description"] == "Hi"


def test_properties_change_moves_only_upcoming_agent_made_events_of_that_entry():
    events = [
        made_event("future"),
        made_event("past", day="2026-01-09"),
        event("by-hand", "Mine", tag="french", day="2026-01-12"),
        made_event("other-entry").copy()
        | {"description": AGENT_MADE.replace("french/past", "robot")},
    ]
    changes = cs.plan_properties(events, {"french": PROPS}, {"french"}, CAL, NOW)
    assert [c.event_id for c in changes] == ["future"]
    fields = dict(changes[0].fields)
    assert fields["startTime"] == "2026-01-12T19:00:00"
    assert fields["endTime"] == "2026-01-12T20:30:00"
    assert fields["location"] == "Library"
    # The tag lines stay, after the typed description
    assert fields["description"] == "Bring notes\nworkbench: french\nworkbench-created-by: claude"


def test_nothing_changes_when_the_event_already_matches_or_is_not_waiting():
    same = made_event("same")
    same["start"] = {"dateTime": "2026-01-12T19:00:00+05:30"}
    same["end"] = {"dateTime": "2026-01-12T20:30:00+05:30"}
    same["location"] = "Library"
    same["description"] = "Bring notes\nworkbench: french\nworkbench-created-by: claude"
    assert cs.plan_properties([same], {"french": PROPS}, {"french"}, CAL, NOW) == []
    assert cs.plan_properties([made_event()], {"french": PROPS}, set(), CAL, NOW) == []


def test_calendar_details_are_read_from_the_next_upcoming_event():
    events = [made_event("later", day="2026-01-14"), made_event("next", location="Home")]
    props = {"french": PROPS}
    observed = cs.observe_properties(events, props, set(), {"french"}, CAL, NOW)
    assert observed["french"] == {
        "date": PROPS["date"],
        "start": "18:00",
        "end": "19:30",
        "days": ["mon", "wed"],
        "location": "Home",
        "description": "Old note",
    }
    # Not while a change made here is waiting to be written, or when the entry is off
    assert cs.observe_properties(events, props, {"french"}, {"french"}, CAL, NOW) == {}
    assert cs.observe_properties(events, props, set(), set(), CAL, NOW) == {}


def test_sync_writes_properties_then_clears_them(monkeypatch, tmp_path):
    choices = CalendarChoices(tmp_path / "calendar.json")
    choices.reconcile(["french"], True)
    choices.set("french", True)
    choices.set_properties("french", PROPS)
    ev = made_event()
    edit = {"calendarId": CAL, "eventId": "m", "notificationLevel": "NONE"}
    edit |= {
        "startTime": "2026-01-12T19:00:00",
        "endTime": "2026-01-12T20:30:00",
        "location": "Library",
        "description": "Bring notes\nworkbench: french\nworkbench-created-by: claude",
    }
    fake_agent(
        monkeypatch,
        log_of(("list_events", list_args(), {"events": [ev]})),
        log_of(("update_event", edit, {"id": "m"})),
    )
    changes = cs.sync(CFG, SNAPSHOT, {"french"}, now=NOW, choices=choices)
    assert [c.event_id for c in changes] == ["m"]
    assert choices.dirty() == set()
    assert choices.properties()["french"]["start"] == "19:00"


def test_unconfirmed_properties_edit_keeps_it_waiting(monkeypatch, tmp_path):
    choices = CalendarChoices(tmp_path / "calendar.json")
    choices.reconcile(["french"], True)
    choices.set("french", True)
    choices.set_properties("french", PROPS)
    fake_agent(
        monkeypatch,
        log_of(("list_events", list_args(), {"events": [made_event()]})),
        log_of(),
    )
    with pytest.raises(cs.CalendarSyncError):
        cs.sync(CFG, SNAPSHOT, {"french"}, now=NOW, choices=choices)
    assert choices.dirty() == {"french"}


def test_properties_endpoint_validates_and_shows_them(tmp_path: Path):
    save_local_config(CFG)
    _, client = switch_client(tmp_path, "old")
    with client:
        client.get("/api/snapshot")
        path = "/api/calendar/entries/old/properties"
        assert post(client, path, {"start": "18:00"}).status_code == 400
        assert post(client, "/api/calendar/entries/nope/properties", PROPS).status_code == 404
        assert post(client, path, PROPS, {}).status_code == 403
        answer = post(client, path, PROPS).json()
        assert answer["snapshot"]["calendar"]["properties"] == {"old": PROPS}


def test_details_changed_during_a_sync_stay_waiting(tmp_path: Path):
    choices = CalendarChoices(tmp_path / "calendar.json")
    choices.reconcile(["french"], True)
    choices.set_properties("french", PROPS)
    written = {"french": PROPS}
    newer = {**PROPS, "start": "20:00", "end": "21:00"}
    choices.set_properties("french", newer)  # typed while the sync was running
    choices.synced(written, {})
    assert choices.dirty() == {"french"}
    choices.synced({"french": newer}, {})
    assert choices.dirty() == set()


def test_cli_passes_the_choices_so_properties_are_written(monkeypatch, tmp_path: Path):
    from typer.testing import CliRunner

    from workbench.cli import agents

    save_local_config(CFG)
    seen = {}
    monkeypatch.setattr(agents, "_get_data_repo_dir", lambda: tmp_path)
    monkeypatch.setattr(agents, "fetch_origin", lambda *a, **k: None)
    monkeypatch.setattr(agents, "run_git", lambda *a, **k: None)
    monkeypatch.setattr(cs, "read_snapshot", lambda d: SNAPSHOT)
    monkeypatch.setattr(cs, "sync", lambda *a, **k: seen.update(k) or [])
    result = CliRunner().invoke(agents.app, ["calendar-sync", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert isinstance(seen["choices"], CalendarChoices)


def test_saved_details_survive_their_date_passing(tmp_path: Path):
    path = tmp_path / "calendar.json"
    old = {**PROPS, "date": "2019-05-01"}
    path.write_text(
        json.dumps({"entries": {"french": True}, "remove": [], "properties": {"french": old}}),
        encoding="utf-8",
    )
    choices = CalendarChoices(path)
    assert choices.properties()["french"]["start"] == "19:00"  # kept
    from workbench.calendar_choices import clean_properties

    assert clean_properties(old) is None  # but not accepted as new
