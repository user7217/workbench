"""The `ai` command: which AI does the background work, and what it may do (also asked in setup)."""

from __future__ import annotations

import typer

from workbench.agents.updater import command_available
from workbench.config import (
    DEFAULT_UPDATER_COMMAND,
    WorkbenchLocalConfig,
    load_local_config,
    save_local_config,
)

app = typer.Typer()


@app.command("ai")
def cmd_ai() -> None:
    """Choose the AI for background work, and what it may do."""
    cfg = load_local_config()
    ask_ai_settings(cfg)
    typer.echo(f"Saved to {save_local_config(cfg)}")


def ask_ai_settings(cfg: WorkbenchLocalConfig) -> None:
    """Ask the questions and change cfg; the current settings are the defaults."""
    typer.echo(
        "\nWorkbench can use an AI in the background to record work and fill new cards.\n"
        "  claude   Claude Haiku through Claude Code, with your own login\n"
        "  command  any program that reads a prompt on stdin and prints the answer\n"
        "  none     no background AI"
    )
    choice = typer.prompt("AI", default=_current_choice(cfg)).strip().lower()
    while choice not in ("claude", "command", "none"):
        choice = typer.prompt("Type claude, command or none").strip().lower()

    if choice == "none":
        cfg.updater_command = ""
        cfg.fill_new_cards = False
        if cfg.update_mode == "headless":
            cfg.update_mode = "session"
        return

    if choice == "claude":
        if _current_choice(cfg) != "claude":
            cfg.updater_command = DEFAULT_UPDATER_COMMAND
    else:
        current = cfg.updater_command if _current_choice(cfg) == "command" else None
        cfg.updater_command = typer.prompt("Command", default=current).strip()
    if not command_available(cfg.updater_command):
        typer.echo("Note: that program is not installed yet; nothing runs until it is.")

    headless = typer.confirm(
        "Record each coding message with it in the background? The message, the reply and the "
        "names of changed files are sent",
        default=cfg.update_mode == "headless",
    )
    if headless:
        cfg.update_mode = "headless"
    elif cfg.update_mode == "headless":
        cfg.update_mode = "session"
    cfg.fill_new_cards = typer.confirm(
        "Fill new blank cards with it on the daily scan? The README, planning files, file names, "
        "commit messages and TODO comments of the repo are sent",
        default=cfg.fill_new_cards,
    )
    excluded = typer.prompt(
        "Repos to keep away from it (owner/name, comma-separated; 'none' for no repo)",
        default=", ".join(cfg.ai_exclude) or "none",
    )
    names = [name.strip() for name in excluded.split(",")]
    cfg.ai_exclude = [name for name in names if name and name.lower() != "none"]


def _current_choice(cfg: WorkbenchLocalConfig) -> str:
    command = cfg.updater_command.split()
    if not command:
        return "none"
    return "claude" if command[0].rsplit("/", 1)[-1] == "claude" else "command"
