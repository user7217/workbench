"""Repositories found on GitHub, saved as new projects like any other write of the server."""

from __future__ import annotations

from pathlib import Path

from workbench.discovery.register import (
    DiscoveredRepoCandidate,
    add_discovered_repos,
    discovery_message,
)
from workbench.server.sync import ServerState
from workbench.server.writes._transaction import _run_transaction


def save_discovered_repos(
    state: ServerState, candidates: list[DiscoveredRepoCandidate]
) -> list[str]:
    """Register the repositories that are not known yet; returns the new project ids."""
    registered: list[str] = []

    def edit(wt_dir: Path) -> str:
        registered.extend(add_discovered_repos(wt_dir, candidates))
        return discovery_message(registered, "GitHub discovery") if registered else ""

    _run_transaction(state, "discover", edit)
    return registered
