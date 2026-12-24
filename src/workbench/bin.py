"""The bin: deleted projects and learning paths, kept in workbench-data until their purge date.

Deleting a project or learning path moves its whole folder (``projects/<id>/`` or
``learning/<id>/``) to ``bin/projects/<id>--<UTCSTAMP>/`` or ``bin/learning/<id>--<UTCSTAMP>/``
with a ``deleted.yaml`` beside its files. Links to it go away in the same change: child
projects are detached, learning paths' ``related_projects`` drop it, and Today entries that
point at it are removed. The repos of a deleted project go on the permanent discovery ignore
list (``bin/ignored-repos.yaml``) so discovery never registers them again.

Every function here works on a checked-out data repo directory (a worktree) and only edits
files; committing and pushing is left to the callers (the CLI push pipeline, server writes).
Errors are ``EditError`` with the HTTP status the server reports (404 unknown, 409 id clash).
"""

from __future__ import annotations

import datetime
import math
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from workbench.commitmsg import build_message
from workbench.edits import EditError
from workbench.models import SLUG_PATTERN
from workbench.validate import TODAY_FILE
from workbench.yamlio import dump_yaml_roundtrip, load_yaml_roundtrip, to_plain_python

BinKind = Literal["project", "learning"]

BIN_DIR = "bin"
DELETED_FILE = "deleted.yaml"
IGNORED_REPOS_FILE = f"{BIN_DIR}/ignored-repos.yaml"
DEFAULT_RETENTION_DAYS = 30

# Folder under bin/ and under the repo root, and the main file, for each kind
KIND_DIRS: dict[str, str] = {"project": "projects", "learning": "learning"}
MAIN_FILES: dict[str, str] = {"project": "project.yaml", "learning": "path.yaml"}

STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
# <id>--<UTCSTAMP>; a slug never contains "--", so the split is unambiguous
ENTRY_RE = re.compile(r"^(?P<id>[a-z0-9]+(?:-[a-z0-9]+)*)--(?P<stamp>\d{8}T\d{6}Z)$")
_SLUG_RE = re.compile(SLUG_PATTERN)
_DELETED_KEYS = ("kind", "id", "name", "deleted_at", "purge_at", "detached")
_IGNORED_KEYS = ("github", "root_commit", "project", "deleted_at")


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def format_utc(when: datetime.datetime) -> str:
    """ISO 8601 in UTC with a Z suffix, to the second: 2026-12-09T14:30:05Z."""
    return when.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: object) -> datetime.datetime | None:
    """A stored timestamp (string, or the datetime YAML may load it as) as an aware UTC datetime."""
    if isinstance(value, datetime.datetime):
        when = value
    elif isinstance(value, str):
        try:
            when = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.UTC)
    return when.astimezone(datetime.UTC)


def days_left(purge_at: datetime.datetime, now: datetime.datetime) -> int:
    """Whole days until purge_at, rounded up (30 right after a 30-day delete), never below 0."""
    seconds = (purge_at - now).total_seconds()
    return max(0, math.ceil(seconds / 86400))


# ---------------------------------------------------------------------------
# Entries
# ---------------------------------------------------------------------------


@dataclass
class BinEntry:
    kind: BinKind
    entry: str
    id: str
    name: str
    deleted_at: datetime.datetime
    purge_at: datetime.datetime
    detached: list[str] = field(default_factory=list)
    path: Path | None = None

    def is_expired(self, now: datetime.datetime) -> bool:
        return self.purge_at <= now

    def to_dict(self, now: datetime.datetime) -> dict[str, Any]:
        """The entry as listed in the server snapshot's `bin`."""
        return {
            "kind": self.kind,
            "entry": self.entry,
            "id": self.id,
            "name": self.name,
            "deleted_at": format_utc(self.deleted_at),
            "purge_at": format_utc(self.purge_at),
            "days_left": days_left(self.purge_at, now),
            "detached": list(self.detached),
        }


def _load_plain(path: Path) -> Any:
    try:
        return to_plain_python(load_yaml_roundtrip(path))
    except Exception:
        return None


