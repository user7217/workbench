"""Server background sync, full-repo validation, and atomic snapshot swap.

The server works in one of two ways (`ServerState.local_saves`, WORKBENCH_LOCAL_SAVES):

- off: GitHub has the data. A save is pushed before it counts, and a sync loads origin/<branch>.
- on: the server's own clone has the data, in the ref `refs/workbench/<branch>`. A save is a commit
  there and is done at once; `sync_once` then exchanges commits with GitHub in the background. When
  both have new commits they are combined (workbench.server.combine) into a merge commit, so the id
  of a commit never changes once a save has reported it.

No network is used while `_repo_lock` is held in the second way, so a slow GitHub never holds up a
save.
"""

from __future__ import annotations

import datetime
import json
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, get_args

from workbench import bin as wbbin
from workbench.agents.updater import read_health
from workbench.gitops import (
    GitError,
    clone_repo,
    commit_merge,
    create_worktree,
    fetch_origin,
    get_head_commit,
    is_ancestor,
    read_ref,
    remove_worktree,
    run_git,
)
from workbench.merge import Clash, ClashKind
from workbench.models import Today
from workbench.progress import build_progress, read_history
from workbench.server.combine import CombineError, combine
from workbench.validate import TODAY_FILE, CheckCache, CheckedRepo, check_data_repo
from workbench.yamlio import load_yaml_roundtrip, to_plain_python

MERGE_MESSAGE = "merge: changes from GitHub"
_MAX_EXCHANGE_ATTEMPTS = 3
_MAX_ERROR_LENGTH = 300
# A user name or token in a remote URL that git repeats in its message
_CREDENTIALS = re.compile(r"://[^/@\s]+@")


def empty_today() -> dict[str, Any]:
    """The snapshot's `today` value when the repository has no today.yaml (Today's Work on)."""
    return {"enabled": True, "day": None, "entries": []}


@dataclass
class SyncErrorInfo:
    commit: str
    file: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "commit": self.commit,
            "file": self.file,
            "message": self.message,
        }


