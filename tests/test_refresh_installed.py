"""Installed agent files follow the version: refresh, user edits, downgrades and the launchd job."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

from workbench.agents import install, refresh
from workbench.agents.install import run_install


@pytest.fixture
def home(tmp_path: Path) -> Path:
    target = tmp_path / "home"
    target.mkdir()
    run_install(target, claude=True, gemini=True)
    return target


def _skill(home: Path) -> Path:
    return home / ".claude" / "skills" / "workbench-review" / "SKILL.md"


def _manifest(home: Path) -> dict:
    return json.loads((home / ".workbench" / "installed.json").read_text(encoding="utf-8"))


def _ship(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str) -> None:
    """Pretend a new version ships another workbench-review skill."""
    template = tmp_path / "SKILL.md"
    template.write_text(text, encoding="utf-8")
    templates = {**install.CLAUDE_SKILL_TEMPLATES, "workbench-review": template}
    monkeypatch.setattr(install, "CLAUDE_SKILL_TEMPLATES", templates)


def test_fresh_install_needs_no_refresh(home: Path) -> None:
    before = _skill(home).stat().st_mtime_ns
    assert refresh.refresh_installed(home) == []
    assert _skill(home).stat().st_mtime_ns == before


def test_outdated_skill_is_replaced_after_an_upgrade(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ship(monkeypatch, tmp_path, "new skill\n")
    messages = refresh.refresh_installed(home)
    assert len(messages) == 1 and "updated claude/workbench-review." in messages[0]
    assert _skill(home).read_text(encoding="utf-8") == "new skill\n"
    assert refresh.refresh_installed(home) == []


def test_edited_skill_is_kept_and_reported_once(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill(home).write_text("my own rules\n", encoding="utf-8")
    _ship(monkeypatch, tmp_path, "new skill\n")
    messages = refresh.refresh_installed(home)
    assert len(messages) == 1 and "left alone" in messages[0]
    assert _skill(home).read_text(encoding="utf-8") == "my own rules\n"
    assert refresh.refresh_installed(home) == []


def test_install_from_before_the_manifest_is_recognised(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (home / ".workbench" / "installed.json").unlink()
    _skill(home).write_text("old shipped text\n", encoding="utf-8")
    known = frozenset({refresh._digest("old shipped text\n")})
    monkeypatch.setattr(refresh, "SHIPPED_BEFORE_MANIFEST", known)
    assert "updated claude/workbench-review." in refresh.refresh_installed(home)[0]
    shipped = install.CLAUDE_SKILL_TEMPLATES["workbench-review"].read_text(encoding="utf-8")
    assert _skill(home).read_text(encoding="utf-8") == shipped


def test_removed_files_stay_removed_and_an_untouched_home_stays_empty(
    home: Path, tmp_path: Path
) -> None:
    _skill(home).unlink()
    assert refresh.refresh_installed(home) == []
    assert not _skill(home).exists()

    other = tmp_path / "other"
    other.mkdir()
    assert refresh.refresh_installed(other) == []
    assert list(other.iterdir()) == []


def test_older_version_does_not_undo_a_newer_install(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {**_manifest(home), "version": "999.0.0"}
    (home / ".workbench" / "installed.json").write_text(json.dumps(manifest), encoding="utf-8")
    _ship(monkeypatch, tmp_path, "older skill\n")
    assert refresh.refresh_installed(home) == []
    assert _skill(home).read_text(encoding="utf-8") != "older skill\n"


def test_gemini_section_is_refreshed_and_other_rules_are_kept(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = home / ".gemini" / "GEMINI.md"
    path.write_text(
        "# Mine\n\n" + path.read_text(encoding="utf-8") + "\nAlso mine\n", encoding="utf-8"
    )
    section = f"{install.GEMINI_SECTION_START}\nnew rules\n{install.GEMINI_SECTION_END}"
    template = tmp_path / "GEMINI.md"
    template.write_text(section + "\n", encoding="utf-8")
    monkeypatch.setattr(install, "GEMINI_MD_TEMPLATE", template)
    assert "gemini/GEMINI.md" in refresh.refresh_installed(home)[0]
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Mine\n") and text.rstrip().endswith("Also mine")
    assert section in text and text.count(install.GEMINI_SECTION_START) == 1


def test_writing_through_a_symlink_keeps_the_symlink(tmp_path: Path) -> None:
    real, link = tmp_path / "real.md", tmp_path / "link.md"
    real.write_text("old", encoding="utf-8")
    link.symlink_to(real)
    install.write_text_file(link, "new")
    assert link.is_symlink() and real.read_text(encoding="utf-8") == "new"


def test_launchd_job_starts_an_absolute_program_and_is_never_loaded_for_another_home(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_launchctl(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("launchctl must not run for a home that is not the account's own")

    monkeypatch.setattr(subprocess, "run", no_launchctl)
    monkeypatch.setenv("HOME", str(home))  # $HOME alone must not be enough to load it
    path = install.install_launchd_job(home)
    job = plistlib.loads(path.read_bytes())
    program = job["ProgramArguments"][0]
    assert os.path.isabs(program) and os.access(program, os.X_OK)
    assert job["ProgramArguments"][-2:] == ["discover", "--local"]
    assert job["EnvironmentVariables"]["PATH"].split(":")[0] == os.path.dirname(program)
    assert refresh.repair_launchd_job(home) is False


def test_launchd_job_with_a_bare_command_is_repaired(home: Path) -> None:
    path = install.launchd_plist_path(home)
    path.parent.mkdir(parents=True)
    with path.open("wb") as fh:
        plistlib.dump({"ProgramArguments": ["workbench", "discover", "--local"]}, fh)
    messages = refresh.refresh_installed(home)
    assert messages == ["Workbench: repaired the daily local scan, which could not start."]
    assert os.path.isabs(plistlib.loads(path.read_bytes())["ProgramArguments"][0])
    assert refresh.refresh_installed(home) == []
