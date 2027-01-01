"""Headless per-message updater: a background agent records each message on the dashboard.

Flow (update_mode = "headless" in ~/.workbench/config.toml):

    Stop / AfterAgent hook (hooks.py)
        files or HEAD changed since the last message -> write a job file, start
        `workbench auto-update --job <file>` in the background, never block the session
    workbench auto-update (cli/agents.py)
        read the last exchange from the transcript, build a prompt with the project's numbered
        items and the repo changes (choices.py), run `updater_command` (prompt on stdin, JSON on
        stdout), check the reply, apply it in one worktree and push one `update(...)` commit

The agent gets no tools. It only answers with JSON: changes to items it picks by number, new
items, and suggestions for the inbox. Workbench checks and applies them itself, so the agent can
never touch code, rename or remove anything, and every change is one undoable commit.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workbench import edits
from workbench.agents.code_links import link_commits
from workbench.config import get_workbench_dir
from workbench.privacy import scan_text_value

# Set in the agent's environment so its own Stop hook never starts another update.
UPDATER_ENV_VAR = "WORKBENCH_UPDATER"

MAX_OPS = 6
MAX_SUGGESTIONS = 5
USER_CHARS = 4000
REPLY_CHARS = 8000
PREVIOUS_REPLY_CHARS = 3000
TRANSCRIPT_TAIL_BYTES = 4 * 1024 * 1024
SET_FIELDS = ("status", "notes", "summary")
ADD_FIELDS = ("under", "name", "status", "summary", "notes", "depends_on")


class UpdaterError(RuntimeError):
    """The updater could not produce or apply a plan; the message says why."""


# ---------------------------------------------------------------------------
# The last exchange of the session
# ---------------------------------------------------------------------------


@dataclass
class Exchange:
    user: str
    reply: str
    previous_reply: str = ""


# Harness wrappers that are not part of what the user wrote.
_WRAPPER_RE = re.compile(
    r"<(system-reminder|local-command-caveat|local-command-stdout|local-command-stderr)>.*?</\1>",
    re.DOTALL,
)


def _clean(text: str) -> str:
    return _WRAPPER_RE.sub("", text).strip()


def _content_text(content: Any) -> tuple[str, bool]:
    """(text of a message's content, whether it carries tool results)."""
    if isinstance(content, str):
        return content, False
    if not isinstance(content, list):
        return "", False
    texts: list[str] = []
    has_tool_result = False
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block.get("type") == "tool_result":
            has_tool_result = True
    return "\n".join(texts), has_tool_result


@dataclass
class _Turn:
    start: int
    user: str
    reply: list[str] = field(default_factory=list)


def read_claude_turns(transcript: Path, upto: int | None = None) -> list[_Turn]:
    """User turns (with the assistant text that followed each) from a Claude Code transcript.

    Reads only the last few MB. Tool results, meta entries, subagent (sidechain) entries and
    compaction summaries are not user turns. Turn.start is the byte offset of the user entry.
    """
    size = transcript.stat().st_size
    end = size if upto is None else min(upto + TRANSCRIPT_TAIL_BYTES, size)
    begin = max(0, (upto if upto is not None else size) - TRANSCRIPT_TAIL_BYTES)
    with transcript.open("rb") as fh:
        fh.seek(begin)
        data = fh.read(end - begin)
    offset = begin
    if begin > 0:
        # Skip the partial first line
        cut = data.find(b"\n") + 1
        offset += cut
        data = data[cut:]

    turns: list[_Turn] = []
    for raw in data.split(b"\n"):
        line_start = offset
        offset += len(raw) + 1
        try:
            entry = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain"):
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        text, has_tool_result = _content_text(message.get("content"))
        if entry.get("type") == "user":
            if has_tool_result or entry.get("isMeta") or entry.get("isCompactSummary"):
                continue
            text = _clean(text)
            if text:
                turns.append(_Turn(start=line_start, user=text))
        elif entry.get("type") == "assistant" and turns and text.strip():
            turns[-1].reply.append(text.strip())
    return turns


def exchange_from_hook(
    payload: dict[str, Any], transcript_size: int | None = None
) -> Exchange | None:
    """The message the hook fired for: Gemini sends it in the payload, Claude in a transcript.

    transcript_size is the transcript's size when the hook fired: the turn that started before
    it is the one to record, even if the job runs after later messages were written.
    """
    prompt = payload.get("prompt")
    response = payload.get("prompt_response")
    if isinstance(prompt, str) and isinstance(response, str) and prompt.strip():
        return Exchange(user=_clean(prompt), reply=response.strip())

    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path or not Path(path).is_file():
        return None
    turns = read_claude_turns(Path(path), upto=transcript_size)
    if transcript_size is not None:
        turns = [t for t in turns if t.start < transcript_size] or turns
    if not turns:
        return None
    last = turns[-1]
    reply = "\n\n".join(last.reply)
    last_message = payload.get("last_assistant_message")
    if isinstance(last_message, str) and last_message.strip() and last_message.strip() not in reply:
        reply = f"{reply}\n\n{last_message.strip()}".strip()
    previous = "\n\n".join(turns[-2].reply) if len(turns) > 1 else ""
    return Exchange(user=last.user, reply=reply, previous_reply=previous)


def cut(text: str, limit: int) -> str:
    """Keep the start and the end of a long text (the end of a reply holds its summary)."""
    if len(text) <= limit:
        return text
    head = int(limit * 0.4)
    tail = limit - head
    return f"{text[:head]}\n[... cut ...]\n{text[-tail:]}"


# ---------------------------------------------------------------------------
# Running the agent (what it is asked and how its reply is read: choices.py)
# ---------------------------------------------------------------------------


def command_available(command: str, env: dict[str, str] | None = None) -> bool:
    parts = shlex.split(command)
    if not parts:
        return False
    exe = parts[0]
    if os.path.isabs(exe):
        return os.access(exe, os.X_OK)
    return shutil.which(exe, path=(os.environ if env is None else env).get("PATH")) is not None


def run_agent(command: str, prompt: str, timeout_seconds: float = 180.0) -> str:
    """Run the updater command with the prompt on stdin, in an empty directory; return stdout."""
    parts = shlex.split(command)
    if not parts:
        raise UpdaterError("updater_command is empty")
    run_env = dict(os.environ)
    run_env[UPDATER_ENV_VAR] = "1"
    with tempfile.TemporaryDirectory(prefix="workbench-updater-") as tmp_dir:
        try:
            proc = subprocess.run(
                parts,
                input=prompt,
                text=True,
                capture_output=True,
                cwd=tmp_dir,
                env=run_env,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise UpdaterError(f"updater command timed out after {timeout_seconds:.0f}s") from exc
        except OSError as exc:
            raise UpdaterError(f"updater command failed to start: {exc}") from exc
    if proc.returncode != 0:
        output = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = f": {output[-1][:200]}" if output else ""
        raise UpdaterError(f"updater command exited with code {proc.returncode}{detail}")
    return proc.stdout


@dataclass
class Plan:
    """What to record: `set` and `add` operations, suggestions, and {commit: the item it built}."""

    summary: str
    ops: list[dict[str, Any]]
    suggestions: list[dict[str, Any]]
    commits: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Applying a plan
# ---------------------------------------------------------------------------


@dataclass
class Applied:
    changes: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    touched: list[str] = field(default_factory=list)


# Model limits (models.py), so an over-long text never fails the whole push
LIMITS = {"name": 80, "summary": 300, "notes": 1000}


def clean_text(value: Any, limit: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if limit is not None and len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def require_private(fields: dict[str, Any]) -> None:
    """Refuse a text the push's privacy scan would refuse, so only this one entry is lost."""
    for key, value in fields.items():
        if isinstance(value, str) and (issues := scan_text_value(value, key)):
            raise edits.EditError(f"its {key} contains {issues[0].pattern_type}")


def norm_name(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", name.lower()).split())


def known_names(doc: Any) -> set[str]:
    """Normalized names of every item and suggestion, so nothing is filed twice."""
    names: set[str] = set()

    def walk(node: Any) -> None:
        for child in edits.children(node, edits.ITEM_LIST_KEYS):
            if isinstance(child.get("name"), str):
                names.add(norm_name(child["name"]))
            walk(child)

    walk(doc)
    for sug in doc.get("suggestions") or []:
        if isinstance(sug, dict) and isinstance(sug.get("name"), str):
            names.add(norm_name(sug["name"]))
    return names


def _parent_id(value: Any, project_id: str, ids: set[str]) -> Any:
    """The `under` of an add or suggestion; the project's own id means the top level (None)."""
    if value == project_id and project_id not in ids:
        return None
    return value or None


def unknown_ids(doc: Any, project_id: str, plan: Plan) -> list[str]:
    """Ids the plan refers to that neither exist nor are added earlier in the same plan."""
    existing = edits.collect_item_ids(doc)
    ids = set(existing)
    unknown: list[str] = []

    def check(value: Any) -> None:
        if isinstance(value, str) and value and value not in ids and value not in unknown:
            unknown.append(value)

    for op in plan.ops:
        if op.get("op") == "set":
            check(op.get("item"))
        elif op.get("op") == "add":
            check(_parent_id(op.get("under"), project_id, existing))
            deps = op.get("depends_on")
            for dep in deps if isinstance(deps, list) else []:
                check(dep)
            if name := clean_text(op.get("name"), LIMITS["name"]):
                ids.add(edits.slug_for_item(name))
    for sug in plan.suggestions:
        check(_parent_id(sug.get("under"), project_id, existing))
    return unknown


def _apply_set(doc: Any, project_id: str, op: dict[str, Any], out: Applied) -> None:
    item = op.get("item")
    status = clean_text(op.get("status"))
    fields = {
        k: v for k in ("notes", "summary") if (v := clean_text(op.get(k), LIMITS[k])) is not None
    }
    edits.require_project_item(doc, project_id, item)
    if status is not None:
        edits.require_status(status, edits.PHASE_STATUSES)
    if status is None and not fields:
        raise edits.EditError("nothing to set")
    if status is not None:
        edits.set_project_item_status(doc, project_id, item, status)
    if fields:
        edits.set_project_item_fields(doc, project_id, item, fields)
    what = ", ".join(([status] if status else []) + [f"{k} updated" for k in fields])
    out.changes.append(f"{item}: {what}")
    out.touched.append(str(item))


def _apply_add(doc: Any, project_id: str, op: dict[str, Any], out: Applied) -> None:
    if "under" not in op:
        raise edits.EditError("'add' needs 'under' (an existing item, or null for the top level)")
    under = _parent_id(op["under"], project_id, edits.collect_item_ids(doc))
    if under is not None and not isinstance(under, str):
        raise edits.EditError("'under' must be an item id or null")
    name = clean_text(op.get("name"), LIMITS["name"]) or ""
    if norm_name(name) in known_names(doc):
        raise edits.EditError(f"an item named '{name}' already exists")
    deps = op.get("depends_on")
    new_id, _ = edits.add_project_item(
        doc,
        project_id,
        parent_id=under,
        name=name,
        status=clean_text(op.get("status")) or "not_started",
        summary=clean_text(op.get("summary"), LIMITS["summary"]) or "",
        notes=clean_text(op.get("notes"), LIMITS["notes"]) or "",
        # Only components can depend on others, so a top-level area drops them
        depends_on=(
            [d for d in deps if isinstance(d, str)] if under and isinstance(deps, list) else None
        ),
    )
    out.changes.append(f"add {new_id} under {under}" if under else f"add {new_id}")
    out.touched.append(under or new_id)


def apply_plan(doc: Any, project_id: str, plan: Plan, today: str) -> Applied:
    """Apply the plan to a round-trip project doc; an op that does not fit is skipped, not fatal."""
    out = Applied()
    for op in plan.ops:
        kind = op.get("op")
        unknown = set(op) - {"op", *(SET_FIELDS if kind == "set" else ADD_FIELDS), "item"}
        try:
            if unknown:
                raise edits.EditError(f"unexpected fields {sorted(unknown)}")
            require_private(op)
            if kind == "set":
                _apply_set(doc, project_id, op, out)
            elif kind == "add":
                _apply_add(doc, project_id, op, out)
            else:
                raise edits.EditError(f"unknown op {kind!r} (only set and add are allowed)")
        except (edits.EditError, TypeError, ValueError) as exc:
            out.skipped.append(
                f"{kind or '?'} {op.get('item') or op.get('name') or ''}: {exc}".strip()
            )
    for sug in plan.suggestions:
        name = clean_text(sug.get("name"), LIMITS["name"]) or ""
        under = _parent_id(sug.get("under"), project_id, edits.collect_item_ids(doc))
        under = under if isinstance(under, str) else None
        try:
            require_private({k: sug.get(k) for k in ("name", "summary")})
            if norm_name(name) in known_names(doc):
                raise edits.EditError("already on the dashboard")
            new_id = edits.add_suggestion(
                doc,
                project_id,
                name=name,
                summary=clean_text(sug.get("summary"), LIMITS["summary"]) or "",
                under=under,
                added=today,
            )
            out.changes.append(f"suggest {new_id}")
        except (edits.EditError, TypeError, ValueError) as exc:
            out.skipped.append(f"suggestion {name}: {exc}")
    for item_id, sha in link_commits(doc, plan.commits):
        out.changes.append(f"{item_id}: commit {sha[:7]}")
        out.touched.append(item_id)
    return out


def commit_scope_and_summary(project_id: str, plan: Plan, applied: Applied) -> tuple[str, str]:
    """Scope `<project>/<item>` when one item was touched, else `<project>`; the agent's summary."""
    touched = list(dict.fromkeys(applied.touched))
    scope = f"{project_id}/{touched[0]}" if len(touched) == 1 else project_id
    summary = plan.summary
    if not summary or scan_text_value(summary, "summary"):
        summary = "; ".join(applied.changes)
    return scope, summary[:100]


# ---------------------------------------------------------------------------
# Health: whether recent background updates work (they run unseen, so failures must surface)
# ---------------------------------------------------------------------------

HEALTH_NOTICE_SECONDS = 24 * 3600


def health_path(home_dir: Path | None = None, env: dict[str, str] | None = None) -> Path:
    return get_workbench_dir(home_dir=home_dir, env=env) / "updater-health.json"


def read_health(path: Path) -> dict[str, Any] | None:
    """{"failures", "since", "message"} while updates are failing, else None."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("failures"), int):
        return None
    return data


def record_failure(path: Path, message: str, now: str) -> None:
    previous = read_health(path) or {}
    data = {
        **previous,
        "failures": previous.get("failures", 0) + 1,
        "since": previous.get("since") or now,
        "message": message[:300],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def record_success(path: Path) -> None:
    path.unlink(missing_ok=True)


def failure_notice(path: Path, now: float) -> str | None:
    """A line for the user while updates fail, at most once a day."""
    data = read_health(path)
    if data is None or now - float(data.get("noticed_at") or 0) < HEALTH_NOTICE_SECONDS:
        return None
    path.write_text(json.dumps({**data, "noticed_at": now}), encoding="utf-8")
    count = data["failures"]
    times = "update" if count == 1 else f"{count} updates"
    return (
        f"Workbench: the last background {times} failed, so the dashboard is missing work "
        f"(since {str(data.get('since', ''))[:10]}). {str(data.get('message', '')).rstrip('.')}. "
        "Failed updates are tried again once one works."
    )


# ---------------------------------------------------------------------------
# Jobs (written by the hook, run by `workbench auto-update --job`)
# ---------------------------------------------------------------------------


def jobs_dir(home_dir: Path | None = None, env: dict[str, str] | None = None) -> Path:
    return get_workbench_dir(home_dir=home_dir, env=env) / "jobs"


def log_path(home_dir: Path | None = None, env: dict[str, str] | None = None) -> Path:
    return get_workbench_dir(home_dir=home_dir, env=env) / "logs" / "updater.log"


def workbench_command() -> list[str]:
    """How to run this same workbench: the binary itself when frozen (desktop app), else python -m."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, "-m", "workbench"]


# A failed job waits in the jobs folder and is tried again after the next update that works
MAX_RETRIES = 3
MAX_WAIT_SECONDS = 7 * 24 * 3600
# A job that never reported back (the computer was shut down) counts as failed after this
ABANDONED_SECONDS = 3600
RETRIES_PER_RUN = 20


def read_job(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def finish_job(path: Path, job: dict[str, Any], result: str, now: float) -> bool:
    """Drop a job that is done, keep one that failed for later; False when it was given up."""
    if not result.startswith("failed"):
        path.unlink(missing_ok=True)
        return True
    # The first failure is not a retry: it mostly means that no update works right now
    retries = job["retries"] + 1 if "retries" in job else 0
    first = job.get("first_failed_at", now)
    if retries >= MAX_RETRIES or now - first > MAX_WAIT_SECONDS:
        path.unlink(missing_ok=True)
        return False
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({**job, "retries": retries, "first_failed_at": first}), encoding="utf-8"
    )
    tmp.replace(path)
    return True


def waiting_jobs(folder: Path, now: float) -> list[Path]:
    """Jobs to try again: the least tried first, so one that never works holds up no other."""
    found = []
    for path in folder.glob("*.json"):
        job = read_job(path)
        try:
            written = path.stat().st_mtime
        except OSError:  # finished by another process meanwhile
            continue
        if job is not None and ("retries" in job or now - written > ABANDONED_SECONDS):
            found.append((job.get("retries", 0), job.get("first_failed_at", written), path))
    return [path for _, _, path in sorted(found)[:RETRIES_PER_RUN]]


def launch_update_job(
    job: dict[str, Any], home_dir: Path | None = None, env: dict[str, str] | None = None
) -> Path:
    """Write the job file and start `workbench auto-update --job` detached; returns the job path.

    The child's output goes to the updater log, so the hook returns at once.
    """
    path = jobs_dir(home_dir, env) / f"{int(time.time() * 1000)}-{secrets.token_hex(3)}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(job), encoding="utf-8")
    log = log_path(home_dir, env)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        subprocess.Popen(
            [*workbench_command(), "auto-update", "--job", str(path)],
            cwd=job.get("repo_top") or None,
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=None if env is None else dict(env),
        )
    return path
