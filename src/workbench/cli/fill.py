"""The `fill` command: fill cards from their repositories with the AI chosen in `workbench ai`."""

from __future__ import annotations

import datetime
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import typer

from workbench import commitmsg
from workbench.agents import card_filler, updater
from workbench.agents.card_filler import Card
from workbench.agents.repo_facts import facts_for, local_repos_by_root
from workbench.cli._common import (
    _fail,
    _get_data_repo_dir,
    _open_project_worktree,
    _push_worktree,
)
from workbench.cli.agents import updater_lock
from workbench.config import (
    WorkbenchLocalConfig,
    get_workbench_dir,
    is_ai_excluded,
    load_local_config,
)
from workbench.discovery.register import load_existing_projects
from workbench.edits import EditError
from workbench.gitops import GitError, fetch_origin, remove_worktree, run_git
from workbench.yamlio import dump_yaml_roundtrip, load_yaml_roundtrip

app = typer.Typer()

SCAN_LIMIT = 5  # cards the daily scan fills in one run, so a first import stays affordable
AT_ONCE = 3  # AI calls running side by side
OPEN_STATUSES = ("active", "planned", "paused")

Project = dict[str, Any]
Draft = Card | str  # a card to write, or why there is none


@app.command("fill")
def cmd_fill(
    project_ids: list[str] = typer.Argument(
        None, help="Cards to fill; without any, choose from the blank ones"
    ),
    archived: bool = typer.Option(False, "--archived", help="Also list archived blank cards"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the result; change nothing"),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Add every new area to a card that has items, without asking"
    ),
) -> None:
    """Fill cards from the README, file names and commits of their repos.

    A blank card gets a description, areas and parts. A card that has items keeps all of them:
    it gets a description if it has none, and each new area is offered first.
    """
    cfg = load_local_config()
    _require_ai(cfg)
    projects = _projects(cfg)
    if unknown := [pid for pid in project_ids or [] if pid not in projects]:
        _fail(f"no project with id '{unknown[0]}' exists.")
    chosen = project_ids or _choose_blank(cfg, projects, archived)
    if not chosen:
        return
    typer.echo(f"Reading {len(chosen)} card(s) from their repos, about 20 seconds each...")
    failed = 0
    for project_id, draft in _drafts(cfg, [projects[pid] for pid in dict.fromkeys(chosen)]):
        if isinstance(draft, str):
            typer.echo(f"{project_id}: {draft}", err=True)
            failed += 1
            continue
        has_items = not card_filler.is_blank(projects[project_id])
        if dry_run or has_items:
            _show(project_id, draft)
        if dry_run:
            continue
        if has_items and not yes:
            draft.areas = [
                a for a in draft.areas if typer.confirm(f"Add '{a.name}'?", default=True)
            ]
        typer.echo(f"{project_id}: {_save(project_id, draft)}")
    if failed:
        raise typer.Exit(code=1)


def fill_new_cards(cfg: WorkbenchLocalConfig) -> list[str]:
    """Fill active blank cards on the daily scan (fill_new_cards = true); returns a line for each."""
    if not cfg.fill_new_cards or not cfg.updater_command.strip():
        return []
    if not updater.command_available(cfg.updater_command):
        return [f"skipped: '{cfg.updater_command.split()[0]}' was not found"]
    now = time.time()
    tried_path = get_workbench_dir() / "fill-tried.json"
    tried = card_filler.recently_tried(tried_path, now)
    waiting = [
        project
        for project_id, project in _projects(cfg).items()
        if project["status"] == "active" and project_id not in tried and _can_fill(cfg, project)
    ]
    lines = []
    for project_id, draft in _drafts(cfg, waiting[:SCAN_LIMIT]):
        result = draft if isinstance(draft, str) else _save(project_id, draft, blank_only=True)
        if not result.startswith("failed"):  # a failure, such as an expired login, is retried daily
            card_filler.record_tried(tried_path, project_id, now)
        lines.append(f"{project_id}: {result}")
    return lines


def _require_ai(cfg: WorkbenchLocalConfig) -> None:
    if not cfg.updater_command.strip():
        _fail("no AI is chosen. Choose one with `workbench ai`.")
    if not updater.command_available(cfg.updater_command):
        program = cfg.updater_command.split()[0]
        _fail(f"'{program}' is not installed. Choose another AI with `workbench ai`.")


def _projects(cfg: WorkbenchLocalConfig) -> dict[str, Project]:
    """Every project on the dashboard now, by id."""
    data_dir = _get_data_repo_dir()
    fetch_origin(data_dir, branch=cfg.branch)
    run_git(["reset", "--hard", f"origin/{cfg.branch}"], cwd=data_dir, check=False)
    projects = load_existing_projects(data_dir)
    return {pid: project.model_dump(mode="json") for pid, project in projects.items()}


