"""Local configuration management (~/.workbench/config.toml)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

# A tool-less Haiku run: the updater only answers with JSON, Workbench applies it
DEFAULT_UPDATER_COMMAND = (
    'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'
)
# The privacy reviewer also only answers with JSON, so it gets no tools either
DEFAULT_REVIEWER_COMMAND = DEFAULT_UPDATER_COMMAND
# The calendar sync adds its own tool permissions to this command
DEFAULT_CALENDAR_COMMAND = "claude -p --model sonnet"
DEFAULT_CALENDAR_TOOL_PREFIX = "mcp__claude_ai_Google_Calendar__"


@dataclass
class WorkbenchLocalConfig:
    data_repo_url: str = ""
    branch: str = "main"
    scan_roots: list[str] = field(default_factory=lambda: ["~/Documents", "~/code", "~/projects"])
    github_owners: list[str] = field(default_factory=list)
    user_emails: list[str] = field(default_factory=list)
    # LLM review of changed free text on `workbench push` is opt-in: "off" (default), "auto" (run
    # reviewer_command when it is installed) or "required" (refuse to push without a review)
    privacy_review: Literal["auto", "required", "off"] = "off"
    reviewer_command: str = DEFAULT_REVIEWER_COMMAND
    github_api_base: str = "https://api.github.com"
    # How the per-message Workbench update runs: "session" (the hook asks the agent to run the
    # workbench-update skill), "headless" (a background agent does it, see updater.py) or "off"
    update_mode: Literal["session", "headless", "off"] = "session"
    updater_command: str = DEFAULT_UPDATER_COMMAND
    # Calendar sync (calendar_sync.py) is off unless calendar_id names the calendar to tick
    calendar_id: str = ""
    # "Save to calendar" in Settings: whether new projects and learning paths start switched on
    calendar_save: bool = True
    calendar_command: str = DEFAULT_CALENDAR_COMMAND
    calendar_tool_prefix: str = DEFAULT_CALENDAR_TOOL_PREFIX
    calendar_delay_seconds: int = 90

    def to_toml(self) -> str:
        def _fmt_str(s: str) -> str:
            escaped = s.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'

        def _fmt_list(items: list[str]) -> str:
            return "[" + ", ".join(_fmt_str(x) for x in items) + "]"

        lines = [
            f"data_repo_url = {_fmt_str(self.data_repo_url)}",
            f"branch = {_fmt_str(self.branch)}",
            f"scan_roots = {_fmt_list(self.scan_roots)}",
            f"github_owners = {_fmt_list(self.github_owners)}",
            f"user_emails = {_fmt_list(self.user_emails)}",
            f"privacy_review = {_fmt_str(self.privacy_review)}",
            f"reviewer_command = {_fmt_str(self.reviewer_command)}",
            f"github_api_base = {_fmt_str(self.github_api_base)}",
            f"update_mode = {_fmt_str(self.update_mode)}",
            f"updater_command = {_fmt_str(self.updater_command)}",
            f"calendar_id = {_fmt_str(self.calendar_id)}",
            f"calendar_save = {'true' if self.calendar_save else 'false'}",
            f"calendar_command = {_fmt_str(self.calendar_command)}",
            f"calendar_tool_prefix = {_fmt_str(self.calendar_tool_prefix)}",
            f"calendar_delay_seconds = {int(self.calendar_delay_seconds)}",
        ]
        return "\n".join(lines) + "\n"


def get_workbench_dir(home_dir: Path | None = None, env: dict[str, str] | None = None) -> Path:
    """Return ~/.workbench directory based on explicit home_dir or HOME in env."""
    if home_dir is not None:
        return home_dir / ".workbench"
    lookup_env = os.environ if env is None else env
    home_str = lookup_env.get("HOME")
    if home_str:
        return Path(home_str) / ".workbench"
    return Path.home() / ".workbench"


def load_local_config(
    home_dir: Path | None = None, env: dict[str, str] | None = None
) -> WorkbenchLocalConfig:
    """Load ~/.workbench/config.toml if present, or return defaults.

    Unknown keys are ignored, so a key that is no longer used (such as the old `today` switch,
    now `enabled` in today.yaml) still loads and is dropped the next time the config is saved.
    """
    wb_dir = get_workbench_dir(home_dir=home_dir, env=env)
    cfg_path = wb_dir / "config.toml"
    if not cfg_path.exists():
        return WorkbenchLocalConfig()
    data = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
    review_mode = data.get("privacy_review", "off")
    if review_mode not in ("auto", "required", "off"):
        review_mode = "off"
    update_mode = data.get("update_mode", "session")
    if update_mode not in ("session", "headless", "off"):
        update_mode = "session"
    return WorkbenchLocalConfig(
        data_repo_url=str(data.get("data_repo_url", "")),
        branch=str(data.get("branch", "main")),
        scan_roots=list(data.get("scan_roots", ["~/Documents", "~/code", "~/projects"])),
        github_owners=list(data.get("github_owners", [])),
        user_emails=list(data.get("user_emails", [])),
        privacy_review=review_mode,
        reviewer_command=str(data.get("reviewer_command", DEFAULT_REVIEWER_COMMAND)),
        github_api_base=str(data.get("github_api_base", "https://api.github.com")),
        update_mode=update_mode,
        updater_command=str(data.get("updater_command", DEFAULT_UPDATER_COMMAND)),
        calendar_id=str(data.get("calendar_id", "")),
        calendar_save=data.get("calendar_save", True) is not False,
        calendar_command=str(data.get("calendar_command", DEFAULT_CALENDAR_COMMAND)),
        calendar_tool_prefix=str(data.get("calendar_tool_prefix", DEFAULT_CALENDAR_TOOL_PREFIX)),
        calendar_delay_seconds=int(data.get("calendar_delay_seconds", 90)),
    )


def save_local_config(
    config: WorkbenchLocalConfig,
    home_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """Write config to ~/.workbench/config.toml."""
    wb_dir = get_workbench_dir(home_dir=home_dir, env=env)
    wb_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = wb_dir / "config.toml"
    cfg_path.write_text(config.to_toml(), encoding="utf-8")
    return cfg_path