class InvalidDataError(RuntimeError):
    """The data in a checkout has errors, so it was not loaded."""

    def __init__(self, commit: str, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.commit = commit
        self.errors = errors

    @property
    def file(self) -> str:
        return self.errors[0].split(":", 1)[0].strip() if ":" in self.errors[0] else "repository"


@dataclass
class Backup:
    """How far GitHub is behind the server's own copy (only with local saves)."""

    pending: int = 0
    # When the oldest save that is not on GitHub yet was made (ISO 8601)
    since: str | None = None
    # Why the last exchange with GitHub failed
    error: str | None = None


@dataclass
class ServerState:
    remote_url: str
    state_dir: Path
    branch: str = "main"
    env: dict[str, str] | None = None
    github_owners: list[str] = field(default_factory=list)
    github_read_token: str | None = None
    github_api_base: str = "https://api.github.com"
    # Days a deleted project or learning path stays in the bin (WORKBENCH_BIN_RETENTION_DAYS)
    bin_retention_days: int = wbbin.DEFAULT_RETENTION_DAYS

    snapshot: dict[str, Any] = field(
        default_factory=lambda: {
            "projects": [],
            "learning": [],
            "topic_markdowns": {},
            "today": empty_today(),
            "bin": [],
            "progress": {},
            "commit": None,
            "synced_at": None,
        }
    )
    last_good_commit: str | None = None
    last_checked_at: str | None = None
    last_error: SyncErrorInfo | None = None
    # Written by the headless updater on this machine; unset when it runs elsewhere (Docker)
    updater_health: Path | None = None
    # Save to the server's own clone first and send to GitHub in the background
    local_saves: bool = False
    backup: Backup = field(default_factory=Backup)
    # Called after a local save, so that the background loop sends it right away
    on_saved: Callable[[], None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Serializes every git operation on repo_dir (sync, dashboard writes, discovery).
    # Re-entrant because the write path calls sync_once while holding it.
    _repo_lock: threading.RLock = field(default_factory=threading.RLock)
    # One exchange with GitHub at a time (local saves only); taken before _repo_lock, never after
    _exchange_lock: threading.Lock = field(default_factory=threading.Lock)
    # Files that passed validation before; used under _repo_lock
    _checked: CheckCache = field(default_factory=CheckCache)

    @property
    def repo_dir(self) -> Path:
        return self.state_dir / "repo"

    @property
    def snapshot_path(self) -> Path:
        return self.state_dir / "snapshot.json"

    @property
    def work_root(self) -> Path:
        return self.state_dir / "work"

    @property
    def clashes_path(self) -> Path:
        return self.state_dir / "clashes.json"

    @property
    def remote_ref(self) -> str:
        return f"origin/{self.branch}"

    @property
    def local_ref(self) -> str:
        return f"refs/workbench/{self.branch}"

    @property
    def data_ref(self) -> str:
        """The ref that has the current data: what a save starts from."""
        return self.local_ref if self.local_saves else self.remote_ref

    def ensure_repo_cloned(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if not (self.repo_dir / ".git").exists():
            clone_repo(self.remote_url, self.repo_dir, branch=self.branch, env=self.env)

    def load_snapshot_from_disk(self) -> bool:
        """Restore snapshot from snapshot.json on startup if present."""
        if not self.snapshot_path.exists():
            return False
        try:
            data = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "projects" in data and "learning" in data:
                # A snapshot written before Today's Work existed has no `today` key
                data.setdefault("today", empty_today())
                data.setdefault("bin", [])
                data.setdefault("progress", {})
                with self._lock:
                    self.snapshot = data
                    self.last_good_commit = data.get("commit")
                return True
        except Exception:
            pass
        return False

    def sync_once(self, force: bool = False) -> bool:
        """Fetch origin/<branch>, validate in a staging worktree, and atomically swap snapshot.

        With local saves, also send the server's own commits to GitHub. Never raises: any failure
        is recorded (last_error, backup.error) and the previous snapshot is kept.
        """
        if self.local_saves:
            return self.exchange()
        with self._repo_lock:
            now_iso = datetime.datetime.now(datetime.UTC).isoformat()
            try:
                return self._sync_once_locked(force, now_iso)
            except Exception as exc:
                with self._lock:
                    self.last_checked_at = now_iso
                    self.last_error = SyncErrorInfo(
                        commit="unknown",
                        file="sync",
                        message=f"{type(exc).__name__}: {exc}",
                    )
                return False

    def _sync_once_locked(self, force: bool, now_iso: str) -> bool:
        try:
            self.ensure_repo_cloned()
            fetch_origin(self.repo_dir, branch=self.branch, env=self.env)
            fetched_commit = get_head_commit(self.repo_dir, self.remote_ref, env=self.env)
        except GitError as exc:
            with self._lock:
                self.last_checked_at = now_iso
                self.last_error = SyncErrorInfo(
                    commit="unknown",
                    file="git",
                    message=str(exc),
                )
            return False

        if not fetched_commit:
            with self._lock:
                self.last_checked_at = now_iso
            return False

        # Step 2: If origin/<branch> equals the last loaded commit and no prior error on it, stop
        with self._lock:
            if not force and fetched_commit == self.last_good_commit and self.last_error is None:
                self.last_checked_at = now_iso
                return True

        # Step 3: Check out fetched commit into a staging worktree, validate it and swap it in
        try:
            self._load_commit(fetched_commit, now_iso)
        except InvalidDataError as exc:
            self._record_invalid(exc, now_iso)
            return False
        return True

    # -- loading a checkout ---------------------------------------------------------------------

    def _load_commit(self, commit: str, now_iso: str, *, move_local_ref: bool = False) -> None:
        """Validate a commit and make it the snapshot; raises InvalidDataError and changes nothing
        when it has errors."""
        staging_wt = self.work_root / f"stage-{secrets.token_hex(4)}"
        create_worktree(self.repo_dir, staging_wt, ref=commit, env=self.env)
        try:
            snapshot = self.read_checkout(staging_wt, commit, now_iso)
            if move_local_ref:
                self.set_local_ref(commit)
            self.publish(snapshot)
        finally:
            remove_worktree(self.repo_dir, staging_wt, env=self.env)

    def read_checkout(self, root: Path, commit: str, now_iso: str | None = None) -> dict[str, Any]:
        """The snapshot of a worktree checked out at `commit`, after validating all of it."""
        checked = check_data_repo(root, self._checked)
        if not checked.result.ok:
            raise InvalidDataError(commit, checked.result.errors)
        return self._build_snapshot(root, checked, commit, now_iso or _now_iso())

    def _build_snapshot(
        self, root: Path, checked: CheckedRepo, commit: str, now_iso: str
    ) -> dict[str, Any]:
        history = read_history(root, self.env)
        projects = _by_name(checked.projects)
        return {
            "projects": projects,
            "learning": _by_name(checked.learning),
            "topic_markdowns": _read_topic_notes(root),
            "today": _read_today(root),
            # Deleted projects and learning paths; never part of projects/learning above
            "bin": _read_bin(root),
            "updated_at": _last_changed(root, self.env),
            # The build so far of every project (see workbench.progress)
            "progress": {str(p.get("id")): build_progress(p, history) for p in projects},
            "commit": commit,
            "synced_at": now_iso,
        }

    def publish(self, snapshot: dict[str, Any]) -> None:
        """Hand out this snapshot from now on, and keep it for the next start."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        _write_atomically(self.snapshot_path, json.dumps(snapshot, indent=2, sort_keys=True) + "\n")
        with self._lock:
            self.snapshot = snapshot
            self.last_good_commit = snapshot["commit"]
            self.last_checked_at = snapshot["synced_at"]
            self.last_error = None

    def _record_invalid(self, exc: InvalidDataError, now_iso: str) -> None:
        with self._lock:
            self.last_checked_at = now_iso
            self.last_error = SyncErrorInfo(commit=exc.commit, file=exc.file, message=str(exc))

    # -- local saves: the server's own copy and GitHub --------------------------------------------

    def set_local_ref(self, commit: str) -> None:
        run_git(["update-ref", self.local_ref, commit], cwd=self.repo_dir, env=self.env)

    def load_local_copy(self) -> bool:
        """Load the server's own copy at startup, without GitHub; False when there is none yet."""
        with self._repo_lock:
            if not (self.repo_dir / ".git").exists():
                return False
            commit = read_ref(self.repo_dir, self.local_ref, self.env)
            if commit is None:
                return False
            try:
                self._load_commit(commit, _now_iso())
            except (GitError, InvalidDataError, OSError):
                return False
            self.count_pending()
            return True

    def has_unsent_saves(self) -> bool:
        """Whether the server's own copy has saves that GitHub does not (as last seen)."""
        if not (self.repo_dir / ".git").exists():
            return False
        commit = read_ref(self.repo_dir, self.local_ref, self.env)
        return commit is not None and not is_ancestor(
            self.repo_dir, commit, self.remote_ref, self.env
        )

    def count_pending(self) -> None:
        """Work out how many saves GitHub does not have yet."""
        unsent = f"{self.remote_ref}..{self.local_ref}"
        args = ["log", "--no-merges", "--format=%cI", unsent]
        times = run_git(args, cwd=self.repo_dir, env=self.env, check=False).stdout.split()
        with self._lock:
            self.backup.pending = len(times)
            self.backup.since = times[-1] if times else None

    def exchange(self) -> bool:
        """Take over what is new on GitHub and send it what is new here. Never raises.

        Saves go on while this waits for GitHub; one made in the meantime is sent the next time.
        """
        with self._exchange_lock:
            error: str | None = None
            try:
                self._exchange()
            except InvalidDataError as exc:
                self._record_invalid(exc, _now_iso())
                error = "The version on GitHub has errors, so it was not taken over"
            except CombineError as exc:
                error = f"The changes here and on GitHub could not be combined: {exc}"
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            if error is not None:
                error = _CREDENTIALS.sub("://", " ".join(error.split()))[:_MAX_ERROR_LENGTH]
            with self._lock:
                self.last_checked_at = _now_iso()
                self.backup.error = error
                if error and self.last_good_commit is None and self.last_error is None:
                    self.last_error = SyncErrorInfo(commit="unknown", file="git", message=error)
            return error is None

    def _exchange(self) -> None:
        with self._repo_lock:
            self.ensure_repo_cloned()
        for _attempt in range(_MAX_EXCHANGE_ATTEMPTS):
            fetch_origin(self.repo_dir, branch=self.branch, env=self.env)
            with self._repo_lock:
                self._take_over_remote()
                commit = read_ref(self.repo_dir, self.local_ref, self.env)
                remote = get_head_commit(self.repo_dir, self.remote_ref, env=self.env)
            if commit is None or commit == remote:
                break
            target = f"{commit}:refs/heads/{self.branch}"
            proc = run_git(["push", "origin", target], cwd=self.repo_dir, env=self.env, check=False)
            if proc.returncode == 0:
                break
            if "rejected" not in proc.stderr:
                raise GitError(proc.stderr.strip() or "git push failed")
            # Someone else pushed in the meantime: take that over first
        else:
            raise GitError("GitHub kept getting new changes while sending; will try again")
        with self._repo_lock:
            self.count_pending()

    def _take_over_remote(self) -> None:
        """Bring new commits on GitHub into the server's own copy."""
        remote = get_head_commit(self.repo_dir, self.remote_ref, env=self.env)
        local = read_ref(self.repo_dir, self.local_ref, self.env)
        if remote is None:
            return
        now_iso = _now_iso()
        if local is None or (
            local != remote and is_ancestor(self.repo_dir, local, remote, self.env)
        ):
            self._load_commit(remote, now_iso, move_local_ref=True)
        elif is_ancestor(self.repo_dir, remote, local, self.env):
            if self.last_good_commit != local:
                self._load_commit(local, now_iso)
            with self._lock:
                self.last_error = None
        else:
            self._combine_with_remote(local, remote, now_iso)

    def _combine_with_remote(self, local: str, remote: str, now_iso: str) -> None:
        base = run_git(
            ["merge-base", local, remote], cwd=self.repo_dir, env=self.env, check=False
        ).stdout.strip()
        if not base:
            raise CombineError("they have no history in common")
        wt = self.work_root / f"merge-{secrets.token_hex(4)}"
        # GitHub's version has to be valid by itself, or its errors would look like ours
        create_worktree(self.repo_dir, wt, ref=remote, env=self.env)
        try:
            checked = check_data_repo(wt, self._checked).result
            if not checked.ok:
                raise InvalidDataError(remote, checked.errors)
            run_git(["checkout", "--detach", local], cwd=wt, env=self.env)
            clashes = combine(wt, base, local, remote, self._checked, self.env)
            commit = commit_merge(wt, MERGE_MESSAGE, remote, self.env)
            snapshot = self.read_checkout(wt, commit, now_iso)
            # Before the ref: after a crash in between, the same clashes are found again
            self._add_clashes(clashes, now_iso)
            self.set_local_ref(commit)
            self.publish(snapshot)
        finally:
            remove_worktree(self.repo_dir, wt, env=self.env)

    # -- clashes: edits that could not both be kept -----------------------------------------------

    def read_clashes(self) -> list[dict[str, Any]]:
        """Clashes the owner has not looked at yet, oldest first."""
        try:
            data = json.loads(self.clashes_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        entries = data if isinstance(data, list) else []
        return [c for c in entries if _is_clash(c)]

    def _add_clashes(self, clashes: list[Clash], now_iso: str) -> None:
        if not clashes:
            return
        known = {c["id"]: c for c in self.read_clashes()}
        for clash in clashes:
            clash.at = now_iso
            known.setdefault(clash.id, clash.to_dict())
        _write_atomically(self.clashes_path, json.dumps(list(known.values()), indent=2) + "\n")

    def drop_clash(self, clash_id: str) -> None:
        with self._repo_lock:
            left = [c for c in self.read_clashes() if c.get("id") != clash_id]
            _write_atomically(self.clashes_path, json.dumps(left, indent=2) + "\n")

    def get_status_dict(self) -> dict[str, Any]:
        failing = read_health(self.updater_health) if self.updater_health else None
        updater_error = failing and {k: failing.get(k) for k in ("failures", "since", "message")}
        clashes = self.read_clashes()
        with self._lock:
            return {
                "updater_error": updater_error,
                "last_good_commit": self.last_good_commit,
                "last_checked_at": self.last_checked_at,
                "last_error": self.last_error.to_dict() if self.last_error else None,
                # None when every save is pushed before it counts (local saves are off)
                "backup": asdict(self.backup) if self.local_saves else None,
                "clashes": [_brief_clash(c) for c in clashes],
            }

    def get_snapshot_dict(self) -> dict[str, Any]:
        """The snapshot as handed to a client (a shallow copy of the cached data)."""
        with self._lock:
            snapshot = dict(self.snapshot)
        # days_left counts down between syncs, so it is worked out on every read
        snapshot["bin"] = _bin_with_days_left(snapshot.get("bin") or [], wbbin.utc_now())
        return snapshot


_CLASH_KEYS = {"id", *(f.name for f in fields(Clash))}
_PLACE_KEYS = {"parent", "key"}


def _is_clash(entry: Any) -> bool:
    """Whether an entry of clashes.json can be used; anything else in there is ignored."""
    if not isinstance(entry, dict) or not entry.keys() >= _CLASH_KEYS:
        return False
    texts = _CLASH_KEYS - {"item", "here", "there"}
    if not all(isinstance(entry[k], str) for k in texts):
        return False
    if entry["kind"] not in get_args(ClashKind) or not isinstance(entry["item"], str | None):
        return False
    there = entry["there"]
    return entry["field"] != "place" or (isinstance(there, dict) and there.keys() >= _PLACE_KEYS)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _write_atomically(path: Path, text: str) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _brief_clash(clash: dict[str, Any]) -> dict[str, Any]:
    """A clash as the page gets it: whole files are too long to show."""
    return {**clash, "here": None, "there": None} if clash.get("field") == "file" else clash


def _by_name(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(cards, key=lambda card: str(card.get("name", "")).lower())


def _last_changed(repo_root: Path, env: dict[str, str] | None = None) -> dict[str, dict[str, str]]:
    """When each project and learning path last changed, from git history (ISO 8601, newest wins).

    The YAML `updated` field is only a date, so this gives the UI a precise "recently changed" order.
    """
    out: dict[str, dict[str, str]] = {"projects": {}, "learning": {}}
    proc = run_git(
        ["log", "--format=%x00%cI", "--name-only", "HEAD"], cwd=repo_root, env=env, check=False
    )
    if proc.returncode != 0:
        return out
    when = ""
    for line in proc.stdout.splitlines():
        if line.startswith("\x00"):
            when = line[1:]
            continue
        parts = line.strip().split("/")
        if len(parts) >= 2 and parts[0] in ("projects", "learning") and when:
            # git log lists newest commits first, so the first time seen is the latest change
            out[parts[0]].setdefault(parts[1], when)
    return out


def _read_bin(repo_root: Path) -> list[dict[str, Any]]:
    """The bin's entries, newest first, as the snapshot lists them (see workbench.bin)."""
    now = wbbin.utc_now()
    return [entry.to_dict(now) for entry in wbbin.list_entries(repo_root)]


def _bin_with_days_left(
    entries: list[dict[str, Any]], now: datetime.datetime
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in entries:
        purge_at = wbbin.parse_utc(entry.get("purge_at"))
        days = wbbin.days_left(purge_at, now) if purge_at else 0
        out.append({**entry, "days_left": days})
    return out


def expired_bin_entries(snapshot: dict[str, Any], now: datetime.datetime) -> list[dict[str, Any]]:
    """Snapshot bin entries whose purge_at has passed."""
    out = []
    for entry in snapshot.get("bin") or []:
        purge_at = wbbin.parse_utc(entry.get("purge_at"))
        if purge_at is not None and purge_at <= now:
            out.append(entry)
    return out


def _read_today(repo_root: Path) -> dict[str, Any]:
    """The stored Today's Work list (roots only, never expanded); empty without today.yaml.

    An entry for a whole project or learning path carries no `item` key. `enabled` is the
    Today's Work switch; the entries are handed out even when it is off.
    """
    path = repo_root / TODAY_FILE
    if not path.is_file():
        return empty_today()
    today = Today.model_validate(to_plain_python(load_yaml_roundtrip(path)))
    return {
        "enabled": today.enabled,
        "day": today.day,
        "entries": [entry.model_dump(exclude_none=True) for entry in today.entries],
    }


def _read_topic_notes(repo_root: Path) -> dict[str, str]:
    """Markdown notes of learning paths, keyed `<path id>/<topic id>`."""
    return {
        f"{note.parent.parent.name}/{note.stem}": note.read_text(encoding="utf-8")
        for note in sorted(repo_root.glob("learning/*/topics/*.md"))
    }
