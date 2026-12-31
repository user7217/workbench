"""Local configuration management (~/.workbench/config.toml)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

# A tool-less Haiku run: the updater only answers with JSON, Workbench applies it
DEFAULT_UPDATER_COMMAND = (
    'claude -p --model haiku --tools "" --strict-mcp-config --no-session-persistence'
)
# The privacy reviewer also only answers with JSON, so it gets no tools either
DEFAULT_REVIEWER_COMMAND = DEFAULT_UPDATER_COMMAND


@dataclass
class WorkbenchLocalConfig:
    data_repo_url: str = ""
    branch: str = "main"
    # The Workbench server, told right after every push so it shows the change at once
    # (e.g. "http://workbench.example:8420"); empty: it finds out by itself
    server_url: str = ""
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
    # The AI for background work (headless updates, filling cards); empty means none
    updater_command: str = DEFAULT_UPDATER_COMMAND
    # Let the daily scan fill new blank cards from their repos with updater_command (opt-in: the
    # README, file names and commit messages go to that AI)
    fill_new_cards: bool = False
    # Repos never sent to that AI, as "owner/name" or a project id
    ai_exclude: list[str] = field(default_factory=list)
    # Days a deleted project or learning path stays in the bin; sets purge_at at delete time
    bin_retention_days: int = 30

    def to_toml(self) -> str:
        def _fmt_str(s: str) -> str:
            escaped = s.replace("\\", "\\\\").replace('"', '\\"')
            return f'"{escaped}"'

        def _fmt_list(items: list[str]) -> str:
            return "[" + ", ".join(_fmt_str(x) for x in items) + "]"

        lines = [
            f"data_repo_url = {_fmt_str(self.data_repo_url)}",
            f"branch = {_fmt_str(self.branch)}",
            f"server_url = {_fmt_str(self.server_url)}",
            f"scan_roots = {_fmt_list(self.scan_roots)}",
            f"github_owners = {_fmt_list(self.github_owners)}",
            f"user_emails = {_fmt_list(self.user_emails)}",
            f"privacy_review = {_fmt_str(self.privacy_review)}",
            f"reviewer_command = {_fmt_str(self.reviewer_command)}",
            f"github_api_base = {_fmt_str(self.github_api_base)}",
            f"update_mode = {_fmt_str(self.update_mode)}",
            f"updater_command = {_fmt_str(self.updater_command)}",
            f"fill_new_cards = {'true' if self.fill_new_cards else 'false'}",
            f"ai_exclude = {_fmt_list(self.ai_exclude)}",
            f"bin_retention_days = {self.bin_retention_days}",
        ]
        return "\n".join(lines) + "\n"


def is_ai_excluded(cfg: WorkbenchLocalConfig, project_id: str, repos: list[Any]) -> bool:
    """Whether a project (by its id or one of its GitHub repos) is kept away from the AI."""
    excluded = {entry.lower() for entry in cfg.ai_exclude}
    slugs = {str(repo.get("github") or "").lower() for repo in repos}
    return bool(excluded & {project_id, *slugs})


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
    retention = data.get("bin_retention_days", 30)
    if isinstance(retention, bool) or not isinstance(retention, int) or retention < 0:
        retention = 30
    update_mode = data.get("update_mode", "session")
    if update_mode not in ("session", "headless", "off"):
        update_mode = "session"
    return WorkbenchLocalConfig(
        data_repo_url=str(data.get("data_repo_url", "")),
        branch=str(data.get("branch", "main")),
        server_url=str(data.get("server_url", "")),
        scan_roots=list(data.get("scan_roots", ["~/Documents", "~/code", "~/projects"])),
        github_owners=list(data.get("github_owners", [])),
        user_emails=list(data.get("user_emails", [])),
        privacy_review=review_mode,
        reviewer_command=str(data.get("reviewer_command", DEFAULT_REVIEWER_COMMAND)),
        github_api_base=str(data.get("github_api_base", "https://api.github.com")),
        update_mode=update_mode,
        updater_command=str(data.get("updater_command", DEFAULT_UPDATER_COMMAND)),
        fill_new_cards=data.get("fill_new_cards") is True,
        ai_exclude=list(data.get("ai_exclude", [])),
        bin_retention_days=retention,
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
