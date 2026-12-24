"""Installer for Claude skill/hook, Gemini CLI rules/command/hook, and macOS launchd job."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from workbench.agents.updater import workbench_command

# Skill, rule and prompt files ship inside the package, so an installed workbench finds them
ASSETS_DIR = Path(__file__).resolve().parent / "assets"
CLAUDE_SKILL_NAMES: tuple[str, ...] = ("workbench-update", "workbench-review")
CLAUDE_SKILL_TEMPLATES = {
    name: ASSETS_DIR / "claude" / name / "SKILL.md" for name in CLAUDE_SKILL_NAMES
}
GEMINI_MD_TEMPLATE = ASSETS_DIR / "gemini" / "GEMINI.md"
GEMINI_CMD_TEMPLATES = {
    f"{name}.toml": ASSETS_DIR / "gemini" / "commands" / f"{name}.toml"
    for name in CLAUDE_SKILL_NAMES
}

# The single skill / command shipped before the update/review split. They are removed on
# install only when they are recognisably ours, never a user's own file of the same name.
LEGACY_CLAUDE_SKILL_NAME = "workbench"
LEGACY_GEMINI_CMD = "workbench.toml"
LEGACY_GEMINI_DESCRIPTIONS: tuple[str, ...] = (
    "Record this session's work and remaining tasks in Workbench",
)

WORKBENCH_HOOK_CMD = "workbench hook-check"
LAUNCHD_LABEL = "com.workbench.discover"
SYSTEM_PATH_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

GEMINI_SECTION_START = "<!-- WORKBENCH:START -->"
GEMINI_SECTION_END = "<!-- WORKBENCH:END -->"


def write_text_file(path: Path, text: str) -> None:
    """Write through a temporary file, so a reader never sees half a file."""
    path = path.resolve()  # keep a symlinked dotfile a symlink
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _gemini_section_span(text: str) -> tuple[int, int] | None:
    start = text.find(GEMINI_SECTION_START)
    end = text.find(GEMINI_SECTION_END, start + 1)
    if start < 0 or end < 0:
        return None
    return start, end + len(GEMINI_SECTION_END)


def read_gemini_section(path: Path) -> str | None:
    """The Workbench section of a GEMINI.md, or None when the file or the section is missing."""
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    span = _gemini_section_span(text)
    return None if span is None else text[span[0] : span[1]]


def write_gemini_section(path: Path, section: str) -> None:
    """Replace the Workbench section of a GEMINI.md, or append it; other text is kept."""
    section = section.strip()
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    span = _gemini_section_span(existing)
    if span is not None:
        text = existing[: span[0]] + section + existing[span[1] :]
    else:
        sep = "\n\n" if existing and not existing.endswith("\n\n") else ""
        text = existing + sep + section + "\n"
    write_text_file(path, text)


def _merge_hook_into_settings(
    settings_path: Path,
    event_name: str,
    hook_cmd: str = WORKBENCH_HOOK_CMD,
) -> None:
    """Idempotently merge a command hook into a JSON settings file without removing existing hooks."""
    data: dict[str, Any] = {}
    if settings_path.exists():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except json.JSONDecodeError:
            data = {}

    hooks_obj = data.setdefault("hooks", {})
    if not isinstance(hooks_obj, dict):
        hooks_obj = {}
        data["hooks"] = hooks_obj

    event_list = hooks_obj.setdefault(event_name, [])
    if not isinstance(event_list, list):
        event_list = []
        hooks_obj[event_name] = event_list

    # Check if hook_cmd is already registered in any matcher group for event_name
    already_present = False
    for group in event_list:
        if not isinstance(group, dict):
            continue
        inner_hooks = group.get("hooks", [])
        if not isinstance(inner_hooks, list):
            continue
        for h in inner_hooks:
            if isinstance(h, dict) and h.get("type") == "command" and h.get("command") == hook_cmd:
                already_present = True
                break
        if already_present:
            break

    if not already_present:
        event_list.append(
            {
                "matcher": "",
                "hooks": [
                    {
                        "type": "command",
                        "command": hook_cmd,
                    }
                ],
            }
        )

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _frontmatter_name(text: str) -> str | None:
    """The `name:` value of a SKILL.md YAML frontmatter block, if there is one."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        key, sep, value = line.partition(":")
        if sep and key.strip() == "name":
            return value.strip().strip("'\"")
    return None


def _remove_legacy_claude_skill(skills_dir: Path) -> Path | None:
    """Remove the old single `workbench` skill if its frontmatter says it is ours."""
    legacy = skills_dir / LEGACY_CLAUDE_SKILL_NAME / "SKILL.md"
    if not legacy.is_file():
        return None
    try:
        if _frontmatter_name(legacy.read_text(encoding="utf-8")) != LEGACY_CLAUDE_SKILL_NAME:
            return None
    except (OSError, UnicodeDecodeError):
        return None
    legacy.unlink()
    try:
        legacy.parent.rmdir()  # only succeeds when the folder is now empty
    except OSError:
        pass
    return legacy


def _remove_legacy_gemini_command(commands_dir: Path) -> Path | None:
    """Remove the old /workbench command if it still carries the description we shipped."""
    legacy = commands_dir / LEGACY_GEMINI_CMD
    if not legacy.is_file():
        return None
    try:
        text = legacy.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    shipped = {f'description = "{d}"' for d in LEGACY_GEMINI_DESCRIPTIONS}
    if not any(line.strip() in shipped for line in text.splitlines()):
        return None
    legacy.unlink()
    return legacy


