"""The claude.ai connector's MCP tools, against a fake agent API (no network, no dashboard)."""

from __future__ import annotations

import json
import socketserver
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client

from workbench.mcp.client import AgentApiError, AgentClient
from workbench.mcp.outline import (
    MAX_LINES,
    format_card,
    format_found,
    format_index,
    format_item,
    format_saved,
)
from workbench.mcp.server import build_server

PROJECT: dict[str, Any] = {
    "id": "robot-arm",
    "name": "Robot arm",
    "status": "active",
    "description": "A six-axis arm",
    "uses_phases": True,
    "phases": [
        {
            "id": "build",
            "name": "Build",
            "status": "in_progress",
            "components": [
                {
                    "id": "gripper",
                    "name": "Gripper",
                    "status": "done",
                    "summary": "Two-finger gripper",
                    "notes": "Works up to 2 kg; " + "x" * 400,
                    "depends_on": ["frame"],
                    "components": [
                        {"id": "gripper-pads", "name": "Gripper pads", "status": "not_started"}
                    ],
                },
                {"id": "frame", "name": "Frame", "status": "done"},
            ],
        }
    ],
    "topics": [],
    "suggestions": [{"id": "add-camera", "name": "Add a camera", "under": "build"}],
}
LEARNING: dict[str, Any] = {
    "id": "ros2",
    "name": "ROS 2",
    "status": "active",
    "topics": [
        {
            "id": "nodes",
            "name": "Nodes",
            "status": "done",
            "notes": "Can write a publisher",
            "subtopics": [
                {
                    "id": "qos",
                    "name": "QoS",
                    "status": "in_progress",
                    "subtopics": [
                        {"id": "reliability", "name": "Reliability", "status": "done"},
                        {
                            "id": "deadline",
                            "name": "Deadline",
                            "status": "not_started",
                            "depends_on": ["reliability"],
                        },
                    ],
                }
            ],
        }
    ],
}
INDEX = {
    "projects": [
        {"id": "robot-arm", "name": "Robot arm", "status": "active"},
        {"id": "arm-sim", "name": "Arm sim", "status": "planned", "parent": "robot-arm"},
    ],
    "learning": [
        {"id": "ros2", "name": "ROS 2", "status": "active", "updated_at": "2026-12-09T10:00:00Z"}
    ],
    "bin": [{"kind": "project", "id": "old-arm", "name": "Old arm", "days_left": 12}],
}
FOUND = {
    "cards": [
        {
            "id": "robot-arm",
            "name": "Robot arm",
            "kind": "project",
            "status": "active",
            "version": "abc1234567",
            "updated_at": "2026-12-09T10:00:00Z",
        }
    ],
    "matches": [
        {
            "card": "robot-arm",
            "id": "gripper",
            "name": "Gripper",
            "status": "in_progress",
            "path": ["Robot arm", "Build"],
            "summary": "Two-finger gripper",
            "notes": "Slips when wet. " + "x" * 400,
        },
        {"card": "robot-arm", "id": "", "name": "Robot arm", "status": "active", "path": []},
    ],
    "linked": [
        {
            "card": "robot-arm",
            "id": "frame",
            "name": "Frame",
            "status": "done",
            "relation": "needs",
            "of": "gripper",
        }
    ],
}
SAVED = {
    "ok": True,
    "commit": "abcdef1234567890",
    "version": "def7654321",
    "applied": [
        {"id": "gripper", "name": "Gripper", "did": "status done, notes", "old_notes": "y" * 300},
        {"id": "pads", "name": "Pads", "did": "added", "under": "gripper", "old_notes": "short"},
    ],
    "parents": [{"id": "build", "status": "done"}],
    "still_open": [{"id": "wiring", "name": "Wiring", "status": "in_progress"}],
}


