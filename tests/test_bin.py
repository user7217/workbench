"""The bin: moving projects and learning paths to bin/, restoring, purging, the discovery ignore
list, and validation of bin/ (core functions over a plain directory, no git)."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from workbench import bin as wbbin
from workbench.edits import EditError
from workbench.validate import (
    is_allowed_repo_relative_path,
    validate_bin_file,
    validate_data_repo,
)
from workbench.yamlio import load_yaml_roundtrip, to_plain_python

ROOT_A = "a" * 40
ROOT_B = "b" * 40
NOW = datetime.datetime(2026, 12, 9, 14, 30, 5, tzinfo=datetime.UTC)


def _project(pid: str, extra: str = "", repos: str = "repos: []\n") -> str:
    return (
        f"schema_version: 1\nid: {pid}\nname: {pid.title()}\nstatus: active\n{extra}"
        f"origin: manual\nupdated: 2026-12-01\n{repos}"
        "phases:\n  - id: build\n    name: Build\n    status: in_progress\n"
        "    components:\n      - id: arm\n        name: Arm\n"
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _plain(path: Path) -> dict:
    return to_plain_python(load_yaml_roundtrip(path))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """rover (two repos) with child camera under it; a learning path related to rover; Today."""
    root = tmp_path / "data"
    _write(root, "workbench.yaml", "schema_version: 1\n")
    repos = (
        "repos:\n"
        f"  - github: someone/rover\n    root_commit: {ROOT_A}\n    name: rover\n"
        f"  - root_commit: {ROOT_B}\n    name: rover-tools\n"
    )
    _write(root, "projects/rover/project.yaml", _project("rover", repos=repos))
    _write(root, "projects/camera/project.yaml", _project("camera", "parent: rover\nunder: arm\n"))
    _write(root, "projects/other/project.yaml", _project("other"))
    _write(
        root,
        "learning/optics/path.yaml",
        "schema_version: 1\nid: optics\nname: Optics\nstatus: active\nupdated: 2026-12-01\n"
        "related_projects:\n  - rover\n  - other\n"
        "topics:\n  - id: lenses\n    name: Lenses\n    status: not_started\n",
    )
    _write(root, "learning/optics/topics/lenses.md", "# Lenses\n")
    _write(
        root,
        "today.yaml",
        "schema_version: 1\nday: 2026-12-09\nentries:\n"
        "  - kind: project\n    id: rover\n    added: 2026-12-09\n"
        "  - kind: project\n    id: rover\n    item: arm\n    added: 2026-12-09\n"
        "  - kind: project\n    id: other\n    added: 2026-12-09\n"
        "  - kind: learning\n    id: optics\n    item: lenses\n    added: 2026-12-09\n",
    )
    assert validate_data_repo(root).ok
    return root


def test_move_project_to_bin_detaches_and_removes_links(repo: Path) -> None:
    result = wbbin.move_to_bin(repo, "project", "rover", now=NOW)

    assert result.entry == "rover--20261209T143005Z"
    assert result.purge_at == "2027-01-08T14:30:05Z"
    assert result.detached == ["camera"]
    assert result.related_removed == ["optics"]
    assert result.today_removed == 2
    assert result.ignored_repos == 2

    assert not (repo / "projects" / "rover").exists()
    entry_dir = repo / "bin" / "projects" / result.entry
    assert (entry_dir / "project.yaml").is_file()
    assert _plain(entry_dir / "deleted.yaml") == {
        "kind": "project",
        "id": "rover",
        "name": "Rover",
        "deleted_at": "2026-12-09T14:30:05Z",
        "purge_at": "2027-01-08T14:30:05Z",
        "detached": ["camera"],
    }
    camera = _plain(repo / "projects/camera/project.yaml")
    assert "parent" not in camera and "under" not in camera
    assert _plain(repo / "learning/optics/path.yaml")["related_projects"] == ["other"]
    today = _plain(repo / "today.yaml")["entries"]
    assert [(e["kind"], e["id"]) for e in today] == [("project", "other"), ("learning", "optics")]
    ignored = wbbin.load_ignored_repos(repo)
    assert ignored == [
        {
            "github": "someone/rover",
            "root_commit": ROOT_A,
            "project": "rover",
            "deleted_at": "2026-12-09T14:30:05Z",
        },
        {"root_commit": ROOT_B, "project": "rover", "deleted_at": "2026-12-09T14:30:05Z"},
    ]
    # The repo stays valid: bin/ is allowed and its files are not part of the active checks
    res = validate_data_repo(repo)
    assert res.ok, res.errors

    entries = wbbin.list_entries(repo)
    assert [e.entry for e in entries] == [result.entry]
    assert entries[0].to_dict(NOW)["days_left"] == 30
    assert entries[0].to_dict(NOW + datetime.timedelta(seconds=1))["days_left"] == 30
    assert entries[0].to_dict(NOW + datetime.timedelta(days=29, hours=1))["days_left"] == 1
    assert entries[0].to_dict(NOW + datetime.timedelta(days=31))["days_left"] == 0
    assert wbbin.delete_message(result) == "delete(rover): move to bin; detached camera"


def test_move_learning_path_and_unknown_ids(repo: Path) -> None:
    result = wbbin.move_to_bin(repo, "learning", "optics", now=NOW, retention_days=7)
    entry_dir = repo / "bin" / "learning" / "optics--20261209T143005Z"
    assert (entry_dir / "path.yaml").is_file()
    assert (entry_dir / "topics" / "lenses.md").is_file()
    assert result.purge_at == "2026-12-16T14:30:05Z"
    assert result.detached == [] and result.ignored_repos == 0
    assert [e["id"] for e in _plain(repo / "today.yaml")["entries"]] == ["rover", "rover", "other"]
    assert validate_data_repo(repo).ok
    assert wbbin.delete_message(result) == "delete(learning/optics): move to bin"

    with pytest.raises(EditError) as exc:
        wbbin.move_to_bin(repo, "learning", "optics", now=NOW)
    assert exc.value.status_code == 404


def test_restore_keeps_or_drops_the_parent_link(repo: Path) -> None:
    camera = wbbin.move_to_bin(repo, "project", "camera", now=NOW)
    # rover and its item arm still exist: the link is kept
    restored = wbbin.restore_entry(repo, "project", camera.entry)
    assert restored.kept_link == ("rover", "arm") and restored.dropped_link is None
    assert _plain(repo / "projects/camera/project.yaml")["parent"] == "rover"
    assert not (repo / "projects/camera/deleted.yaml").exists()
    assert not (repo / "bin" / "projects").exists()
    assert validate_data_repo(repo).ok

    # Deleting the parent detaches camera; delete camera too and bring rover back first:
    # camera's link was removed when rover was deleted, so restoring camera adds nothing
    later = NOW + datetime.timedelta(minutes=1)
    wbbin.move_to_bin(repo, "project", "rover", now=later)
    assert "parent" not in _plain(repo / "projects/camera/project.yaml")

    # A binned child whose parent is gone loses its link on restore
    wbbin.restore_entry(repo, "project", "rover--20261209T143105Z")
    _write(repo, "projects/camera/project.yaml", _project("camera", "parent: rover\nunder: arm\n"))
    camera2 = wbbin.move_to_bin(repo, "project", "camera", now=later)
    wbbin.move_to_bin(repo, "project", "rover", now=later + datetime.timedelta(seconds=5))
    restored = wbbin.restore_entry(repo, "project", camera2.entry)
    assert restored.dropped_link == ("rover", "arm") and restored.kept_link is None
    camera_doc = _plain(repo / "projects/camera/project.yaml")
    assert "parent" not in camera_doc and "under" not in camera_doc
    assert validate_data_repo(repo).ok


def test_restore_refuses_an_active_id_and_unknown_entries(repo: Path) -> None:
    moved = wbbin.move_to_bin(repo, "project", "other", now=NOW)
    _write(repo, "projects/other/project.yaml", _project("other"))
    with pytest.raises(EditError) as exc:
        wbbin.restore_entry(repo, "project", moved.entry)
    assert exc.value.status_code == 409
    # The same id used by a learning path also blocks it (ids are unique across both)
    (repo / "projects/other/project.yaml").unlink()
    (repo / "projects/other").rmdir()
    _write(
        repo,
        "learning/other/path.yaml",
        "schema_version: 1\nid: other\nname: O\nstatus: active\nupdated: 2026-12-01\n",
    )
    with pytest.raises(EditError) as exc:
        wbbin.restore_entry(repo, "project", moved.entry)
    assert exc.value.status_code == 409

    for kind, entry in (
        ("project", "nope--20261209T143005Z"),
        ("learning", moved.entry),
        ("project", ".."),
    ):
        with pytest.raises(EditError) as exc:
            wbbin.restore_entry(repo, kind, entry)  # type: ignore[arg-type]
        assert exc.value.status_code == 404


def test_restore_takes_repos_off_the_ignore_list_and_drops_dangling_related(repo: Path) -> None:
    rover = wbbin.move_to_bin(repo, "project", "rover", now=NOW)
    optics = wbbin.move_to_bin(repo, "learning", "optics", now=NOW)
    wbbin.move_to_bin(repo, "project", "other", now=NOW)
    assert len(wbbin.load_ignored_repos(repo)) == 2

    restored = wbbin.restore_entry(repo, "project", rover.entry)
    assert restored.unignored_repos == 2
    assert wbbin.load_ignored_repos(repo) == []
    assert wbbin.restore_message(restored) == "restore(rover): from bin"

    # optics was binned with related_projects [other]; other is in the bin now
    restored = wbbin.restore_entry(repo, "learning", optics.entry)
    assert restored.related_dropped == ["other"]
    assert _plain(repo / "learning/optics/path.yaml")["related_projects"] == []
    assert validate_data_repo(repo).ok


def test_find_entry_by_id_or_name_newest_first(repo: Path) -> None:
    first = wbbin.move_to_bin(repo, "project", "other", now=NOW)
    wbbin.restore_entry(repo, "project", first.entry)
    second = wbbin.move_to_bin(repo, "project", "other", now=NOW + datetime.timedelta(hours=1))
    assert wbbin.find_entry(repo, "other").entry == second.entry
    assert wbbin.find_entry(repo, second.entry).entry == second.entry
    with pytest.raises(EditError):
        wbbin.find_entry(repo, first.entry)  # restored, so no longer in the bin
    with pytest.raises(EditError):
        wbbin.find_entry(repo, "missing")
    # A second delete within the same second gets the next free stamp
    wbbin.restore_entry(repo, "project", second.entry)
    (repo / "bin" / "projects" / second.entry).mkdir(parents=True)
    third = wbbin.move_to_bin(repo, "project", "other", now=NOW + datetime.timedelta(hours=1))
    assert third.entry == "other--20261209T153006Z"


def test_purge_expired_one_and_all(repo: Path) -> None:
    old = wbbin.move_to_bin(repo, "project", "other", now=NOW, retention_days=1)
    new = wbbin.move_to_bin(repo, "learning", "optics", now=NOW)
    wbbin.move_to_bin(repo, "project", "camera", now=NOW)

    assert wbbin.purge_expired(repo, NOW + datetime.timedelta(hours=23)) == []
    gone = wbbin.purge_expired(repo, NOW + datetime.timedelta(days=1))
    assert [e.entry for e in gone] == [old.entry]
    assert not (repo / "bin" / "projects" / old.entry).exists()
    assert wbbin.purge_expired_message(1) == "purge: 1 bin entry past 30 days"

    entry = wbbin.purge_entry(repo, "learning", new.entry)
    assert wbbin.purge_one_message(entry) == "purge(learning/optics): delete permanently"
    with pytest.raises(EditError) as exc:
        wbbin.purge_entry(repo, "learning", new.entry)
    assert exc.value.status_code == 404

    assert len(wbbin.purge_all(repo)) == 1
    assert wbbin.list_entries(repo) == []
    # The ignore list outlives the purge
    assert len(wbbin.load_ignored_repos(repo)) == 0  # camera and other had no repos
    assert validate_data_repo(repo).ok


def test_ignore_list_matching_and_link_removal(repo: Path) -> None:
    wbbin.move_to_bin(repo, "project", "rover", now=NOW)
    ignored = wbbin.load_ignored_repos(repo)
    assert wbbin.is_repo_ignored(ignored, ROOT_A, None)
    assert wbbin.is_repo_ignored(ignored, None, "SOMEONE/Rover")
    assert wbbin.is_repo_ignored(ignored, ROOT_B, "x/y")
    assert not wbbin.is_repo_ignored(ignored, "c" * 40, "someone/else")
    assert wbbin.remove_ignored_repos(repo, [(None, "someone/rover")]) == 1
    assert [e["root_commit"] for e in wbbin.load_ignored_repos(repo)] == [ROOT_B]


def test_bin_paths_and_shape_validation(repo: Path) -> None:
    allowed = [
        "bin/ignored-repos.yaml",
        "bin/projects/rover--20261209T143005Z/project.yaml",
        "bin/projects/rover--20261209T143005Z/deleted.yaml",
        "bin/learning/optics--20261209T143005Z/path.yaml",
        "bin/learning/optics--20261209T143005Z/deleted.yaml",
        "bin/learning/optics--20261209T143005Z/topics/lenses.md",
    ]
    refused = [
        "bin/notes.txt",
        "bin/projects/rover/project.yaml",
        "bin/projects/rover--20261209T143005Z/path.yaml",
        "bin/projects/rover--20261209T143005Z/topics/a.md",
        "bin/learning/optics--2026-12-09/path.yaml",
        "bin/other/x--20261209T143005Z/deleted.yaml",
    ]
    assert all(is_allowed_repo_relative_path(p) for p in allowed)
    assert not any(is_allowed_repo_relative_path(p) for p in refused)

    moved = wbbin.move_to_bin(repo, "project", "rover", now=NOW)
    deleted_rel = f"bin/projects/{moved.entry}/deleted.yaml"
    deleted = repo / deleted_rel
    deleted.write_text(
        "kind: learning\nid: other\nname: 5\ndeleted_at: soon\npurge_at: 2027-01-08T14:30:05Z\n"
        "detached: [Bad Id]\nextra: 1\n",
        encoding="utf-8",
    )
    errors = validate_bin_file(deleted, deleted_rel).errors
    joined = "\n".join(errors)
    for needle in (
        "unknown key(s) extra",
        "kind must be",
        "id must match",
        "name must be",
        "deleted_at must be",
        "detached must be",
    ):
        assert needle in joined
    assert not validate_data_repo(repo).ok

    (repo / "bin/ignored-repos.yaml").write_text(
        "repos:\n  - project: rover\n  - nope\nother: 1\n", encoding="utf-8"
    )
    errors = validate_bin_file(repo / "bin/ignored-repos.yaml", "bin/ignored-repos.yaml").errors
    assert any("needs github or root_commit" in e for e in errors)
    assert any("must be a mapping" in e for e in errors)
    assert any("unknown key(s) other" in e for e in errors)

    deleted.unlink()
    assert any("missing deleted.yaml" in e for e in validate_data_repo(repo).errors)
