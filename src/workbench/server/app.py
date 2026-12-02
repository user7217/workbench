"""FastAPI application serving the Workbench JSON API, background sync loop, and static UI."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from workbench.calendar_choices import CalendarChoices, clean_properties
from workbench.calendar_sync import CalendarSyncWorker
from workbench.config import get_workbench_dir, load_local_config, save_local_config
from workbench.discovery.github import run_github_discovery
from workbench.server.agent_api import create_agent_app
from workbench.server.agent_socket import AgentSocketServer, agent_socket_settings_from_env
from workbench.server.http_checks import read_json_object as _read_json_object
from workbench.server.http_checks import require_write_headers as _require_write_headers
from workbench.server.sync import ServerState
from workbench.server.writes import (
    WriteError,
    add_learning_item,
    add_project_item,
    delete_project_item,
    dismiss_suggestion,
    keep_suggestion,
    move_learning_item,
    move_project_item,
    set_project_parent,
    set_today,
    set_today_enabled,
    update_learning_fields,
    update_learning_item_fields,
    update_learning_item_status,
    update_learning_path_status,
    update_project_fields,
    update_project_item_fields,
    update_project_item_status,
    update_project_status,
)

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
# The built UI in a source checkout (editable installs and the demo)
DEFAULT_WEB_DIST = REPO_ROOT / "web" / "dist"
# The built UI shipped inside an installed wheel (see packaging/hatch_build.py)
PACKAGED_WEB_DIST = Path(__file__).resolve().parent.parent / "web_dist"


def _default_web_dist() -> Path:
    """WORKBENCH_WEB_DIST if set, else the UI inside the package, else the checkout's web/dist."""
    configured = os.environ.get("WORKBENCH_WEB_DIST")
    if configured:
        return Path(configured)
    if (PACKAGED_WEB_DIST / "index.html").is_file():
        return PACKAGED_WEB_DIST
    return DEFAULT_WEB_DIST


def _allowed_hosts() -> list[str]:
    """Host names the server answers to, from WORKBENCH_ALLOWED_HOSTS (comma-separated); empty = any."""
    raw = os.environ.get("WORKBENCH_ALLOWED_HOSTS", "")
    return [h.strip() for h in raw.split(",") if h.strip()]


async def _read_status_body(request: Request) -> Any:
    """Return body["status"] from a JSON object body, or raise 400."""
    body = await _read_json_object(request)
    if "status" not in body:
        raise HTTPException(status_code=400, detail="Missing 'status' field in body")
    return body["status"]


def _write_response(state: ServerState, snapshot: dict[str, Any], **extra: Any) -> JSONResponse:
    return JSONResponse(
        content={"ok": True, "snapshot": snapshot, "status": state.get_status_dict(), **extra}
    )


async def _run_body_write(
    request: Request,
    state: ServerState,
    write_fn: Callable[..., Any],
    *ids: str,
) -> JSONResponse:
    """Shared handler for body-carrying writes: write_fn(state, *ids, body) -> snapshot.

    add_project_item/add_learning_item return (snapshot, item_id); the id is added to the response.
    """
    _require_write_headers(request)
    body = await _read_json_object(request)
    try:
        result = await asyncio.to_thread(write_fn, state, *ids, body)
    except WriteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    if isinstance(result, tuple):
        snapshot, item_id = result
        return _write_response(state, snapshot, item_id=item_id)
    return _write_response(state, result)


async def _run_status_write(
    request: Request,
    state: ServerState,
    write_fn: Callable[..., dict[str, Any]],
    *ids: str,
) -> JSONResponse:
    """Shared handler for status write endpoints: headers, body, threaded write, error mapping."""
    _require_write_headers(request)
    new_status = await _read_status_body(request)
    try:
        updated_snapshot = await asyncio.to_thread(write_fn, state, *ids, new_status)
    except WriteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return _write_response(state, updated_snapshot)