def _can_fill(cfg: WorkbenchLocalConfig, project: Project) -> bool:
    return (
        card_filler.is_blank(project)
        and bool(project["repos"])
        and not is_ai_excluded(cfg, project["id"], project["repos"])
    )


def _choose_blank(
    cfg: WorkbenchLocalConfig, projects: dict[str, Project], archived: bool
) -> list[str]:
    """Ask which blank cards to fill."""
    blank = [p for p in projects.values() if _can_fill(cfg, p)]
    listed = [p for p in blank if archived or p["status"] in OPEN_STATUSES]
    hidden = len(blank) - len(listed)
    if hidden:
        typer.echo(f"{hidden} archived or done card(s) are blank too: add --archived to list them.")
    if not listed:
        typer.echo("No blank cards to fill.")
        return []
    for number, project in enumerate(listed, start=1):
        typer.echo(f"{number:3}. {project['id']} ({project['status']})")
    answer = typer.prompt(
        "Fill which? (numbers such as 1,3 or 'all'; Enter for none)", default="", show_default=False
    )
    if answer.strip().lower() == "all":
        return [p["id"] for p in listed]
    numbers = answer.replace(",", " ").split()
    if bad := [n for n in numbers if not n.isdigit() or not 1 <= int(n) <= len(listed)]:
        _fail(f"'{bad[0]}' is not a number from the list.")
    return [listed[int(n) - 1]["id"] for n in numbers]


def _drafts(cfg: WorkbenchLocalConfig, projects: list[Project]) -> Iterator[tuple[str, Draft]]:
    """What the AI would add to each project, in order; a few run side by side."""
    if not projects:
        return
    local = local_repos_by_root(cfg)
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        results = pool.map(lambda project: _draft(cfg, project, local), projects)
        for project, draft in zip(projects, results, strict=True):
            yield project["id"], draft


def _draft(cfg: WorkbenchLocalConfig, project: Project, local: dict[str, Path]) -> Draft:
    if is_ai_excluded(cfg, project["id"], project["repos"]):
        return "skipped: kept away from the AI (`workbench ai` changes that)"
    facts = facts_for(project["repos"], local, cfg)
    if facts is None:
        return "skipped: its repo could not be read, or is empty"
    try:
        reply = updater.run_agent(cfg.updater_command, card_filler.build_prompt(project, facts))
        card = card_filler.only_missing(project, card_filler.parse_reply(reply))
    except updater.UpdaterError as exc:
        return f"failed: {exc}"
    if not card.areas and not card.description:
        return "nothing to add: the repo says too little, or the card has it all"
    return card


def _show(project_id: str, card: Card) -> None:
    typer.echo(f"\n{project_id}")
    if card.description:
        typer.echo(f"  {card.description}")
    for area in card.areas:
        typer.echo(f"  {area.name}: {area.summary}")
        for part in area.parts:
            typer.echo(f"    [{part['status']}] {part['name']} ({part['evidence']})")
    for reason in card.skipped:
        typer.echo(f"  left out {reason}")


def _save(project_id: str, card: Card, blank_only: bool = False) -> str:
    """Write the card in one commit; returns what happened. One failed card never stops the rest."""
    try:
        return _write_card(project_id, card, blank_only)
    except (typer.Exit, GitError, EditError) as exc:
        return f"failed: {exc or 'see the error above'}"


def _write_card(project_id: str, card: Card, blank_only: bool) -> str:
    with updater_lock():
        data_dir, wt_dir, target = _open_project_worktree("fill", project_id)
        try:
            doc = load_yaml_roundtrip(target)
            if blank_only and not card_filler.is_blank(doc):
                return "skipped: it got items in the meantime"
            today = datetime.date.today().isoformat()
            card = card_filler.only_missing(doc, card)
            added = card_filler.apply_card(doc, project_id, card, today)
            if not added and not card.description:
                return "nothing added"
            dump_yaml_roundtrip(doc, target)
            summary = "Filled the card from its repository" if added else "Added a description"
            sha = _push_worktree(
                wt_dir,
                commitmsg.build_message("update", summary, project_id),
                allow_removals=False,
                mark_seen=False,
                llm_review=False,
                announce=False,
                fetched=True,
            )
        finally:
            if wt_dir.exists():
                remove_worktree(data_dir, wt_dir)
    what = f"{added} item(s) added" if added else "description added"
    return f"{what} (undo: workbench undo {(sha or '')[:8]})"
