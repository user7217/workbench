"""Data-repo history commands: history, undo."""

from __future__ import annotations

import typer

from workbench import commitmsg
from workbench.cli._common import _get_data_repo_dir, _open_fresh_worktree, _push_worktree
from workbench.config import load_local_config
from workbench.gitops import fetch_origin, remove_worktree, run_git

app = typer.Typer()


@app.command("history")
def cmd_history(
    item_id: str | None = typer.Argument(None, help="Optional project or learning path ID"),
    limit: int = typer.Option(20, "-n", "--limit", help="Max commits to show"),
    kind: str | None = typer.Option(
        None,
        "--kind",
        help=f"Only these commit kinds, comma-separated ({', '.join(commitmsg.KINDS)})",
    ),
    project: str | None = typer.Option(
        None,
        "--project",
        help="Only commits scoped to this project (or learning/<id>), including its items",
    ),
) -> None:
    """Show recent data-repo commits, optionally filtered by kind and scope."""
    kinds: set[str] = set()
    if kind:
        kinds = {k.strip() for k in kind.split(",") if k.strip()}
        unknown = sorted(kinds - set(commitmsg.KINDS))
        if unknown:
            typer.echo(
                f"Error: unknown kind(s) {', '.join(unknown)} (choose from {', '.join(commitmsg.KINDS)}).",
                err=True,
            )
            raise typer.Exit(code=1)

    data_dir = _get_data_repo_dir()
    cfg = load_local_config()
    fetch_origin(data_dir, branch=cfg.branch)

    # The id's own folders, and its entries in the bin (<id>--<stamp>; ids never contain "--")
    paths = (
        [
            "--",
            f"projects/{item_id}",
            f"learning/{item_id}",
            f"bin/projects/{item_id}--*",
            f"bin/learning/{item_id}--*",
        ]
        if item_id
        else []
    )
    if not kinds and not project:
        args = ["log", f"origin/{cfg.branch}", f"-n{limit}", "--oneline", *paths]
        typer.echo(run_git(args, cwd=data_dir).stdout, nl=False)
        return

    # Filter on the parsed `<kind>(<scope>): ...` subject; legacy messages never match a filter.
    proc = run_git(["log", f"origin/{cfg.branch}", "--format=%h %s", *paths], cwd=data_dir)
    shown = 0
    for line in proc.stdout.splitlines():
        if shown >= limit:
            break
        _, _, subject = line.partition(" ")
        parsed = commitmsg.parse_message(subject)
        if parsed is None:
            continue
        if kinds and parsed.kind not in kinds:
            continue
        if project and not commitmsg.scope_matches(parsed.scope, project):
            continue
        typer.echo(line)
        shown += 1


@app.command("undo")
def cmd_undo(
    commit: str = typer.Argument(..., help="Commit SHA in workbench-data to revert"),
) -> None:
    """Revert a commit in workbench-data and push to origin/main.

    The result is checked like any other change, so an undo that would leave broken data (such as
    removing an item that another one needs by now) is refused.
    """
    data_dir, wt_dir = _open_fresh_worktree("undo", "commit")
    try:
        target = run_git(["log", "-1", "--format=%H%n%s", commit], cwd=wt_dir, check=False)
        if target.returncode != 0:
            typer.echo(f"Error reverting {commit}: unknown commit.", err=True)
            raise typer.Exit(code=2)
        full_sha, _, subject = target.stdout.strip().partition("\n")
        proc = run_git(["revert", "--no-commit", full_sha], cwd=wt_dir, check=False)
        if proc.returncode != 0:
            typer.echo(f"Error reverting {commit}: {proc.stderr.strip()}", err=True)
            raise typer.Exit(code=2)
        parsed = commitmsg.parse_message(subject)
        message = commitmsg.build_message(
            "undo", f"revert {full_sha[:8]} ({subject})", parsed.scope if parsed else None
        )
        new_sha = _push_worktree(
            wt_dir,
            message,
            allow_removals=True,
            mark_seen=False,
            llm_review=False,
            announce=False,
            fetched=True,
            by_hand=False,
        )
        if new_sha is None:
            typer.echo(f"Error reverting {commit}: nothing left to undo.", err=True)
            raise typer.Exit(code=2)
        typer.echo(f"Reverted {full_sha[:8]} -> pushed {new_sha[:8]}")
    finally:
        remove_worktree(data_dir, wt_dir)
