"""Keep installed agent files (skills, Gemini rules and commands, launchd job) in step with this version.

`workbench install` copies them into the home directory, so an upgrade alone leaves old copies
behind. The Stop hook calls `refresh_installed` after each message:

    installed text == shipped text             -> nothing to do
    installed text is one Workbench wrote      -> replaced with the shipped text
    anything else (edited by the user)         -> left alone, reported once per shipped version
    not installed (or deleted by the user)     -> never created here

~/.workbench/installed.json remembers what was written: {"version", "files": {key: sha256},
"reported": {key: sha256 of the shipped text it was reported for}}.
"""

from __future__ import annotations

import hashlib
import json
import os
import plistlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from workbench import __version__
from workbench.agents import install
from workbench.config import get_workbench_dir

# Texts shipped up to 0.7.0, before installed.json existed, so those installs can be refreshed too
SHIPPED_BEFORE_MANIFEST = frozenset(
    {
        # workbench-update skill
        "ac20ca22e57c565c653b9f99aee5c411985d0812bfe522d3fb026d8ab3fd9e7b",
        "53635cefe9dddd1741d3a46e3d5385491305c6d95dcef1b2bc8ca06428bfe18c",
        "f9e5ffa5412fea8a53caa98dbee089e0f2b87457f262533314561b4d86a12260",
        # workbench-review skill
        "02cb269f95253a499dd05eebda0233d4dceeeb8db7e742672b3ae1d0ab0c64c2",
        "7262ba965aeb45583b6761922ac66874a600a4d52f7a3248921a6c109a6113b9",
        "ca52dae6a6c8b9387e5a85addcb6867801ab6016d1b48f8196997cad647f175a",
        # GEMINI.md section
        "d925d741aadb8f259594168fc6b281a9aa0edc2c4db297135dc84106c026e877",
        "2988c696318e3cefc5c52165aeead413cc110feae208d7c192b420baef31db34",
        "d96beea529154f126889dc3a5faa67f6f366a2824e2ce84bb954a9bf02b5029d",
        "53caa955bb4623b19a3d492ce2f476b09251988126df618d337c4be6740c5f83",
    }
)


@dataclass(frozen=True)
class ManagedFile:
    key: str
    template: Path
    dest: Path
    read: Callable[[Path], str | None]
    write: Callable[[Path, str], None]

    def shipped(self) -> str:
        return self.template.read_text(encoding="utf-8")


def _read_whole(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def managed_files(home_dir: Path) -> list[ManagedFile]:
    claude_skills = home_dir / ".claude" / "skills"
    gemini = home_dir / ".gemini"
    return [
        *(
            ManagedFile(
                f"claude/{name}",
                template,
                claude_skills / name / "SKILL.md",
                _read_whole,
                install.write_text_file,
            )
            for name, template in install.CLAUDE_SKILL_TEMPLATES.items()
        ),
        ManagedFile(
            "gemini/GEMINI.md",
            install.GEMINI_MD_TEMPLATE,
            gemini / "GEMINI.md",
            install.read_gemini_section,
            install.write_gemini_section,
        ),
        *(
            ManagedFile(
                f"gemini/commands/{name}",
                template,
                gemini / "commands" / name,
                _read_whole,
                install.write_text_file,
            )
            for name, template in install.GEMINI_CMD_TEMPLATES.items()
        ),
    ]


def _digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _version_key(version: str) -> tuple[int, ...]:
    """(major, minor, patch); a pre-release suffix is ignored."""
    parts = version.split("-", 1)[0].split(".")
    return tuple(int(p) if p.isdigit() else 0 for p in parts)


def _manifest_path(home_dir: Path) -> Path:
    return get_workbench_dir(home_dir=home_dir) / "installed.json"


def _load_manifest(home_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads(_manifest_path(home_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key in ("files", "reported"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def _save_manifest(home_dir: Path, manifest: dict[str, Any]) -> None:
    text = json.dumps({**manifest, "version": __version__}, indent=2) + "\n"
    install.write_text_file(_manifest_path(home_dir), text)


def record_installed(home_dir: Path) -> None:
    """Remember the installed files that match this version (called by `workbench install`)."""
    manifest = _load_manifest(home_dir)
    for item in managed_files(home_dir):
        current = item.read(item.dest)
        if current is not None and _digest(current) == _digest(item.shipped()):
            manifest["files"][item.key] = _digest(current)
            manifest["reported"].pop(item.key, None)
    _save_manifest(home_dir, manifest)


def refresh_installed(home_dir: Path) -> list[str]:
    """Bring outdated installed files up to date; returns messages for the user (usually none)."""
    manifest = _load_manifest(home_dir)
    # Two installs of different ages (say the app and a checkout) must not undo each other
    if _version_key(str(manifest.get("version", "0"))) > _version_key(__version__):
        return []

    before = json.dumps(manifest, sort_keys=True)
    refreshed: list[str] = []
    edited: list[str] = []
    for item in managed_files(home_dir):
        current = item.read(item.dest)
        if current is None:
            continue
        shipped = item.shipped()
        have, want = _digest(current), _digest(shipped)
        if have != want:
            if have != manifest["files"].get(item.key) and have not in SHIPPED_BEFORE_MANIFEST:
                if manifest["reported"].get(item.key) != want:
                    manifest["reported"][item.key] = want
                    edited.append(item.key)
                continue
            item.write(item.dest, shipped)
            refreshed.append(item.key)
        manifest["files"][item.key] = want
        manifest["reported"].pop(item.key, None)

    if manifest["files"] or manifest["reported"]:
        changed = json.dumps(manifest, sort_keys=True) != before
        if changed or manifest.get("version") != __version__:
            _save_manifest(home_dir, manifest)

    messages: list[str] = []
    if refreshed:
        messages.append(f"Workbench {__version__}: updated {', '.join(refreshed)}.")
    if edited:
        messages.append(
            f"Workbench {__version__} has a newer {', '.join(edited)}, but the installed copy was "
            "edited, so it was left alone. `workbench install` replaces it."
        )
    if repair_launchd_job(home_dir):
        messages.append("Workbench: repaired the daily local scan, which could not start.")
    return messages


def repair_launchd_job(home_dir: Path) -> bool:
    """Rewrite the launchd job when its program cannot be started; True if it was rewritten.

    Installs up to 0.7.0 wrote a bare `workbench`, which launchd does not find: its PATH has only
    the system directories. A moved or removed program is repaired the same way.
    """
    path = install.launchd_plist_path(home_dir)
    try:
        with path.open("rb") as fh:
            program = plistlib.load(fh)["ProgramArguments"][0]
    except (OSError, plistlib.InvalidFileException, KeyError, IndexError, TypeError, ValueError):
        return False
    if os.path.isabs(program) and os.access(program, os.X_OK):
        return False
    install.install_launchd_job(home_dir)
    return True
