"""Review runs git only in repositories DuckTerm launched sessions in
(security's launch-folder assignment): a session's cwd and push directories
are hook-reported, so an agent can aim them at a repository whose config
names a program."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from duckterm.core import fleet_pulse
from duckterm.review import git, lists, workspace


def run(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def planted(tmp_path: Path) -> tuple[Path, Path]:
    """A repository no session was launched in, on a branch, whose config and
    hooks run a program that leaves a marker. Returns (repo, marker)."""
    repo = tmp_path / "planted"
    marker = tmp_path / "ran"
    program = tmp_path / "program.sh"
    program.write_text(f"#!/bin/sh\ntouch {marker}\n")
    program.chmod(0o755)
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main")
    run(
        repo,
        "-c",
        "user.email=a@b",
        "-c",
        "user.name=a",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "s",
    )
    run(repo, "checkout", "-q", "-b", "topic")
    run(repo, "config", "core.fsmonitor", str(program))
    run(repo, "config", "core.sshCommand", str(program))
    run(repo, "config", "credential.helper", f"!{program}")
    run(repo, "remote", "add", "origin", "ssh://git@example.invalid/x.git")
    for hook in ("post-checkout", "reference-transaction", "fsmonitor-watchman"):
        (repo / ".git" / "hooks" / hook).write_text(f"#!/bin/sh\ntouch {marker}\n")
        (repo / ".git" / "hooks" / hook).chmod(0o755)
    return repo, marker


@pytest.fixture
def git_dirs(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every directory review's git runs in."""
    dirs: list[Path] = []
    real = git._git

    def recording(path: Any, *args: Any, **kwargs: Any) -> Any:
        dirs.append(Path(path).resolve())
        return real(path, *args, **kwargs)

    monkeypatch.setattr(git, "_git", recording)
    return dirs


def test_an_unlaunched_repository_gets_no_git_call_and_no_row(
    git_repo: Path, planted: tuple[Path, Path], git_dirs: list[Path]
) -> None:
    repo, marker = planted
    row = {"session_key": "agent", "name": "agent", "cwd": str(repo), "updated_at": 2**40}
    # Its cwd, and a push it reports from there.
    owners = lists.branch_owners([("agent", 1, f"cd {repo} && git push origin topic", "/")])
    result = lists.build([row], owners=owners)
    assert result == {"rows": [], "repos": []}
    assert owners == {}
    assert fleet_pulse.clones([row], 0) == {}
    with pytest.raises(workspace.ReviewError) as refused:
        workspace.resolve(str(repo), "topic")
    assert refused.value.status == 404
    assert not any(d.is_relative_to(repo.resolve()) for d in git_dirs)
    assert not marker.exists()


def test_a_launched_repository_and_its_duckterm_worktree_keep_their_rows(
    git_repo: Path, tmp_path: Path, launch: Any
) -> None:
    made = tmp_path / "made-by-duckterm"
    run(git_repo, "worktree", "add", "-q", str(made), "-b", "feature")
    launch(made)
    stray = tmp_path / "made-by-an-agent"
    run(git_repo, "worktree", "add", "-q", str(stray), "-b", "stray")
    root = str(git_repo.resolve())
    assert lists._worktree_branch({"cwd": str(git_repo)}) == (root, "main")
    assert lists._worktree_branch({"worktree_path": str(made)}) == (root, "feature")
    # A worktree an agent made outside the launched repository isn't guessed.
    assert lists._worktree_branch({"worktree_path": str(stray)}) is None
    assert workspace.resolve(root, "feature").branch == "feature"


def test_launch_roots_are_read_from_disk_and_never_the_home_folder(
    git_repo: Path, tmp_path: Path, launch: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = tmp_path / "wt"
    run(git_repo, "worktree", "add", "-q", str(worktree), "-b", "wt")
    sub = worktree / "pkg"
    sub.mkdir()
    launch(sub)
    roots = set(git.launched_roots())
    # A launch in a worktree's subfolder covers the worktree and the main repository.
    assert {sub.resolve(), worktree.resolve(), git_repo.resolve()} <= roots
    monkeypatch.setattr(Path, "home", lambda: git_repo)
    assert git_repo.resolve() not in git.launched_roots()


def test_a_flow_steps_repository_keeps_its_pr_row(tmp_path: Path) -> None:
    """Autopilot's flow runs its harness steps through the flow tracker, so
    DuckTerm launched them and their repository stays readable."""
    import asyncio
    import threading
    from types import SimpleNamespace

    from duckterm.server import Server, _FlowStepTracker

    repo = tmp_path / "flow-repo"
    repo.mkdir()
    run(repo, "init", "-q", "-b", "main")
    run(
        repo,
        "-c",
        "user.email=a@b",
        "-c",
        "user.name=a",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "s",
    )
    run(repo, "checkout", "-q", "-b", "autopilot/fix-ci")
    row = {"session_key": "step-1", "name": "step", "cwd": str(repo)}
    assert lists._worktree_branch(row) is None

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    server = SimpleNamespace(
        bus=SimpleNamespace(publish=lambda event: None),
        history=SimpleNamespace(set_intention=lambda *a: None),
        _session_env=lambda key: {},
    )
    server._remember_launch = Server._remember_launch.__get__(server)  # type: ignore[attr-defined]
    try:
        _FlowStepTracker(server, loop).begin(  # type: ignore[arg-type]
            "step-1", {"cwd": str(repo), "flow": "autopilot/fix-ci", "step": "fix"}
        )
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.close()
    root = str(repo.resolve())
    assert lists._worktree_branch(row) == (root, "autopilot/fix-ci")
    assert [r["path"] for r in lists.build([row])["repos"]] == [root]


def test_a_restore_keeps_the_original_launch_record(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from duckterm.kits import api as kits_api
    from duckterm.server import Server

    server = SimpleNamespace()
    first, moved = tmp_path / "first", tmp_path / "moved"
    Server._remember_launch(server, "restored", str(first))  # type: ignore[arg-type]
    Server._remember_launch(server, "restored", str(moved))  # type: ignore[arg-type]
    assert kits_api.launch_folder("restored") == str(first)