def check_deleted_doc(plain: Any, kind: str, entry: str) -> list[str]:
    """Shape errors of a bin entry's deleted.yaml (empty when it is fine)."""
    where = f"{BIN_DIR}/{KIND_DIRS.get(kind, kind)}/{entry}/{DELETED_FILE}"
    if not isinstance(plain, dict):
        return [f"{where}: must be a mapping"]
    errors: list[str] = []
    unknown = sorted(str(k) for k in plain if k not in _DELETED_KEYS)
    if unknown:
        errors.append(f"{where}: unknown key(s) {', '.join(unknown)}")
    if plain.get("kind") != kind:
        errors.append(f"{where}: kind must be '{kind}' for an entry under bin/{KIND_DIRS[kind]}/")
    m = ENTRY_RE.match(entry)
    if not isinstance(plain.get("id"), str) or not m or plain.get("id") != m.group("id"):
        errors.append(f"{where}: id must match the folder name '{entry}'")
    if not isinstance(plain.get("name"), str):
        errors.append(f"{where}: name must be a string")
    for key in ("deleted_at", "purge_at"):
        if parse_utc(plain.get(key)) is None:
            errors.append(f"{where}: {key} must be an ISO 8601 UTC timestamp")
    detached = plain.get("detached", [])
    if not isinstance(detached, list) or not all(
        isinstance(d, str) and _SLUG_RE.match(d) for d in detached
    ):
        errors.append(f"{where}: detached must be a list of ids")
    return errors


def _read_entry(kind: BinKind, entry_dir: Path) -> BinEntry | None:
    plain = _load_plain(entry_dir / DELETED_FILE)
    if check_deleted_doc(plain, kind, entry_dir.name):
        return None
    deleted_at = parse_utc(plain["deleted_at"])
    purge_at = parse_utc(plain["purge_at"])
    assert deleted_at is not None and purge_at is not None
    return BinEntry(
        kind=kind,
        entry=entry_dir.name,
        id=plain["id"],
        name=plain["name"],
        deleted_at=deleted_at,
        purge_at=purge_at,
        detached=list(plain.get("detached") or []),
        path=entry_dir,
    )


def entry_dirs(root: Path) -> list[tuple[BinKind, Path]]:
    """Every bin entry folder (valid or not) as (kind, folder)."""
    out: list[tuple[BinKind, Path]] = []
    for kind, sub in KIND_DIRS.items():
        base = root / BIN_DIR / sub
        if base.is_dir():
            out.extend((kind, p) for p in sorted(base.iterdir()) if p.is_dir())  # type: ignore[misc]
    return out


def list_entries(root: Path) -> list[BinEntry]:
    """Readable bin entries, newest first (entries with a broken deleted.yaml are left out)."""
    entries = [e for kind, d in entry_dirs(root) if (e := _read_entry(kind, d)) is not None]
    entries.sort(key=lambda e: (e.deleted_at, e.entry), reverse=True)
    return entries


def expired_entries(root: Path, now: datetime.datetime) -> list[BinEntry]:
    return [e for e in list_entries(root) if e.is_expired(now)]


def find_entry(root: Path, ref: str, kind: BinKind | None = None) -> BinEntry:
    """A bin entry by folder name (<id>--<stamp>), or the newest entry of a bare id. 404 if none."""
    entries = [e for e in list_entries(root) if kind is None or e.kind == kind]
    if ENTRY_RE.match(ref):
        matches = [e for e in entries if e.entry == ref]
    else:
        matches = [e for e in entries if e.id == ref]
    if not matches:
        raise EditError(f"No bin entry '{ref}'", status_code=404)
    return matches[0]


# ---------------------------------------------------------------------------
# Discovery ignore list (bin/ignored-repos.yaml)
# ---------------------------------------------------------------------------


