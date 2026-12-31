"""Combine the server's own saves with what was pushed to GitHub in the meantime.

Works on a worktree checked out at the server's commit and leaves the combined files in it; the
caller checks and commits them. Cards that changed on both sides are merged item by item
(workbench.merge); a card that one side moved to the bin takes the other side's edits with it, so
they are there when it is restored.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from workbench import bin as wbbin
from workbench.edits import collect_item_ids
from workbench.gitops import run_git, show_file_at_ref
from workbench.merge import CardKind, Clash, merge_card, merge_today
from workbench.validate import (
    BIN_IGNORED_REPOS,
    TODAY_FILE,
    CheckCache,
    ValidationResult,
    validate_any_file,
    validate_data_repo,
)
from workbench.yamlio import (
    dump_yaml_roundtrip,
    load_yaml_roundtrip,
    load_yaml_str_roundtrip,
    to_plain_python,
)

_KINDS: dict[str, CardKind] = {"projects": "project", "learning": "learning"}


class CombineError(RuntimeError):
    """The two versions could not be combined into valid data; nothing was changed."""


@dataclass
class _Sides:
    """The three versions of the repository, and the worktree that becomes the combined one."""

    wt: Path
    base: str
    here: str
    there: str
    env: dict[str, str] | None
    clashes: list[Clash] = field(default_factory=list)
    # Files merged from two versions, and so the first suspects when the result is not valid
    merged: list[str] = field(default_factory=list)

    def read(self, ref: str, path: str) -> str | None:
        return show_file_at_ref(self.wt, ref, path, env=self.env)

    def doc(self, ref: str, path: str) -> Any:
        text = self.read(ref, path)
        return load_yaml_str_roundtrip(text) if text else {}

    def changed(self, side: str) -> set[str]:
        """Paths this side added, edited or deleted."""
        args = ["diff", "--name-only", "--no-renames", "-z", self.base, side]
        return {p for p in run_git(args, cwd=self.wt, env=self.env).stdout.split("\0") if p}

    def files(self, ref: str) -> set[str]:
        args = ["ls-tree", "-r", "--name-only", "-z", ref]
        return {p for p in run_git(args, cwd=self.wt, env=self.env).stdout.split("\0") if p}

    def take(self, path: str, exists: bool) -> None:
        """Take over GitHub's version of a file (or that it is gone)."""
        if exists:
            run_git(["checkout", self.there, "--", path], cwd=self.wt, env=self.env)
        else:
            self.remove(path)

    def remove(self, path: str) -> None:
        file = self.wt / path
        file.unlink(missing_ok=True)
        folder = file.parent
        while folder != self.wt and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent


def _card_kind(path: str) -> CardKind | None:
    """The kind of card a file is (`projects/<id>/project.yaml`, `learning/<id>/path.yaml`)."""
    parts = path.split("/")
    kind = _KINDS.get(parts[0])
    return kind if kind and len(parts) == 3 and parts[2] == wbbin.MAIN_FILES[kind] else None


def _binned(before: set[str], after: set[str]) -> dict[str, str]:
    """Cards one side deleted: `projects/<id>` -> their new folder in the bin."""
    out: dict[str, str] = {}
    for path in sorted(after - before):
        parts = path.split("/")
        if parts[0] == wbbin.BIN_DIR and len(parts) == 4 and parts[3] == wbbin.DELETED_FILE:
            card = f"{parts[1]}/{parts[2].split('--', 1)[0]}"
            if not any(p.startswith(f"{card}/") for p in after):
                out[card] = "/".join(parts[:3])
    return out


def _merge_yaml(sides: _Sides, path: str, merge: Callable[[Any, Any, Any], list[Clash]]) -> None:
    target = sides.wt / path
    here = load_yaml_roundtrip(target)
    sides.clashes += merge(sides.doc(sides.base, path), here, sides.doc(sides.there, path))
    dump_yaml_roundtrip(here, target)
    sides.merged.append(path)


def _merge_both_edited(sides: _Sides, path: str) -> None:
    kind = _card_kind(path)
    if kind is not None:
        _merge_yaml(sides, path, lambda b, h, t: merge_card(kind, path, b, h, t))
    elif path == TODAY_FILE:
        _merge_yaml(sides, path, lambda b, h, t: merge_today(path, b, h, t))
    elif path == BIN_IGNORED_REPOS:
        _merge_yaml(sides, path, lambda b, h, t: merge_today(path, b, h, t))
    else:
        _keep_whole_file(sides, path)


def _keep_whole_file(sides: _Sides, path: str) -> None:
    """Keep the server's file and offer the other one as a whole."""
    here, there = sides.read(sides.here, path), sides.read(sides.there, path)
    sides.clashes.append(Clash("value", path, None, "file", here, there, card_name=path))


