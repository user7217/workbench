"""The documentation keeps up with the code: commands, options, settings, routes and links."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import fields
from pathlib import Path

import pytest
import typer.main

from workbench.cli import app as cli_app
from workbench.config import WorkbenchLocalConfig

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
PAGES = [
    *(ROOT / name for name in ("README.md", "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md")),
    ROOT / "web" / "README.md",
    *sorted(DOCS.glob("*.md")),
]


def _commands(command, path: tuple[str, ...] = ("workbench",)) -> Iterator[tuple[str, list[str]]]:
    """Every command with its long options; a group counts when it runs without a subcommand."""
    subcommands = getattr(command, "commands", None)
    if subcommands is None or command.invoke_without_command and len(path) > 1:
        options = [o for p in command.params for o in p.opts if o.startswith("--")]
        yield " ".join(path), options
    for name, sub in (subcommands or {}).items():
        yield from _commands(sub, (*path, name))


def test_every_command_and_option_is_in_the_command_reference() -> None:
    rows = [r for r in (DOCS / "cli.md").read_text("utf-8").splitlines() if r.startswith("| `")]
    missing = []
    for command, options in _commands(typer.main.get_command(cli_app)):
        row = next((r for r in rows if re.match(rf"\| `{command}(?: [\[<\"][^`]*)?` \|", r)), None)
        if row is None:
            missing.append(command)
            continue
        missing += [f"{command} {o}" for o in options if not re.search(rf"{o}(?![\w-])", row)]
    assert not missing, f"not in docs/cli.md: {missing}"


def test_every_setting_is_in_the_configuration_reference() -> None:
    text = (DOCS / "configuration.md").read_text("utf-8")
    settings = [f.name for f in fields(WorkbenchLocalConfig)]
    missing = [s for s in settings if not re.search(rf"^{s} = ", text, re.MULTILINE)]
    server = "".join(p.read_text("utf-8") for p in (ROOT / "src/workbench/server").rglob("*.py"))
    server += (ROOT / "docker-compose.yml").read_text("utf-8")
    missing += [v for v in sorted(set(re.findall(r"WORKBENCH_[A-Z_]+", server))) if v not in text]
    assert not missing, f"not in docs/configuration.md: {missing}"


def _shape(route: str) -> str:
    return re.sub(r"\{+[^}]*\}+", "{}", route)


def test_every_route_is_in_the_api_reference() -> None:
    server = ROOT / "src/workbench/server"
    pattern = re.compile(r'@app\.(get|post)\(\s*f?"([^"]+)"')
    routes = {
        f"{method.upper()} {_shape(path.replace('{PREFIX}', '/agent/v1'))}"
        for name in ("app.py", "agent_api.py")
        for method, path in pattern.findall((server / name).read_text("utf-8"))
        if "full_path" not in path
    }
    text = (DOCS / "http-api.md").read_text("utf-8")
    documented = {_shape(r) for r in re.findall(r"^\| `((?:GET|POST) [^`]+)`", text, re.MULTILINE)}
    assert routes == documented


def _without_code(text: str) -> str:
    return re.sub(r"^ *```.*?^ *```", "", text, flags=re.MULTILINE | re.DOTALL)


def _anchors(page: Path) -> set[str]:
    """The heading anchors GitHub makes."""
    headings = re.findall(r"^#+ (.+)$", _without_code(page.read_text("utf-8")), re.MULTILINE)
    plain = [re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", h).strip().lower() for h in headings]
    return {re.sub(r"[^\w\- ]", "", h).replace(" ", "-") for h in plain}


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_between_documents_work(page: Path) -> None:
    text = re.sub(r"`[^`\n]*`(?!\])", "", _without_code(page.read_text("utf-8")))
    broken = []
    for link in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"[a-z]+:", link):
            continue
        path, _, anchor = link.partition("#")
        target = (page.parent / path).resolve() if path else page
        if not target.exists() or (
            anchor and target.suffix == ".md" and anchor not in _anchors(target)
        ):
            broken.append(link)
    assert not broken, f"broken links in {page.name}: {broken}"


def test_every_page_is_in_the_index() -> None:
    index = (DOCS / "README.md").read_text("utf-8")
    # reference.md only forwards old links to the pages it was split into
    skipped = {"README.md", "reference.md"}
    missing = [p.name for p in DOCS.glob("*.md") if p.name not in skipped and p.name not in index]
    assert not missing