def check_ignored_doc(plain: Any) -> list[str]:
    """Shape errors of bin/ignored-repos.yaml (empty when it is fine)."""
    where = IGNORED_REPOS_FILE
    if not isinstance(plain, dict):
        return [f"{where}: must be a mapping"]
    errors: list[str] = []
    unknown = sorted(str(k) for k in plain if k != "repos")
    if unknown:
        errors.append(f"{where}: unknown key(s) {', '.join(unknown)}")
    repos = plain.get("repos", [])
    if not isinstance(repos, list):
        return errors + [f"{where}: repos must be a list"]
    for index, item in enumerate(repos):
        label = f"{where}: repos[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label} must be a mapping")
            continue
        bad = sorted(str(k) for k in item if k not in _IGNORED_KEYS)
        if bad:
            errors.append(f"{label}: unknown key(s) {', '.join(bad)}")
        if not item.get("github") and not item.get("root_commit"):
            errors.append(f"{label}: needs github or root_commit")
        for key in ("github", "root_commit"):
            if key in item and not isinstance(item[key], str):
                errors.append(f"{label}: {key} must be a string")
        project = item.get("project")
        if project is not None and not (isinstance(project, str) and _SLUG_RE.match(project)):
            errors.append(f"{label}: project must be an id")
    return errors


def load_ignored_repos(root: Path) -> list[dict[str, Any]]:
    """The ignore list's entries; empty when the file is missing or unreadable."""
    plain = _load_plain(root / IGNORED_REPOS_FILE)
    if not isinstance(plain, dict) or not isinstance(plain.get("repos"), list):
        return []
    return [r for r in plain["repos"] if isinstance(r, dict)]


def repo_matches(entry: dict[str, Any], root_commit: str | None, github: str | None) -> bool:
    """An ignore entry matches a repo by root commit, or by GitHub name (case-insensitive)."""
    if root_commit and entry.get("root_commit") == root_commit:
        return True
    gh = entry.get("github")
    return bool(github and isinstance(gh, str) and gh.lower() == github.lower())


def is_repo_ignored(
    ignored: list[dict[str, Any]], root_commit: str | None, github: str | None
) -> bool:
    return any(repo_matches(entry, root_commit, github) for entry in ignored)


def _load_ignored_doc(root: Path) -> CommentedMap:
    path = root / IGNORED_REPOS_FILE
    doc = None
    if path.is_file():
        try:
            doc = load_yaml_roundtrip(path)
        except Exception:
            doc = None
    if not isinstance(doc, CommentedMap):
        doc = CommentedMap()
    if not isinstance(doc.get("repos"), list):
        doc["repos"] = CommentedSeq()
    return doc


def add_ignored_repos(
    root: Path, project_id: str, repos: list[dict[str, Any]], deleted_at: str
) -> int:
    """Add a deleted project's repos to the ignore list (skipping ones already on it)."""
    doc = _load_ignored_doc(root)
    seq = doc["repos"]
    added = 0
    for repo in repos:
        root_commit = repo.get("root_commit") if isinstance(repo.get("root_commit"), str) else None
        github = repo.get("github") if isinstance(repo.get("github"), str) else None
        if not root_commit and not github:
            continue
        if any(isinstance(e, dict) and repo_matches(e, root_commit, github) for e in seq):
            continue
        node = CommentedMap()
        if github:
            node["github"] = github
        if root_commit:
            node["root_commit"] = root_commit
        node["project"] = project_id
        node["deleted_at"] = deleted_at
        seq.append(node)
        added += 1
    if added:
        dump_yaml_roundtrip(doc, root / IGNORED_REPOS_FILE)
    return added


def remove_ignored_repos(root: Path, repos: list[tuple[str | None, str | None]]) -> int:
    """Drop ignore entries matching any (root_commit, github) pair; returns how many went."""
    path = root / IGNORED_REPOS_FILE
    if not path.is_file():
        return 0
    doc = _load_ignored_doc(root)
    seq = doc["repos"]
    keep = [
        e
        for e in seq
        if not (isinstance(e, dict) and any(repo_matches(e, rc, gh) for rc, gh in repos))
    ]
    removed = len(seq) - len(keep)
    if removed:
        doc["repos"] = CommentedSeq(keep)
        dump_yaml_roundtrip(doc, path)
    return removed


# ---------------------------------------------------------------------------
# Move to the bin
# ---------------------------------------------------------------------------


