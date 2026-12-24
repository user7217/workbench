"""The build so far (workbench.progress): counts, blocked and ready items, recent changes, and the
same summary from the server snapshot, the agent API and `workbench summary`."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from workbench.cli import app
from workbench.commitmsg import parse_message
from workbench.demo import init_demo_environment
from workbench.mcp.outline import format_card
from workbench.progress import History, build_progress, format_progress, read_history
from workbench.server.agent_api import create_agent_app
from workbench.server.sync import ServerState

WS = "demo-weather-station"


def _part(item_id: str, status: str, **extra: object) -> dict:
    return {"id": item_id, "name": item_id.title(), "status": status, **extra}


PROJECT = {
    "id": "arm",
    "name": "Arm",
    "status": "active",
    "phases": [
        _part(
            "build",
            "in_progress",
            components=[
                _part("frame", "done"),
                _part("motor", "in_progress", depends_on=["frame"]),
                _part(
                    "gripper",
                    "in_progress",
                    components=[_part("pads", "done"), _part("sensor", "not_started")],
                ),
                _part("teach", "not_started", depends_on=["motor", "frame"]),
                _part("cover", "parked", depends_on=["motor"]),
            ],
        )
    ],
}


def _history(*subjects: str) -> History:
    messages = [parse_message(s) for s in subjects]
    assert all(messages)
    return {"arm": [(f"2026-12-{24 - i}T10:00:00Z", m) for i, m in enumerate(messages) if m]}


def test_counts_the_smallest_items_and_sorts_open_ones_by_what_they_wait_for() -> None:
    progress = build_progress(PROJECT, {})
    # build and gripper only follow their parts, so they are not counted or listed
    assert progress["counts"] == {"done": 2, "in_progress": 1, "not_started": 2, "parked": 1}
    assert progress["total"] == 6
    assert [i["id"] for i in progress["working_on"]] == ["motor"]
    assert [i["id"] for i in progress["ready"]] == ["sensor"]
    assert progress["blocked"] == [
        {
            "id": "teach",
            "name": "Teach",
            "status": "not_started",
            "waits_for": [{"id": "motor", "name": "Motor", "status": "in_progress"}],
        }
    ]
    assert progress["recent"] == []


def test_recent_changes_read_as_news_and_leave_out_housekeeping() -> None:
    progress = build_progress(
        PROJECT,
        _history(
            "update(arm/motor): Motor turns under load",
            "edit(arm/frame): status done; build done",
            "edit(arm/motor): notes",
            "web(arm): add component sensor",
            "web(arm): add component gone",
            "update(arm): suggest cover",
            "update(arm/motor): Motor turns under load",
            "edit(arm): status in_progress, summary",
        ),
    )
    assert [r["text"] for r in progress["recent"]] == [
        "Motor turns under load",
        "Frame: done",
        "Added Sensor",
    ]


def test_an_empty_project_has_nothing_to_say() -> None:
    progress = build_progress({"id": "x", "name": "X", "phases": []}, {})
    assert progress["total"] == 0 and format_progress(progress) == []
    assert format_progress({}) == []  # an older dashboard sends no summary


@pytest.fixture
def demo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    info = init_demo_environment(tmp_path / "demo")
    monkeypatch.setenv("HOME", info["laptop_home"])
    return info


def test_server_agent_api_and_command_line_show_the_same_summary(
    demo: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    done = runner.invoke(app, ["set", WS, "radio-tx", "--status", "done"])
    assert done.exit_code == 0, done.output

    state = ServerState(remote_url=demo["remote_bare"], state_dir=tmp_path / "server")
    assert state.sync_once()
    progress = state.get_snapshot_dict()["progress"][WS]
    assert progress["recent"][0]["text"] == "Radio transmitter: done"
    # Both waited for the radio only; the watchdog had been started already
    assert "watchdog-supervisor" in [i["id"] for i in progress["working_on"]]
    assert [i["id"] for i in progress["ready"]] == ["radiation-shield"]
    assert [i["id"] for i in progress["blocked"]] == ["mast-clamp"]

    card = (
        TestClient(create_agent_app(state))
        .get(f"/agent/v1/cards/{WS}", headers={"X-Workbench": "1"})
        .json()
    )
    assert card["progress"] == progress
    lines = format_progress(progress)
    assert "\n".join(lines) in format_card(card)

    by_id = runner.invoke(app, ["summary", "--id", WS])
    assert by_id.exit_code == 0, by_id.output
    assert by_id.output.splitlines()[1:] == lines
    monkeypatch.chdir(Path(demo["code_dir"]) / "weather-station")
    assert runner.invoke(app, ["summary"]).output == by_id.output

    unknown = runner.invoke(app, ["summary", "--id", "nope"])
    assert unknown.exit_code == 0 and "unregistered" in unknown.output
    learning = runner.invoke(app, ["summary", "--id", "demo-signal-processing"])
    assert learning.exit_code == 1 and "learning path" in learning.output


def test_history_of_a_folder_without_git_is_empty(tmp_path: Path) -> None:
    assert read_history(tmp_path) == {}