def _merge_into_bin(sides: _Sides, path: str, entry: str, edited: str, binned: str) -> None:
    """One side deleted a card, the other edited it: the edits go into the copy in the bin."""
    rest = path.split("/", 2)[2]
    target = sides.wt / entry / rest
    kind = _card_kind(path)
    text = sides.read(edited, path)
    if text is None:
        return
    if kind is None or not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return
    # `here` wins a clash, so the server's version goes there whichever side deleted the card
    edited_doc, binned_doc = load_yaml_str_roundtrip(text), load_yaml_roundtrip(target)
    here, there = (edited_doc, binned_doc) if binned == sides.there else (binned_doc, edited_doc)
    rel = f"{entry}/{rest}"
    sides.clashes += merge_card(kind, rel, sides.doc(sides.base, path), here, there)
    dump_yaml_roundtrip(here, target)
    name = str(here.get("name") or path)
    sides.clashes.append(Clash("kept", rel, None, "", None, None, card_name=name))


def _combine_files(sides: _Sides) -> None:
    changed_here, changed_there = sides.changed(sides.here), sides.changed(sides.there)
    files_base = sides.files(sides.base)
    files_here, files_there = sides.files(sides.here), sides.files(sides.there)
    bin_here, bin_there = _binned(files_base, files_here), _binned(files_base, files_there)
    into_bin: list[tuple[str, str, str, str]] = []

    for path in sorted(changed_there):
        card = "/".join(path.split("/")[:2])
        twice = next((c for c, e in bin_there.items() if path.startswith(f"{e}/")), None)
        if twice in bin_here:
            continue  # deleted on both sides: one copy in the bin is enough
        here, there = path in files_here, path in files_there
        if path not in changed_here:
            if card in bin_here and there:
                into_bin.append((path, bin_here[card], sides.there, sides.here))
            else:
                sides.take(path, there)
        elif not there and not here:
            continue
        elif not here:
            if card in bin_here:
                into_bin.append((path, bin_here[card], sides.there, sides.here))
            else:
                sides.take(path, True)
        elif not there:
            if card in bin_there:
                into_bin.append((path, bin_there[card], sides.here, sides.there))
        elif sides.read(sides.here, path) != sides.read(sides.there, path):
            _merge_both_edited(sides, path)

    # Files added here to a card that was deleted there
    for path in sorted(changed_here - changed_there):
        card = "/".join(path.split("/")[:2])
        if card in bin_there and path in files_here:
            into_bin.append((path, bin_there[card], sides.here, sides.there))
    # Last, when the copies in the bin are in place
    for path, entry, edited, binned in into_bin:
        _merge_into_bin(sides, path, entry, edited, binned)
        sides.remove(path)


def _repair_links(sides: _Sides) -> None:
    """Undo links to a card or item that the other side deleted, as deleting it here would."""
    projects = {p.parent.name: p for p in (sides.wt / "projects").glob("*/project.yaml")}
    docs = {pid: load_yaml_roundtrip(path) for pid, path in projects.items()}
    for pid, doc in docs.items():
        parent = doc.get("parent")
        if not parent:
            continue
        under = doc.get("under")
        if parent in docs and under in collect_item_ids(docs[parent]):
            continue
        here = {"parent": parent, "under": under}
        rel = f"projects/{pid}/project.yaml"
        for key in here:
            doc.pop(key, None)
        dump_yaml_roundtrip(doc, projects[pid])
        name = str(doc.get("name") or pid)
        sides.clashes.append(Clash("kept", rel, None, "parent", here, None, card_name=name))
    for path in (sides.wt / "learning").glob("*/path.yaml"):
        wbbin.drop_missing_related(sides.wt, path)


def _check(sides: _Sides, cache: CheckCache) -> ValidationResult:
    res = validate_data_repo(sides.wt, cache)
    if not res.ok:
        _repair_links(sides)
        res = validate_data_repo(sides.wt, cache)
    return res


def combine(
    wt: Path, base: str, here: str, there: str, cache: CheckCache, env: dict[str, str] | None = None
) -> list[Clash]:
    """Bring the changes between `base` and `there` into the worktree, which is at `here`.

    Returns the clashes. Raises CombineError when no valid combination was found.
    """
    sides = _Sides(wt, base, here, there, env)
    _combine_files(sides)
    res = _check(sides, cache)
    if not res.ok:
        # Two edits can be fine apart and wrong together (each adds half of a dependency loop).
        # Such a card stays as it is here, and the other version is offered as a whole
        for path in sides.merged:
            if validate_any_file(wt / path).ok:
                continue
            (wt / path).write_text(sides.read(here, path) or "", encoding="utf-8")
            sides.clashes = [c for c in sides.clashes if c.path != path]
            _keep_whole_file(sides, path)
            plain = to_plain_python(load_yaml_roundtrip(wt / path))
            sides.clashes[-1].card_name = str(plain.get("name") or path)
        res = _check(sides, cache)
    if not res.ok:
        raise CombineError("; ".join(res.errors[:3]))
    return sides.clashes