@dataclass
class MoveResult:
    kind: BinKind
    id: str
    entry: str
    name: str
    purge_at: str
    detached: list[str]
    related_removed: list[str]
    today_removed: int
    ignored_repos: int


def entity_dir(root: Path, kind: BinKind, entity_id: str) -> Path:
    return root / KIND_DIRS[kind] / entity_id


def active_kind(root: Path, entity_id: str) -> BinKind | None:
    """Which kind of active entry uses this id, if any (a project wins if both do)."""
    for kind in ("project", "learning"):
        if (entity_dir(root, kind, entity_id) / MAIN_FILES[kind]).is_file():
            return kind  # type: ignore[return-value]
    return None


def _project_files(root: Path) -> list[Path]:
    base = root / "projects"
    return sorted(base.glob("*/project.yaml")) if base.is_dir() else []


def _detach_children(root: Path, parent_id: str) -> list[str]:
    """Remove parent/under from every project whose parent is parent_id; returns their ids."""
    detached: list[str] = []
    for pfile in _project_files(root):
        if pfile.parent.name == parent_id:
            continue
        doc = load_yaml_roundtrip(pfile)
        if not isinstance(doc, CommentedMap) or doc.get("parent") != parent_id:
            continue
        doc.pop("parent", None)
        doc.pop("under", None)
        dump_yaml_roundtrip(doc, pfile)
        detached.append(pfile.parent.name)
    return detached


def _drop_related(root: Path, project_id: str) -> list[str]:
    """Remove project_id from every learning path's related_projects; returns the path ids."""
    changed: list[str] = []
    base = root / "learning"
    for lfile in sorted(base.glob("*/path.yaml")) if base.is_dir() else []:
        doc = load_yaml_roundtrip(lfile)
        related = doc.get("related_projects") if isinstance(doc, CommentedMap) else None
        if not isinstance(related, list) or project_id not in related:
            continue
        while project_id in related:
            related.remove(project_id)
        dump_yaml_roundtrip(doc, lfile)
        changed.append(lfile.parent.name)
    return changed


def _drop_today_entries(root: Path, kind: BinKind, entity_id: str) -> int:
    """Remove Today entries for the entity or any of its items; returns how many went."""
    path = root / TODAY_FILE
    if not path.is_file():
        return 0
    try:
        doc = load_yaml_roundtrip(path)
    except Exception:
        return 0
    entries = doc.get("entries") if isinstance(doc, CommentedMap) else None
    if not isinstance(entries, list):
        return 0
    keep = [
        e
        for e in entries
        if not (isinstance(e, dict) and e.get("kind") == kind and e.get("id") == entity_id)
    ]
    removed = len(entries) - len(keep)
    if removed:
        doc["entries"] = CommentedSeq(keep)
        dump_yaml_roundtrip(doc, path)
    return removed


def _free_entry_name(root: Path, kind: BinKind, entity_id: str, now: datetime.datetime) -> str:
    """<id>--<stamp>, moving the stamp on a second while that folder is already taken."""
    base = root / BIN_DIR / KIND_DIRS[kind]
    when = now
    while True:
        name = f"{entity_id}--{when.astimezone(datetime.UTC).strftime(STAMP_FORMAT)}"
        if not (base / name).exists():
            return name
        when += datetime.timedelta(seconds=1)


