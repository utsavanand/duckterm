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


@pytest.fixture
def git_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, list[str]]]:
    """Every git call review makes: the directory and its arguments."""
    calls: list[tuple[Path, list[str]]] = []
    real = git._git

    def recording(path: Any, args: list[str], *rest: Any, **kwargs: Any) -> Any:
        calls.append((Path(path).resolve(), list(args)))
        return real(path, args, *rest, **kwargs)

    monkeypatch.setattr(git, "_git", recording)
    return calls


@pytest.mark.parametrize("how", ["gitdir file", "nested repository"])
def test_a_repository_planted_inside_a_launched_folder_gets_only_the_scope_probe(
    git_repo: Path,
    planted: tuple[Path, Path],
    git_calls: list[tuple[Path, list[str]]],
    how: str,
) -> None:
    """Security on #591 at b6ea0ba8: the check ran on the reported path, and
    git then ran in whatever repository owned it."""
    import shutil

    evil, marker = planted
    sub = git_repo / "sub"
    if how == "gitdir file":
        sub.mkdir()
        (sub / ".git").write_text(f"gitdir: {evil / '.git'}\n")
    else:
        shutil.move(str(evil), str(sub))
        evil = sub
    mirrors = set((git.paths.home() / "mirrors").glob("*.git"))
    row = {"session_key": "agent", "name": "agent", "cwd": str(sub), "updated_at": 2**40}
    owners = lists.branch_owners([("agent", 1, f"cd {sub} && git push origin topic", "/")])
    assert lists._worktree_branch(row) is None
    assert lists.build([row], owners=owners) == {"rows": [], "repos": []}
    assert owners == {}
    assert fleet_pulse.clones([row], 0) == {}
    with pytest.raises(git.ReviewGitError):
        git.run(sub, "status")
    with pytest.raises(workspace.ReviewError):
        workspace.resolve(str(sub), "topic")
    inside = [args for path, args in git_calls if path.is_relative_to(sub.resolve())]
    assert inside and all(args[0] == "rev-parse" and "--show-toplevel" in args for args in inside)
    assert not any(path.is_relative_to(evil.resolve()) for path, _ in git_calls if evil != sub)
    assert set((git.paths.home() / "mirrors").glob("*.git")) == mirrors
    assert not marker.exists()


def test_a_rewritten_commondir_does_not_widen_the_launched_roots(
    git_repo: Path, tmp_path: Path, planted: tuple[Path, Path]
) -> None:
    """Security LOW on #591: .git → gitdir → commondir is the agent's to
    rewrite, so pointing commondir at a bigger repository made it a root."""
    from duckterm.kits import api as kits_api

    evil, _ = planted
    made, older = tmp_path / "made", tmp_path / "older"
    run(git_repo, "worktree", "add", "-q", str(made), "-b", "made")
    run(git_repo, "worktree", "add", "-q", str(older), "-b", "older")
    kits_api.remember_launch("made-by-duckterm", str(made), str(git_repo))
    kits_api.remember_launch("record-without-repo", str(older))
    for name in ("made", "older"):
        (git_repo / ".git" / "worktrees" / name / "commondir").write_text(f"{evil / '.git'}\n")
    roots = set(git.launched_roots())
    assert evil.resolve() not in roots
    # The launcher's record still names the main repository.
    assert git_repo.resolve() in roots and made.resolve() in roots


def test_a_symlinked_launch_record_is_ignored_and_a_deleted_session_forgets_its_own(
    tmp_path: Path, planted: tuple[Path, Path], launch: Any
) -> None:
    """Security LOW on #591: agents can write under the DuckTerm home."""
    from duckterm.kits import api as kits_api

    evil, _ = planted
    target = tmp_path / "record.json"
    target.write_text(f'{{"folder": "{evil}"}}\n')
    link = kits_api._launch_file("planted")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    assert str(evil) not in kits_api.launch_folders()
    kits_api.remember_launch("deleted", str(tmp_path))
    kits_api.forget_launch("deleted")
    assert kits_api.launch_folder("deleted") is None


def test_a_fork_counts_as_launched_only_when_its_parent_was(
    git_repo: Path, tmp_path: Path, planted: tuple[Path, Path]
) -> None:
    """Security LOW on #591: a hook-only parent's repo_path is whatever its
    hooks reported."""
    from types import SimpleNamespace

    from duckterm.kits import api as kits_api
    from duckterm.server import Server

    evil, _ = planted
    server = SimpleNamespace()
    server._remember_launch = Server._remember_launch.__get__(server)  # type: ignore[attr-defined]
    fork = Server._remember_fork.__get__(server)  # type: ignore[attr-defined]
    kits_api.remember_launch("launched-parent", str(git_repo))
    fork("launched-parent", "good-child", tmp_path / "wt-good", git_repo)
    fork("hook-only-parent", "bad-child", tmp_path / "wt-bad", evil)
    fork("launched-parent", "moved-child", tmp_path / "wt-moved", evil)
    assert kits_api.launch_record("good-child") == {
        "folder": str(tmp_path / "wt-good"),
        "repo": str(git_repo),
    }
    assert kits_api.launch_record("bad-child") is None
    assert kits_api.launch_record("moved-child") is None
