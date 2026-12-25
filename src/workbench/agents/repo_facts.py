"""What a repository says about itself: the facts a blank card is filled from.

Reads git objects only (README, planning files, file names, commit subjects), so it works the same
on a local repo and on a temporary clone that has no working tree. Source code is never read,
except for TODO comments in a local repo.
"""

from __future__ import annotations

import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from workbench.config import WorkbenchLocalConfig
from workbench.discovery.local import scan_local_repos
from workbench.gitops import run_git
from workbench.privacy import scan_text_value

README_CHARS = 7000
PLAN_CHARS = 3000
MAX_PLANS = 2
MAX_FILES = 150
MAX_COMMITS = 60
MAX_TODOS = 20
LINE_CHARS = 200

_README_RE = re.compile(r"^readme(\.(md|markdown|rst|txt))?$", re.IGNORECASE)
_PLAN_RE = re.compile(r"(^|/)(todo|plan|roadmap|progress)[^/]*\.(md|txt)$", re.IGNORECASE)
# Files that say nothing about what the project does
_NOISE_RE = re.compile(
    r"(^|/)(node_modules|\.?venv|site-packages|__pycache__|vendor|dist|build)/"
    r"|\.(png|jpe?g|gif|webp|svg|ico|pdf|csv|lock|pyc|map|woff2?|ttf)$",
    re.IGNORECASE,
)


def _without_private(text: str) -> str:
    """Drop lines with a secret, email, private address or local path, so the AI never sees them."""
    return "\n".join(line for line in text.splitlines() if not scan_text_value(line, "facts"))


def _file(repo: Path, path: str, limit: int) -> str:
    text = run_git(["show", f"HEAD:{path}"], cwd=repo, check=False).stdout
    return text[:limit].strip()


def _todos(repo: Path) -> list[str]:
    out = run_git(["grep", "-nIwE", "TODO|FIXME", "HEAD", "--"], cwd=repo, check=False).stdout
    lines = [line.removeprefix("HEAD:") for line in out.splitlines()]
    kept = [line for line in lines if not _NOISE_RE.search(line.split(":", 1)[0])]
    return [line[:LINE_CHARS] for line in kept[:MAX_TODOS]]


def collect(repo: Path, name: str, read_todos: bool) -> str | None:
    """The facts of one repo as text for the prompt; None when it has no files."""
    listed = run_git(["ls-tree", "-r", "--name-only", "HEAD"], cwd=repo, check=False).stdout
    files = [f for f in listed.splitlines() if not _NOISE_RE.search(f)]
    if not files:
        return None
    parts = [f"Repository: {name}"]
    readme = next((f for f in files if _README_RE.match(f)), None)
    parts.append(f"README:\n{_file(repo, readme, README_CHARS) if readme else '(none)'}")
    for plan in [f for f in files if _PLAN_RE.search(f)][:MAX_PLANS]:
        parts.append(f"{plan}:\n{_file(repo, plan, PLAN_CHARS)}")
    parts.append(f"Files ({len(files)}):\n" + "\n".join(files[:MAX_FILES]))
    log = run_git(
        ["log", "--no-merges", "-n", str(MAX_COMMITS), "--format=%as %s"], cwd=repo, check=False
    ).stdout
    commits = [line[:LINE_CHARS] for line in log.splitlines()]
    parts.append("Latest commits:\n" + "\n".join(commits))
    if read_todos and (todos := _todos(repo)):
        parts.append("TODO comments:\n" + "\n".join(todos))
    # Filtered once, as a whole, so that no part (file names included) can be left out
    return _without_private("\n\n".join(parts))


def github_url(slug: str, data_repo_url: str) -> str:
    """A clone address using the same way in (SSH or HTTPS) that works for the data repo."""
    if data_repo_url.startswith("https://"):
        return f"https://github.com/{slug}.git"
    return f"git@github.com:{slug}.git"


@contextmanager
def _temporary_clone(url: str) -> Iterator[Path | None]:
    """A bare, shallow clone that fetches file contents only when they are read."""
    with tempfile.TemporaryDirectory(prefix="workbench-facts-") as tmp:
        dest = Path(tmp) / "repo"
        depth = str(MAX_COMMITS)
        args = ["clone", "--quiet", "--bare", "--filter=blob:none", "--depth", depth, url]
        done = run_git([*args, str(dest)], check=False)
        yield dest if done.returncode == 0 else None


def local_repos_by_root(cfg: WorkbenchLocalConfig) -> dict[str, Path]:
    """{root commit: folder} of the repos in the scan folders."""
    return {repo.root_commit: path for path, repo in scan_local_repos(cfg)}


def facts_for(repos: list[dict], local: dict[str, Path], cfg: WorkbenchLocalConfig) -> str | None:
    """The facts of a project's repos (the first three), from this machine or else from GitHub."""
    found: list[str] = []
    for repo in repos[:3]:
        name = str(repo.get("name") or "repo")
        if path := local.get(str(repo.get("root_commit"))):
            text = collect(path, name, read_todos=True)
        elif slug := repo.get("github"):
            with _temporary_clone(github_url(str(slug), cfg.data_repo_url)) as clone:
                text = collect(clone, name, read_todos=False) if clone else None
        else:
            text = None
        if text:
            found.append(text)
    return "\n\n----\n\n".join(found) or None