def move_to_bin(
    root: Path,
    kind: BinKind,
    entity_id: str,
    now: datetime.datetime | None = None,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> MoveResult:
    """Move projects/<id>/ (or learning/<id>/) into the bin and remove the links to it.

    404 when there is no such active entry. Nothing ever blocks a delete.
    """
    now = (now or utc_now()).replace(microsecond=0)
    src = entity_dir(root, kind, entity_id)
    main = src / MAIN_FILES[kind]
    if not main.is_file():
        label = "Project" if kind == "project" else "Learning path"
        raise EditError(f"{label} '{entity_id}' not found", status_code=404)

    plain = _load_plain(main)
    plain = plain if isinstance(plain, dict) else {}
    name = plain.get("name") if isinstance(plain.get("name"), str) else entity_id
    deleted_at = format_utc(now)
    purge_at = format_utc(now + datetime.timedelta(days=max(0, retention_days)))

    detached: list[str] = []
    related: list[str] = []
    ignored = 0
    if kind == "project":
        detached = _detach_children(root, entity_id)
        related = _drop_related(root, entity_id)
        repos = plain.get("repos") if isinstance(plain.get("repos"), list) else []
        ignored = add_ignored_repos(
            root, entity_id, [r for r in repos if isinstance(r, dict)], deleted_at
        )
    today_removed = _drop_today_entries(root, kind, entity_id)

    entry = _free_entry_name(root, kind, entity_id, now)
    dest = root / BIN_DIR / KIND_DIRS[kind] / entry
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))

    record = CommentedMap()
    record["kind"] = kind
    record["id"] = entity_id
    record["name"] = name
    record["deleted_at"] = deleted_at
    record["purge_at"] = purge_at
    record["detached"] = CommentedSeq(detached)
    record["detached"].fa.set_flow_style()
    dump_yaml_roundtrip(record, dest / DELETED_FILE)

    return MoveResult(
        kind=kind,
        id=entity_id,
        entry=entry,
        name=name,
        purge_at=purge_at,
        detached=detached,
        related_removed=related,
        today_removed=today_removed,
        ignored_repos=ignored,
    )


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------


@dataclass
class RestoreResult:
    kind: BinKind
    id: str
    entry: str
    # (parent, under) kept on the restored project, or the link that was dropped
    kept_link: tuple[str, str] | None = None
    dropped_link: tuple[str, str] | None = None
    unignored_repos: int = 0
    # related_projects of a restored learning path that no longer exist (removed on restore)
    related_dropped: list[str] = field(default_factory=list)


def _drop_missing_related(root: Path, path_file: Path) -> list[str]:
    """Remove related_projects entries naming no active project; returns the ids removed."""
    doc = load_yaml_roundtrip(path_file)
    related = doc.get("related_projects") if isinstance(doc, CommentedMap) else None
    if not isinstance(related, list):
        return []
    missing = [
        pid
        for pid in related
        if not (isinstance(pid, str) and (root / "projects" / pid / "project.yaml").is_file())
    ]
    if missing:
        doc["related_projects"] = CommentedSeq(p for p in related if p not in missing)
        dump_yaml_roundtrip(doc, path_file)
    return [str(m) for m in missing]


def _parent_has_item(root: Path, parent_id: str, under: str) -> bool:
    """Whether active project parent_id exists, is valid and has a phase/topic/component `under`."""
    from workbench.validate import validate_project_file

    pfile = root / "projects" / parent_id / "project.yaml"
    if not pfile.is_file():
        return False
    _, parent, _ = validate_project_file(pfile, expected_dir_id=parent_id)
    if parent is None:
        return False
    ids = {g.id for g in list(parent.phases) + list(parent.topics)}
    ids |= {c.id for c in parent.all_components()}
    return under in ids


