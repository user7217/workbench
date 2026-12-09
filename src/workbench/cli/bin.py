"""The bin commands: delete, restore, bin (list) and bin empty.

A deleted project or learning path moves to bin/ in workbench-data (see workbench.bin) and is
permanently deleted once its purge date has passed.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from workbench import bin as wbbin
from workbench.cli._common import (
    _fail,
    _get_data_repo_dir,
    _open_fresh_worktree,
    _push_worktree,
    entity_file,
)
from workbench.config import load_local_config
from workbench.edits import EditError
from workbench.gitops import GitError, fetch_origin, remove_worktree, run_git
from workbench.yamlio import load_yaml_roundtrip, to_plain_python

app = typer.Typer()
bin_app = typer.Typer(
    invoke_without_command=True,
    help="List the bin: deleted projects and learning paths awaiting permanent deletion.",
)


def _label(kind: str) -> str:
    return "project" if kind == "project" else "learning path"


def _push(wt_dir: Path, message: str) -> str:
    """Quick-path push of a bin change (no LLM review: no new text); returns the short sha."""
    sha = _push_worktree(
        wt_dir,
        message,
        allow_removals=True,
        mark_seen=False,
        llm_review=False,
        announce=False,
        fetched=True,
    )
    return (sha or "")[:8]


@app.command("delete")
def cmd_delete(
    entity_id: str = typer.Argument(..., help="Project or learning path id"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation"),
) -> None:
    """Move a project or learning path to the bin (permanently deleted after the retention days).

    Child projects are detached, learning paths' related_projects and Today entries pointing
    at it are removed, and a project's repos are kept out of discovery.
    """
    cfg = load_local_config()
    data_dir, wt_dir = _open_fresh_worktree("delete", entity_id)
    try:
        found = entity_file(wt_dir, entity_id)
        if found is None:
            _fail(f"no project or learning path with id '{entity_id}' exists.")
        kind = found[0]
        if not yes:
            typer.confirm(
                f"Move {_label(kind)} '{entity_id}' to the bin? It is permanently deleted after "
                f"{cfg.bin_retention_days} days.",
                abort=True,
            )
        result = wbbin.move_to_bin(wt_dir, kind, entity_id, retention_days=cfg.bin_retention_days)
        sha = _push(wt_dir, wbbin.delete_message(result))
    finally:
        if wt_dir.exists():
            remove_worktree(data_dir, wt_dir)
    detached = f"; detached: {', '.join(result.detached)}" if result.detached else ""
    typer.echo(
        f"Moved {entity_id} to the bin (permanently deleted after {result.purge_at[:10]})"
        f"{detached} ({sha})"
    )


def _write_restore_baseline(wt_dir: Path, kind: str, entity_id: str) -> None:
    """Keep the restored file's origin as stored (the push pipeline treats it as a new file)."""
    target = wt_dir / wbbin.KIND_DIRS[kind] / entity_id / wbbin.MAIN_FILES[kind]
    plain = to_plain_python(load_yaml_roundtrip(target))
    if not isinstance(plain, dict):
        return
    (wt_dir / ".git_wb_baseline.json").write_text(
        json.dumps(
            {
                "rel_path": target.relative_to(wt_dir).as_posix(),
                "updated": plain.get("updated"),
                "origin": plain.get("origin"),
            }
        ),
        encoding="utf-8",
    )


@app.command("restore")
def cmd_restore(
    ref: str = typer.Argument(
        ..., help="An id (its newest bin entry) or a bin entry name <id>--<stamp>"
    ),
) -> None:
    """Move a project or learning path back out of the bin.

    A restored child project keeps its parent link only if that parent and item still exist.
    Today entries, related_projects and detached children are not put back.
    """
    data_dir, wt_dir = _open_fresh_worktree("restore", "bin")
    try:
        try:
            entry = wbbin.find_entry(wt_dir, ref)
            result = wbbin.restore_entry(wt_dir, entry.kind, entry.entry)
        except EditError as exc:
            _fail(
                f"{exc}."
                if exc.status_code != 404
                else f"no bin entry '{ref}' (see `workbench bin`)."
            )
        _write_restore_baseline(wt_dir, result.kind, result.id)
        sha = _push(wt_dir, wbbin.restore_message(result))
    finally:
        if wt_dir.exists():
            remove_worktree(data_dir, wt_dir)
    if result.dropped_link:
        parent, under = result.dropped_link
        typer.echo(f"Note: '{parent}/{under}' no longer exists; {result.id} is top-level now.")
    typer.echo(f"Restored {result.id} from the bin ({sha})")


@bin_app.callback()
def cmd_bin(ctx: typer.Context) -> None:
    """List the bin, newest first: kind, id, name, deletion and purge dates, days left."""
    if ctx.invoked_subcommand is not None:
        return
    data_dir = _get_data_repo_dir()
    cfg = load_local_config()
    try:
        fetch_origin(data_dir, branch=cfg.branch)
        run_git(["reset", "--hard", f"origin/{cfg.branch}"], cwd=data_dir, check=False)
    except GitError:
        pass
    entries = wbbin.list_entries(data_dir)
    if not entries:
        typer.echo("The bin is empty.")
        return
    now = wbbin.utc_now()
    for e in entries:
        left = wbbin.days_left(e.purge_at, now)
        typer.echo(
            f"{e.kind} {e.id} {e.name} deleted {wbbin.format_utc(e.deleted_at)[:10]} "
            f"purge {wbbin.format_utc(e.purge_at)[:10]} ({left} days left)"
        )


@bin_app.command("empty")
def cmd_bin_empty(
    all_entries: bool = typer.Option(
        False, "--all", help="Permanently delete every entry, not only expired ones"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation (--all)"),
) -> None:
    """Permanently delete the bin entries past their purge date (or all of them with --all)."""
    cfg = load_local_config()
    data_dir, wt_dir = _open_fresh_worktree("bin-empty", "all" if all_entries else "expired")
    try:
        now = wbbin.utc_now()
        pending = wbbin.list_entries(wt_dir) if all_entries else wbbin.expired_entries(wt_dir, now)
        if not pending:
            typer.echo(
                "The bin is empty." if all_entries else "No bin entries past their purge date."
            )
            return
        noun = "entry" if len(pending) == 1 else "entries"
        if all_entries and not yes:
            typer.confirm(
                f"Permanently delete {len(pending)} bin {noun}? This cannot be undone "
                "(git history keeps them).",
                abort=True,
            )
        if all_entries:
            gone = wbbin.purge_all(wt_dir)
            message = wbbin.purge_all_message(len(gone))
        else:
            gone = wbbin.purge_expired(wt_dir, now)
            message = wbbin.purge_expired_message(len(gone), cfg.bin_retention_days)
        sha = _push(wt_dir, message)
    finally:
        if wt_dir.exists():
            remove_worktree(data_dir, wt_dir)
    typer.echo(f"Purged {len(gone)} bin {noun} ({sha})")