def create_app(
    state: ServerState | None = None,
    poll_seconds: float | None = None,
    web_dist: Path | None = None,
    enable_background_loop: bool = True,
) -> FastAPI:
    """Create and configure the Workbench FastAPI server application."""
    if state is None:
        remote_url = os.environ.get("WORKBENCH_DATA_REMOTE", "")
        branch = os.environ.get("WORKBENCH_BRANCH", "main")
        state_dir = Path(os.environ.get("WORKBENCH_STATE_DIR", "/tmp/workbench-server-state"))
        owners_env = os.environ.get("WORKBENCH_GITHUB_OWNERS", "")
        owners = [o.strip() for o in owners_env.split(",") if o.strip()]
        gh_token = os.environ.get("WORKBENCH_GITHUB_READ_TOKEN") or None
        gh_base = os.environ.get("WORKBENCH_GITHUB_API_BASE", "https://api.github.com")
        state = ServerState(
            remote_url=remote_url,
            state_dir=state_dir,
            branch=branch,
            github_owners=owners,
            github_read_token=gh_token,
            github_api_base=gh_base,
        )

    interval = (
        poll_seconds
        if poll_seconds is not None
        else float(os.environ.get("WORKBENCH_POLL_SECONDS", "600"))
    )
    dist_dir = web_dist if web_dist is not None else _default_web_dist()
    # The restricted agent API on a Unix socket, only when WORKBENCH_AGENT_SOCKET is set
    agent_socket = agent_socket_settings_from_env()

    @contextlib.asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        # On startup, load snapshot.json if present, then sync immediately
        state.load_snapshot_from_disk()
        if state.remote_url:
            await asyncio.to_thread(state.sync_once)

        stop_event = asyncio.Event()
        bg_task: asyncio.Task | None = None

        def _run_discovery_locked() -> None:
            with state._repo_lock:
                run_github_discovery(
                    state.repo_dir,
                    state.github_owners,
                    state.github_read_token,
                    state.branch,
                    state.github_api_base,
                    state.work_root,
                    state.env,
                )

        async def _poll_loop() -> None:
            last_gh_discovery = 0.0
            loop = asyncio.get_running_loop()
            while not stop_event.is_set():
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=interval)
                    break
                except TimeoutError:
                    pass
                if not state.remote_url:
                    continue
                # One failed iteration must never end the loop, or the server silently stops syncing.
                try:
                    await asyncio.to_thread(state.sync_once)
                    now = loop.time()
                    if state.github_owners and (now - last_gh_discovery) >= 86400:
                        last_gh_discovery = now
                        await asyncio.to_thread(_run_discovery_locked)
                        await asyncio.to_thread(state.sync_once)
                except Exception:
                    logger.exception("Workbench poll iteration failed; will retry next interval")

        # Same process and ServerState as the dashboard: agent writes take the same repo lock
        agent_server: AgentSocketServer | None = None
        if agent_socket is not None:
            agent_server = AgentSocketServer(create_agent_app(state), agent_socket)
            await agent_server.start()

        if enable_background_loop and interval > 0:
            bg_task = asyncio.create_task(_poll_loop())

        calendar_worker: CalendarSyncWorker | None = None
        local_cfg = load_local_config()
        if local_cfg.calendar_id:
            state.calendar_save = local_cfg.calendar_save
            state.calendar_choices = CalendarChoices(get_workbench_dir() / "calendar.json")
        if enable_background_loop and local_cfg.calendar_id:
            calendar_worker = CalendarSyncWorker(
                local_cfg,
                state.get_snapshot_dict,
                state.calendar_choices,
                state.state_dir / "calendar-synced",
            )
            calendar_worker.start()

        try:
            yield
        finally:
            stop_event.set()
            if calendar_worker:
                calendar_worker.stop()
            if bg_task:
                bg_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bg_task
            if agent_server is not None:
                await agent_server.stop()

    # No CORSMiddleware: the API is same-origin only
    app = FastAPI(title="Workbench Server", lifespan=lifespan)
    app.state.workbench = state
    allowed_hosts = _allowed_hosts()
    if allowed_hosts:
        # Rejects requests whose Host is not on the list, so a web page that rebinds its own
        # domain to 127.0.0.1 (DNS rebinding) cannot read or edit a localhost dashboard
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.get("/api/snapshot")
    async def get_snapshot() -> dict[str, Any]:
        return state.get_snapshot_dict()

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        return state.get_status_dict()

    @app.post("/api/sync")
    async def trigger_sync(request: Request) -> dict[str, Any]:
        _require_write_headers(request)
        ok = await asyncio.to_thread(state.sync_once, True)
        return {
            "ok": ok,
            "status": state.get_status_dict(),
        }

    @app.post("/api/projects/{project_id}/status")
    async def post_project_status(project_id: str, request: Request) -> JSONResponse:
        return await _run_status_write(request, state, update_project_status, project_id)

    @app.post("/api/projects/{project_id}/items/{item_id}/status")
    async def post_project_item_status(
        project_id: str, item_id: str, request: Request
    ) -> JSONResponse:
        return await _run_status_write(
            request, state, update_project_item_status, project_id, item_id
        )

    @app.post("/api/learning/{path_id}/status")
    async def post_learning_path_status(path_id: str, request: Request) -> JSONResponse:
        return await _run_status_write(request, state, update_learning_path_status, path_id)

    @app.post("/api/learning/{path_id}/items/{item_id}/status")
    async def post_learning_item_status(
        path_id: str, item_id: str, request: Request
    ) -> JSONResponse:
        return await _run_status_write(
            request, state, update_learning_item_status, path_id, item_id
        )

    # Text field edits (only listed keys; "" clears an optional field)
    @app.post("/api/projects/{project_id}/fields")
    async def post_project_fields(project_id: str, request: Request) -> JSONResponse:
        return await _run_body_write(request, state, update_project_fields, project_id)

    @app.post("/api/projects/{project_id}/items/{item_id}/fields")
    async def post_project_item_fields(
        project_id: str, item_id: str, request: Request
    ) -> JSONResponse:
        return await _run_body_write(
            request, state, update_project_item_fields, project_id, item_id
        )

    @app.post("/api/learning/{path_id}/fields")
    async def post_learning_fields(path_id: str, request: Request) -> JSONResponse:
        return await _run_body_write(request, state, update_learning_fields, path_id)

    @app.post("/api/learning/{path_id}/items/{item_id}/fields")
    async def post_learning_item_fields(
        path_id: str, item_id: str, request: Request
    ) -> JSONResponse:
        return await _run_body_write(request, state, update_learning_item_fields, path_id, item_id)

    # Project structure edits
    @app.post("/api/projects/{project_id}/items")
    async def post_project_item_add(project_id: str, request: Request) -> JSONResponse:
        return await _run_body_write(request, state, add_project_item, project_id)

    @app.post("/api/projects/{project_id}/items/{item_id}/move")
    async def post_project_item_move(
        project_id: str, item_id: str, request: Request
    ) -> JSONResponse:
        return await _run_body_write(request, state, move_project_item, project_id, item_id)

    # Learning structure: add a topic or a subtopic at any depth (same body as project items),
    # reorder topics (the study order) and subtopics among their siblings
    @app.post("/api/learning/{path_id}/items")
    async def post_learning_item_add(path_id: str, request: Request) -> JSONResponse:
        return await _run_body_write(request, state, add_learning_item, path_id)

    @app.post("/api/learning/{path_id}/items/{item_id}/move")
    async def post_learning_item_move(path_id: str, item_id: str, request: Request) -> JSONResponse:
        return await _run_body_write(request, state, move_learning_item, path_id, item_id)

    @app.post("/api/projects/{project_id}/items/{item_id}/delete")
    async def post_project_item_delete(
        project_id: str, item_id: str, request: Request
    ) -> JSONResponse:
        return await _run_body_write(request, state, delete_project_item, project_id, item_id)

    @app.post("/api/projects/{project_id}/parent")
    async def post_project_parent(project_id: str, request: Request) -> JSONResponse:
        return await _run_body_write(request, state, set_project_parent, project_id)

    # Suggestions inbox: keep adds the suggestion to the tree (response carries item_id)
    @app.post("/api/projects/{project_id}/suggestions/{suggestion_id}/keep")
    async def post_suggestion_keep(
        project_id: str, suggestion_id: str, request: Request
    ) -> JSONResponse:
        return await _run_body_write(request, state, keep_suggestion, project_id, suggestion_id)

    @app.post("/api/projects/{project_id}/suggestions/{suggestion_id}/dismiss")
    async def post_suggestion_dismiss(
        project_id: str, suggestion_id: str, request: Request
    ) -> JSONResponse:
        return await _run_body_write(request, state, dismiss_suggestion, project_id, suggestion_id)

    # Today's Work: replaces the stored list of chosen roots (today.yaml); 403 while turned off
    @app.post("/api/today")
    async def post_today(request: Request) -> JSONResponse:
        return await _run_body_write(request, state, set_today)

    # Today's Work on/off switch (`enabled` in today.yaml); always allowed
    @app.post("/api/today/enabled")
    async def post_today_enabled(request: Request) -> JSONResponse:
        return await _run_body_write(request, state, set_today_enabled)

    # Calendar switches, kept on this computer (not in the data repo)
    async def _read_switch(request: Request) -> bool:
        _require_write_headers(request)
        enabled = (await _read_json_object(request)).get("enabled")
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=400, detail="'enabled' must be true or false")
        if state.calendar_choices is None:
            raise HTTPException(status_code=404, detail="No calendar is set up")
        return enabled

    # "Save to calendar": the starting choice for new projects and learning paths
    @app.post("/api/calendar/default")
    async def post_calendar_default(request: Request) -> JSONResponse:
        enabled = await _read_switch(request)
        state.get_snapshot_dict()  # entries that exist now keep the old default
        save_local_config(dataclasses.replace(load_local_config(), calendar_save=enabled))
        state.calendar_save = enabled
        return _write_response(state, state.get_snapshot_dict())

    @app.post("/api/calendar/entries/{entry_id}")
    async def post_calendar_entry(entry_id: str, request: Request) -> JSONResponse:
        enabled = await _read_switch(request)
        if entry_id not in state.get_snapshot_dict()["calendar"]["entries"]:
            raise HTTPException(status_code=404, detail="Unknown project or learning path")
        state.calendar_choices.set(entry_id, enabled)
        return _write_response(state, state.get_snapshot_dict())

    # Properties (time, days, location, description): written to the entry's upcoming events
    @app.post("/api/calendar/entries/{entry_id}/properties")
    async def post_calendar_properties(entry_id: str, request: Request) -> JSONResponse:
        _require_write_headers(request)
        body = await _read_json_object(request)
        if state.calendar_choices is None:
            raise HTTPException(status_code=404, detail="No calendar is set up")
        if entry_id not in state.get_snapshot_dict()["calendar"]["entries"]:
            raise HTTPException(status_code=404, detail="Unknown project or learning path")
        props = clean_properties(body)
        if props is None:
            raise HTTPException(
                status_code=400,
                detail="Needs a start and end time (HH:MM, ending after it starts)",
            )
        state.calendar_choices.set_properties(entry_id, props)
        return _write_response(state, state.get_snapshot_dict())

    # Serve built UI static files if web/dist exists
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and dist_dir.resolve() in candidate.parents:
                return FileResponse(str(candidate))
            # The page names its scripts and styles by content hash. If a browser kept an old
            # copy of the page it would keep loading the old UI after an update, so the page
            # itself is always checked with the server (the hashed files under /assets may be
            # cached freely).
            return FileResponse(str(dist_dir / "index.html"), headers={"Cache-Control": "no-cache"})
    else:
        logger.warning(
            "Web UI not found at %s (no index.html); serving the API only. "
            "Build it with `cd web && npm run build` or set WORKBENCH_WEB_DIST.",
            dist_dir,
        )

    return app


app = create_app()