def restore_entry(root: Path, kind: BinKind, entry: str) -> RestoreResult:
    """Move a bin entry back to projects/<id>/ (or learning/<id>/).

    404 when the entry does not exist; 409 when an active project or learning path already
    uses the id. A restored project keeps parent/under only if that parent and item still
    exist; its repos come off the discovery ignore list.
    """
    if kind not in KIND_DIRS:
        raise EditError(f"Unknown bin kind '{kind}' (expected project or learning)", 400)
    if not ENTRY_RE.match(entry):
        raise EditError(f"No bin entry '{entry}' among deleted {kind}s", status_code=404)
    src = root / BIN_DIR / KIND_DIRS[kind] / entry
    found = _read_entry(kind, src) if src.is_dir() else None
    if found is None:
        raise EditError(f"No bin entry '{entry}' among deleted {kind}s", status_code=404)
    entity_id = found.id
    clash = active_kind(root, entity_id)
    if clash is not None:
        label = "project" if clash == "project" else "learning path"
        raise EditError(
            f"Cannot restore '{entity_id}': an active {label} with that id exists",
            status_code=409,
        )

    dest = entity_dir(root, kind, entity_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    (dest / DELETED_FILE).unlink(missing_ok=True)
    _remove_if_empty(src.parent)

    result = RestoreResult(kind=kind, id=entity_id, entry=entry)
    if kind == "learning":
        result.related_dropped = _drop_missing_related(root, dest / MAIN_FILES[kind])
    if kind == "project":
        main = dest / MAIN_FILES[kind]
        doc = load_yaml_roundtrip(main)
        if isinstance(doc, CommentedMap):
            parent, under = doc.get("parent"), doc.get("under")
            if parent is not None or under is not None:
                link = (str(parent), str(under))
                if (
                    isinstance(parent, str)
                    and isinstance(under, str)
                    and _parent_has_item(root, parent, under)
                ):
                    result.kept_link = link
                else:
                    doc.pop("parent", None)
                    doc.pop("under", None)
                    dump_yaml_roundtrip(doc, main)
                    result.dropped_link = link
            repos = doc.get("repos")
            pairs = [
                (r.get("root_commit"), r.get("github"))
                for r in (repos if isinstance(repos, list) else [])
                if isinstance(r, dict)
            ]
            if pairs:
                result.unignored_repos = remove_ignored_repos(root, pairs)
    return result


# ---------------------------------------------------------------------------
# Purge
# ---------------------------------------------------------------------------


def _remove_if_empty(folder: Path) -> None:
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


def _remove_entry_dir(path: Path) -> None:
    shutil.rmtree(path)
    _remove_if_empty(path.parent)


def purge_entry(root: Path, kind: BinKind, entry: str) -> BinEntry:
    """Permanently remove one bin entry from the tree (git history keeps it). 404 if missing."""
    if kind not in KIND_DIRS:
        raise EditError(f"Unknown bin kind '{kind}' (expected project or learning)", 400)
    if not ENTRY_RE.match(entry):
        raise EditError(f"No bin entry '{entry}' among deleted {kind}s", status_code=404)
    path = root / BIN_DIR / KIND_DIRS[kind] / entry
    found = _read_entry(kind, path) if path.is_dir() else None
    if found is None:
        raise EditError(f"No bin entry '{entry}' among deleted {kind}s", status_code=404)
    _remove_entry_dir(path)
    return found


def purge_expired(root: Path, now: datetime.datetime | None = None) -> list[BinEntry]:
    """Remove every entry whose purge_at has passed; returns them."""
    now = now or utc_now()
    gone = expired_entries(root, now)
    for e in gone:
        assert e.path is not None
        _remove_entry_dir(e.path)
    return gone


def purge_all(root: Path) -> list[BinEntry]:
    """Empty the bin (every readable entry); returns the entries removed."""
    gone = list_entries(root)
    for e in gone:
        assert e.path is not None
        _remove_entry_dir(e.path)
    return gone


# ---------------------------------------------------------------------------
# Commit messages
# ---------------------------------------------------------------------------


def scope(kind: BinKind, entity_id: str) -> str:
    return entity_id if kind == "project" else f"learning/{entity_id}"


def delete_message(result: MoveResult, kind: str = "delete") -> str:
    summary = "move to bin"
    if result.detached:
        summary += f"; detached {', '.join(result.detached)}"
    return build_message(kind, summary, scope(result.kind, result.id))


def restore_message(result: RestoreResult, kind: str = "restore") -> str:
    return build_message(
        kind, "restore from bin" if kind != "restore" else "from bin", scope(result.kind, result.id)
    )


def _entries_noun(n: int) -> str:
    return f"{n} bin entry" if n == 1 else f"{n} bin entries"


def purge_expired_message(count: int, retention_days: int = DEFAULT_RETENTION_DAYS) -> str:
    return build_message("purge", f"{_entries_noun(count)} past {retention_days} days")


def purge_one_message(entry: BinEntry) -> str:
    return build_message("purge", "delete permanently", scope(entry.kind, entry.id))


def purge_all_message(count: int) -> str:
    return build_message("purge", f"empty the bin ({_entries_noun(count)})")
