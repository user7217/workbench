"""End to end: the MCP connector's tools change the dashboard through its real agent socket.

The dashboard server runs with WORKBENCH_AGENT_SOCKET set, and the connector's tools (without the
OAuth layer, which is covered in test_mcp_auth) talk to it only through that Unix socket, as they do
on the home server. Every change must land on the remote as a `web(...)` commit.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from test_agent_api import _seed_state
from test_server import _remote_head, _remote_yaml

from workbench.mcp.client import AgentClient
from workbench.mcp.server import build_server
from workbench.server.app import create_app

ROVER = "projects/demo-nested-rover/project.yaml"


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A directory with a short path: Unix socket paths are limited to about 100 bytes."""
    with tempfile.TemporaryDirectory(prefix="wbe-") as d:
        yield Path(d)


async def _call(client: Client, tool: str, **args: Any) -> tuple[bool, str]:
    async with client:
        result = await client.call_tool(tool, args, raise_on_error=False)
    return result.is_error, result.content[0].text


async def test_connector_tools_change_the_dashboard_through_the_socket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_dir: Path
) -> None:
    state, laptop_data = _seed_state(tmp_path, monkeypatch)
    sock = short_dir / "agent.sock"
    monkeypatch.setenv("WORKBENCH_AGENT_SOCKET", str(sock))
    monkeypatch.setenv("WORKBENCH_AGENT_SOCKET_UID", str(os.getuid()))
    monkeypatch.setenv("WORKBENCH_AGENT_SOCKET_GID", str(os.getgid()))
    app = create_app(state=state, enable_background_loop=False)

    with TestClient(app) as dashboard:
        mcp = Client(build_server(AgentClient(sock)))

        is_error, text = await _call(mcp, "list_projects")
        assert not is_error and "demo-nested-rover" in text

        # A chat describes what happened, and gets the item and the version to save against
        is_error, text = await _call(mcp, "find_items", text="the local EKF converges now")
        assert not is_error and "Local EKF (ekf-local)" in text
        found = re.search(r"demo-nested-rover: .*version (\w+)", text)
        assert found, text

        # An update and a new item in one commit
        is_error, text = await _call(
            mcp,
            "save_changes",
            card_id="demo-nested-rover",
            version=found[1],
            changes=[
                {
                    "item_id": "ekf-local",
                    "status": "done",
                    "notes": "Converges in the field test.",
                },
                {"name": "Wheel slip detection", "parent_id": "navigation"},
            ],
        )
        assert not is_error, text
        assert "Field Trials (field-trials)" in text  # open and linked to what was finished
        assert _remote_head(laptop_data)[0] == (
            "web(demo-nested-rover): add wheel-slip-detection; status done, notes: ekf-local; "
            "ekf done"
        )

        is_error, text = await _call(
            mcp, "suggest_item", project_id="demo-nested-rover", name="Battery telemetry"
        )
        assert not is_error, text
        assert _remote_head(laptop_data)[0].startswith("web(demo-nested-rover): suggest")

        # The dashboard's refusal reaches the model, and nothing is committed: the card has
        # changed since the version this save is based on
        head = _remote_head(laptop_data)[1]
        late = {
            "card_id": "demo-nested-rover",
            "version": found[1],
            "changes": [{"item_id": "testing", "status": "in_progress"}],
        }
        is_error, text = await _call(mcp, "save_changes", **late)
        assert is_error and "ekf-local: status not_started -> done" in text
        assert _remote_head(laptop_data)[1] == head

        # Create, fill, delete and restore a learning path
        is_error, text = await _call(mcp, "create_card", kind="learning", name="Tyre models")
        assert not is_error, text
        version = re.search(r"version (\w+)", text)[1]
        is_error, text = await _call(
            mcp,
            "save_changes",
            card_id="tyre-models",
            version=version,
            changes=[
                {"name": "Slip", "new_id": "slip"},
                {"name": "Slip ratio", "parent_id": "slip"},
            ],
        )
        assert not is_error, text
        is_error, text = await _call(mcp, "delete_card", card_id="tyre-models", name="Tyre models")
        assert not is_error and "can be restored until" in text
        assert (await _call(mcp, "show_card", card_id="tyre-models"))[0]
        is_error, text = await _call(mcp, "restore_deleted", card_id="tyre-models")
        assert not is_error, text
        is_error, text = await _call(mcp, "show_card", card_id="tyre-models")
        assert not is_error and "Slip ratio (slip-ratio)" in text

        # The dashboard itself sees every change in its one snapshot
        snap = dashboard.get("/api/snapshot").json()
        assert any(p["id"] == "demo-nested-rover" for p in snap["projects"])

    rover = _remote_yaml(laptop_data, ROVER)
    build = rover["phases"][0]
    navigation = build["components"][0]
    ekf_local = navigation["components"][0]["components"][0]
    assert ekf_local["status"] == "done"
    assert ekf_local["notes"] == "Converges in the field test."
    assert any(c["name"] == "Wheel slip detection" for c in navigation["components"])
    assert [s["name"] for s in rover.get("suggestions", [])] == ["Battery telemetry"]
    assert not sock.exists()