class FakeAgentApi:
    """Answers like the dashboard's agent API and records every request."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, Any] | None, str | None]] = []
        self.fail: dict[str, tuple[int, Any]] = {}  # path suffix -> (status, body)

    def handle(self, method: str, path: str, body: dict[str, Any] | None, header: str | None):
        self.requests.append((method, path, body, header))
        for suffix, (status, payload) in self.fail.items():
            if path.endswith(suffix):
                return status, payload
        if method == "GET":
            if path == "/agent/v1/index":
                return 200, INDEX
            about = {"version": "abc1234567", "updated_at": "2026-12-09T10:00:00Z"}
            if path == "/agent/v1/cards/robot-arm":
                return 200, {"id": "robot-arm", "kind": "project", **about, "card": PROJECT}
            if path == "/agent/v1/cards/ros2":
                return 200, {"id": "ros2", "kind": "learning", **about, "card": LEARNING}
            return 404, {"detail": f"Not found: {path.rsplit('/', 1)[-1]}"}
        ok = {"ok": True, "commit": "abcdef1234567890"}
        if path.endswith("/find"):
            return 200, FOUND
        if path.endswith("/changes"):
            return 200, SAVED
        if path.endswith("/cards"):
            return 200, {**ok, "id": "new-card", "version": "abc1234567"}
        if path.endswith("/items/gripper/delete"):
            return 200, {**ok, "removed": ["gripper", "gripper-pads"]}
        if path.endswith("/delete"):
            return 200, {**ok, "purge_at": "2027-01-20T10:00:00Z", "detached": ["arm-sim"]}
        return 200, ok

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            status, payload = self.handle(
                request.method, request.url.path, body, request.headers.get("X-Workbench")
            )
            return httpx.Response(status, json=payload)

        return httpx.MockTransport(handler)


@pytest.fixture
def api() -> FakeAgentApi:
    return FakeAgentApi()


@pytest.fixture
def mcp_client(api: FakeAgentApi):
    return Client(build_server(AgentClient(transport=api.transport())))


async def _call(client: Client, tool: str, **args: Any) -> tuple[bool, str]:
    async with client:
        result = await client.call_tool(tool, args, raise_on_error=False)
    return result.is_error, result.content[0].text


# --- the tool list ---


async def test_only_the_intended_tools_are_exposed(mcp_client: Client) -> None:
    async with mcp_client:
        tools = {t.name: t for t in await mcp_client.list_tools()}
    kinds = {
        name: "read"
        if t.annotations.read_only_hint
        else "delete"
        if t.annotations.destructive_hint
        else "write"
        for name, t in tools.items()
    }
    assert kinds == {
        "list_projects": "read",
        "find_items": "read",
        "show_card": "read",
        "save_changes": "write",
        "suggest_item": "write",
        "create_card": "write",
        "delete_card": "delete",
        "delete_item": "delete",
        "restore_deleted": "write",
    }
    for tool in tools.values():
        assert tool.description and len(tool.description) > 40, tool.name


# --- reads ---


async def test_list_projects(mcp_client: Client, api: FakeAgentApi) -> None:
    is_error, text = await _call(mcp_client, "list_projects")
    assert not is_error
    assert "- robot-arm: Robot arm [active]" in text
    assert "- arm-sim: Arm sim [planned] (part of robot-arm)" in text
    assert "- ros2: ROS 2 [active] 2026-12-09" in text
    assert "- old-arm: Old arm (project, 12 days left)" in text
    assert api.requests[0][3] == "1"  # the X-Workbench header the agent API requires


async def test_find_items(mcp_client: Client, api: FakeAgentApi) -> None:
    is_error, text = await _call(mcp_client, "find_items", text="the gripper slips")
    assert not is_error, text
    assert api.requests[-1][1:3] == ("/agent/v1/find", {"text": "the gripper slips"})
    assert "robot-arm: Robot arm [active] project, version abc1234567" in text
    assert "[in_progress] Gripper (gripper) in robot-arm: Robot arm > Build" in text
    assert "x" * 400 in text  # notes are given in full, since a save replaces them
    # Read from the linked item's side: the gripper needs the frame
    assert "[done] Frame (frame) in robot-arm: needed by gripper" in text

    await _call(mcp_client, "find_items", text="slips", card_id="robot-arm")
    assert api.requests[-1][2] == {"text": "slips", "card_id": "robot-arm"}
    assert "No item matches" in format_found({"matches": []})


async def test_show_card_lists_open_items_and_counts_the_rest(mcp_client: Client) -> None:
    is_error, text = await _call(mcp_client, "show_card", card_id="robot-arm")
    assert not is_error
    assert "Project: Robot arm (robot-arm) [active], version abc1234567" in text
    assert "Items, 4 parts, 2 done" in text
    assert "- [in_progress] Build (build)" in text
    # A finished item is only counted, unless something open is still inside it
    assert "Frame (frame)" not in text and "(+1 done, not listed)" in text
    assert "  - [done] Gripper (gripper)\n    - [not_started] Gripper pads (gripper-pads)" in text
    assert "Works up to 2 kg" not in text
    assert "1 suggestion(s)" in text and "Add a camera (add-camera) under build" in text

    _, text = await _call(mcp_client, "show_card", card_id="ros2")
    assert "Learning path: ROS 2 (ros2)" in text
    assert "- [done] Nodes (nodes)" in text  # the first level is always listed


async def test_show_card_shows_one_item_in_full(mcp_client: Client) -> None:
    is_error, text = await _call(mcp_client, "show_card", card_id="robot-arm", item_id="gripper")
    assert not is_error, text
    assert "[done] Gripper (gripper)\npart of: [in_progress] Build (build)" in text
    assert "x" * 400 in text
    assert "needs: [done] Frame (frame)" in text
    assert "- [not_started] Gripper pads (gripper-pads)" in text
    _, text = await _call(mcp_client, "show_card", card_id="ros2", item_id="reliability")
    assert "needed by: [not_started] Deadline (deadline)" in text

    is_error, text = await _call(mcp_client, "show_card", card_id="robot-arm", item_id="nope")
    assert is_error and "no item 'nope'" in text


# --- writes ---


async def test_save_changes_sends_everything_at_once(mcp_client: Client, api: FakeAgentApi) -> None:
    changes = [
        {"item_id": "gripper", "status": "done", "notes": ""},
        {"name": "Pads", "parent_id": "gripper", "new_id": "pads", "depends_on": ["frame"]},
    ]
    is_error, text = await _call(
        mcp_client, "save_changes", card_id="robot-arm", version="abc1234567", changes=changes
    )
    assert not is_error, text
    # Fields that were not given are left out; an empty string is kept, since it clears
    assert [(m, p, b) for m, p, b, _ in api.requests] == [
        (
            "POST",
            "/agent/v1/cards/robot-arm/changes",
            {"version": "abc1234567", "changes": changes},
        )
    ]
    assert "Saved to robot-arm (commit abcdef1). Version is now def7654321." in text
    assert "- Pads (pads): added under gripper" in text
    assert "- build followed its parts: done" in text
    assert "y" * 300 in text and "short" not in text  # only long replaced notes are repeated
    assert "- [in_progress] Wiring (wiring)" in text


async def test_suggest_item(mcp_client: Client, api: FakeAgentApi) -> None:
    is_error, text = await _call(
        mcp_client, "suggest_item", project_id="robot-arm", name="Add a camera", under="build"
    )
    assert not is_error and "inbox" in text
    assert api.requests[-1][1:3] == (
        "/agent/v1/projects/robot-arm/suggestions",
        {"name": "Add a camera", "under": "build"},
    )


async def test_create_delete_and_restore(mcp_client: Client, api: FakeAgentApi) -> None:
    is_error, text = await _call(mcp_client, "create_card", kind="learning", name="Statics")
    assert not is_error and "learning path new-card" in text and "version abc1234567" in text
    is_error, text = await _call(mcp_client, "delete_card", card_id="robot-arm", name="Robot arm")
    assert not is_error and "until 2027-01-20" in text and "arm-sim" in text
    is_error, text = await _call(
        mcp_client, "delete_item", card_id="robot-arm", item_id="gripper", name="Gripper"
    )
    assert not is_error and "and the 1 item(s) in it" in text
    await _call(mcp_client, "restore_deleted", card_id="robot-arm")
    is_error, text = await _call(
        mcp_client, "restore_deleted", card_id="robot-arm", item_id="gripper"
    )
    assert not is_error and "Restored robot-arm/gripper" in text
    assert [(p, b) for _, p, b, _ in api.requests] == [
        ("/agent/v1/cards", {"kind": "learning", "name": "Statics"}),
        ("/agent/v1/cards/robot-arm/delete", {"name": "Robot arm"}),
        ("/agent/v1/cards/robot-arm/items/gripper/delete", {"name": "Gripper"}),
        ("/agent/v1/cards/robot-arm/restore", {}),
        ("/agent/v1/cards/robot-arm/items/gripper/restore", {}),
    ]


def test_a_save_without_a_commit_says_so() -> None:
    assert "no commit" in format_saved("robot-arm", {"commit": None})


# --- validation and error mapping ---

SAVE = {"card_id": "robot-arm", "version": "abc1234567"}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("show_card", {"card_id": "../etc"}),
        ("show_card", {"card_id": "Robot-Arm"}),
        ("show_card", {"card_id": "robot-arm", "item_id": "a/b"}),
        ("find_items", {"text": ""}),
        ("find_items", {"text": "x" * 2001}),
        ("save_changes", {**SAVE, "changes": []}),
        ("save_changes", {**SAVE, "changes": [{"item_id": "a", "status": "finished"}]}),
        ("save_changes", {**SAVE, "changes": [{"item_id": "a", "rename_to": "b"}]}),
        ("save_changes", {**SAVE, "changes": [{"item_id": "a", "notes": "n" * 1001}]}),
        ("save_changes", {**SAVE, "changes": [{"name": "x" * 81}]}),
        ("save_changes", {**SAVE, "changes": [{"name": "x"}] * 41}),
        ("save_changes", {**SAVE, "version": "latest", "changes": [{"name": "x"}]}),
        ("save_changes", {"card_id": "robot-arm", "changes": [{"name": "x"}]}),
        ("create_card", {"kind": "list", "name": "x"}),
        ("delete_card", {"card_id": "robot-arm"}),
        ("delete_item", {"card_id": "robot-arm", "item_id": "gripper"}),
        ("list_projects", {"command": "rm -rf /"}),
    ],
)
async def test_invalid_input_is_refused_before_any_call(
    mcp_client: Client, api: FakeAgentApi, tool: str, args: dict[str, Any]
) -> None:
    is_error, _ = await _call(mcp_client, tool, **args)
    assert is_error
    assert api.requests == []


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (404, {"detail": "Unknown item 'nope'"}, "Not found: Unknown item 'nope'"),
        (409, {"detail": "The project changed; reload"}, "Conflict: The project changed; reload"),
        (403, {"detail": "Learning paths are read-only here"}, "Not allowed: Learning paths"),
        (
            422,
            {"detail": [{"loc": ["body", "status"], "msg": "Input should be 'done'"}]},
            "Invalid input: status: Input should be 'done'",
        ),
        (500, "boom", "Dashboard error 500: boom"),
    ],
)
async def test_agent_api_errors_reach_the_model(
    mcp_client: Client, api: FakeAgentApi, status: int, body: Any, expected: str
) -> None:
    api.fail["/changes"] = (status, body)
    is_error, text = await _call(
        mcp_client, "save_changes", **SAVE, changes=[{"item_id": "nope", "status": "done"}]
    )
    assert is_error
    assert expected in text


async def test_unreachable_dashboard_is_a_clear_error() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no socket", request=request)

    client = Client(build_server(AgentClient(transport=httpx.MockTransport(refuse))))
    is_error, text = await _call(client, "list_projects")
    assert is_error
    assert "not reachable" in text and "nothing was changed" in text


def test_client_checks_ids_itself() -> None:
    client = AgentClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    with pytest.raises(AgentApiError, match="Invalid card id"):
        client.card("../index")
    with pytest.raises(AgentApiError, match="Invalid item id"):
        client.delete("robot-arm", "a%2Fb", "x")
    with pytest.raises(AgentApiError, match="Invalid card id"):
        client.restore("a/../b", None)


# --- over a real Unix socket ---


class _UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


@pytest.fixture
def socket_api() -> Iterator[tuple[Path, FakeAgentApi]]:
    fake = FakeAgentApi()

    class Handler(BaseHTTPRequestHandler):
        def _respond(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else None
            status, payload = fake.handle(method, self.path, body, self.headers.get("X-Workbench"))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
            self._respond("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._respond("POST")

        def log_message(self, *args: Any) -> None:
            pass

    # Unix socket paths are limited to about 100 bytes, so not under pytest's tmp_path
    with tempfile.TemporaryDirectory(prefix="wbm-") as d:
        path = Path(d) / "agent.sock"
        server = _UnixHTTPServer(str(path), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield path, fake
        finally:
            server.shutdown()
            server.server_close()


async def test_tools_over_a_unix_socket(socket_api: tuple[Path, FakeAgentApi]) -> None:
    path, fake = socket_api
    client = Client(build_server(AgentClient(path)))
    is_error, text = await _call(client, "show_card", card_id="robot-arm", item_id="gripper")
    assert not is_error and "Gripper (gripper)" in text
    change = {"item_id": "frame", "status": "parked"}
    is_error, text = await _call(client, "save_changes", **SAVE, changes=[change])
    assert not is_error, text
    assert fake.requests[-1] == (
        "POST",
        "/agent/v1/cards/robot-arm/changes",
        {"version": "abc1234567", "changes": [change]},
        "1",
    )


# --- outline edge cases ---


def test_outlines_tolerate_sparse_data() -> None:
    assert "(none)" in format_index({})
    assert "(none yet" in format_card({"card": {"id": "p", "name": "P", "status": "planned"}})
    assert format_card({}) and format_item({}, "x") is None


def test_a_big_card_stays_short_and_counts_what_it_leaves_out() -> None:
    def item(name: str, status: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
        return {"id": name, "name": name, "status": status, "components": parts}

    phases = [
        item(
            f"p{p}",
            "in_progress",
            [
                item(
                    f"p{p}-c{c}", "not_started", [item(f"p{p}-c{c}-{n}", "done", []) for n in "ab"]
                )
                for c in range(10)
            ],
        )
        for p in range(20)
    ]
    text = format_card({"card": {"id": "big", "name": "Big", "status": "active", "phases": phases}})
    lines = text.splitlines()
    assert len(lines) <= MAX_LINES + 10
    assert "Items, 620 parts, 400 done" in text
    # Every phase is there; the ones that did not fit say how much is in them
    assert all(any(f"(p{p})" in line for line in lines) for p in range(20))
    assert "(p19) (+30 parts, 20 done; not listed)" in text