def install_claude_integration(home_dir: Path, workbench_bin: str = "workbench") -> list[Path]:
    """Install the workbench-update and workbench-review skills and the Stop hook into <home_dir>/.claude."""
    claude_dir = home_dir / ".claude"
    skills_dir = claude_dir / "skills"
    installed: list[Path] = []
    for name, template in CLAUDE_SKILL_TEMPLATES.items():
        skill_dest = skills_dir / name / "SKILL.md"
        skill_dest.parent.mkdir(parents=True, exist_ok=True)
        skill_dest.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        installed.append(skill_dest)
    _remove_legacy_claude_skill(skills_dir)

    settings_path = claude_dir / "settings.json"
    hook_cmd = f"{workbench_bin} hook-check" if workbench_bin != "workbench" else WORKBENCH_HOOK_CMD
    _merge_hook_into_settings(settings_path, event_name="Stop", hook_cmd=hook_cmd)
    return [*installed, settings_path]


def install_gemini_integration(home_dir: Path, workbench_bin: str = "workbench") -> list[Path]:
    """Install Gemini CLI GEMINI.md section, /workbench-update and /workbench-review commands, and AfterAgent hook."""
    gemini_dir = home_dir / ".gemini"
    gemini_dir.mkdir(parents=True, exist_ok=True)

    # 1. Merge section into GEMINI.md idempotently
    gemini_md_path = gemini_dir / "GEMINI.md"
    write_gemini_section(gemini_md_path, GEMINI_MD_TEMPLATE.read_text(encoding="utf-8"))

    # 2. Install ~/.gemini/commands/workbench-update.toml and workbench-review.toml
    commands_dir = gemini_dir / "commands"
    commands_dir.mkdir(parents=True, exist_ok=True)
    cmd_paths: list[Path] = []
    for filename, template in GEMINI_CMD_TEMPLATES.items():
        cmd_dest = commands_dir / filename
        cmd_dest.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
        cmd_paths.append(cmd_dest)
    _remove_legacy_gemini_command(commands_dir)

    # 3. Install AfterAgent hook in ~/.gemini/settings.json
    settings_path = gemini_dir / "settings.json"
    hook_cmd = f"{workbench_bin} hook-check" if workbench_bin != "workbench" else WORKBENCH_HOOK_CMD
    _merge_hook_into_settings(settings_path, event_name="AfterAgent", hook_cmd=hook_cmd)

    return [gemini_md_path, *cmd_paths, settings_path]


def launchd_plist_path(home_dir: Path) -> Path:
    return home_dir / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _launchd_command() -> list[str]:
    """How launchd starts workbench: always an absolute path, since it does not search ~/.local/bin.

    The command on PATH is preferred and kept unresolved, so a link that an upgrade repoints
    (the desktop app, uv tool) still leads to the current version.
    """
    found = shutil.which("workbench")
    return [os.path.abspath(found)] if found else workbench_command()


def install_launchd_job(home_dir: Path) -> Path:
    """Write the daily local scan to <home_dir>/Library/LaunchAgents and load it."""
    command = _launchd_command()
    logs_dir = home_dir / ".workbench" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    plist_path = launchd_plist_path(home_dir)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_data = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [*command, "discover", "--local"],
        "RunAtLoad": True,
        "StartCalendarInterval": {"Hour": 12, "Minute": 0},
        "StandardOutPath": str(logs_dir / "discover.out.log"),
        "StandardErrorPath": str(logs_dir / "discover.err.log"),
        "EnvironmentVariables": {
            "HOME": str(home_dir),
            "PATH": os.pathsep.join([os.path.dirname(command[0]), *SYSTEM_PATH_DIRS]),
        },
    }
    with plist_path.open("wb") as f:
        plistlib.dump(plist_data, f)
    _load_launchd_job(home_dir, plist_path)
    return plist_path


def _load_launchd_job(home_dir: Path, plist_path: Path) -> None:
    """Load the job now instead of at the next login; only for the account's own home directory.

    $HOME is not trusted for that: an install into another directory (or a test) must never
    replace the job that is running on this machine.
    """
    if sys.platform != "darwin":
        return
    import pwd

    if home_dir.resolve() != Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
        return
    domain = f"gui/{os.getuid()}"
    for args in (["bootout", f"{domain}/{LAUNCHD_LABEL}"], ["bootstrap", domain, str(plist_path)]):
        try:
            subprocess.run(["launchctl", *args], capture_output=True, timeout=15, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return  # it is loaded at the next login instead


def run_install(
    home_dir: Path,
    claude: bool = False,
    gemini: bool = False,
    launchd: bool = False,
    workbench_bin: str = "workbench",
) -> list[Path]:
    """Install selected integrations into home_dir (defaults to all three if none specified)."""
    if not (claude or gemini or launchd):
        claude = gemini = launchd = True

    installed: list[Path] = []
    if claude:
        installed.extend(install_claude_integration(home_dir, workbench_bin=workbench_bin))
    if gemini:
        installed.extend(install_gemini_integration(home_dir, workbench_bin=workbench_bin))
    if launchd:
        installed.append(install_launchd_job(home_dir))

    from workbench.agents.refresh import record_installed

    record_installed(home_dir)
    return installed
