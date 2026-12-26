"""A git command whose connection has died is stopped, so it cannot block later updates."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from workbench import gitops


@pytest.fixture
def dead_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo whose SSH remote never answers, as after the laptop slept during a push."""
    ssh = tmp_path / "ssh"
    ssh.write_text("#!/bin/sh\nexec sleep 20\n", encoding="utf-8")
    ssh.chmod(0o755)
    monkeypatch.setenv("GIT_SSH_COMMAND", str(ssh))
    monkeypatch.setattr(gitops, "TIMEOUT_SECONDS", 1.0)
    repo = tmp_path / "repo"
    gitops.init_repo(repo)
    (repo / "a.txt").write_text("a", encoding="utf-8")
    gitops.commit_all(repo, "First")
    gitops.run_git(["remote", "add", "origin", "git@example.com:me/data.git"], cwd=repo)
    return repo


def test_a_push_or_fetch_without_an_answer_fails_instead_of_waiting(dead_remote: Path) -> None:
    started = time.monotonic()
    assert gitops.push_head_to_branch(dead_remote) is False  # callers fetch and try again
    with pytest.raises(gitops.GitError, match="stopped after 1 seconds"):
        gitops.fetch_origin(dead_remote)
    assert time.monotonic() - started < 10
