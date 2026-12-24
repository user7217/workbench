"""Which commits built an item, kept as the item's `refs` (short commit ids).

The headless updater sees the commits made since the last message. One whose subject ends with an
item's id, as in "fix(app): retry lost packets (radio-link)", belongs to that item; for the others
the agent picks an item from the list. Only components have `refs`, so commits of a top-level
phase or topic are not kept. No file names are stored: a commit already leads to them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ruamel.yaml.comments import CommentedSeq

from workbench import edits
from workbench.gitops import run_git
from workbench.models import Component

SHA_LENGTH = 12
MAX_NEW_COMMITS = 10
# The oldest are dropped, so an item that is worked on for months does not grow without end
MAX_REFS = 20

# GitHub appends " (#12)" to the subject of a squashed pull request
_PR_SUFFIX = re.compile(r"\s*\(#\d+\)$")
_ITEM_SUFFIX = re.compile(r"\(([a-z0-9-]+)\)$")


@dataclass(frozen=True)
class NewCommit:
    sha: str
    subject: str


def new_commits(repo_top: Path, previous: str | None, head: str = "HEAD") -> list[NewCommit]:
    """The commits made since `previous`, oldest first, without merges."""
    if not previous:
        return []
    log = run_git(
        ["log", "--no-merges", f"-n{MAX_NEW_COMMITS}", "--format=%H %s", f"{previous}..{head}"],
        cwd=repo_top,
        check=False,
    )
    if log.returncode != 0:  # e.g. the previous commit is gone after a rebase
        return []
    pairs = [line.partition(" ") for line in log.stdout.splitlines() if line]
    return [NewCommit(sha[:SHA_LENGTH], subject) for sha, _, subject in reversed(pairs)]


def named_item(subject: str) -> str | None:
    """The item id a commit subject ends with, in parentheses."""
    match = _ITEM_SUFFIX.search(_PR_SUFFIX.sub("", subject.strip()))
    return match.group(1) if match else None


def split_named(
    commits: list[NewCommit], ids: set[str]
) -> tuple[dict[str, str], tuple[NewCommit, ...]]:
    """({commit: the item its subject names}, the commits that name none of `ids`)."""
    named = {c.sha: item for c in commits if (item := named_item(c.subject)) in ids}
    return named, tuple(c for c in commits if c.sha not in named)


def link_commits(doc: Any, links: dict[str, str]) -> list[tuple[str, str]]:
    """Add each commit to its item's refs; returns the (item, commit) pairs that were new."""
    added: list[tuple[str, str]] = []
    for sha, item_id in links.items():
        found = edits.locate_project_item(doc, item_id)
        if found is None or found.is_group:
            continue
        refs = edits.child_list(found.node, edits.field_order(Component), key="refs")
        if any(str(ref).startswith(sha) or sha.startswith(str(ref)) for ref in refs):
            continue
        refs.append(edits.yaml_text(sha))
        if len(refs) > MAX_REFS:
            found.node["refs"] = CommentedSeq(refs[-MAX_REFS:])
        added.append((item_id, sha))
    return added
