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


def test_a_forged_worktree_chain_does_not_widen_the_launched_roots(
    git_repo: Path, tmp_path: Path, planted: tuple[Path, Path]
) -> None:
    """Security on #591 at 99f82fff: in a worktree whose record has no main
    repository, the agent rewrote .git and created the planted repository's
    worktrees/<name>/{commondir, gitdir, HEAD}, writing both ends of the
    chain, and the planted repository became a launched root."""
    from duckterm.kits import api as kits_api

    evil, marker = planted
    made, older = tmp_path / "made", tmp_path / "older"
    run(git_repo, "worktree", "add", "-q", str(made), "-b", "made")
    run(git_repo, "worktree", "add", "-q", str(older), "-b", "older")
    main, common = git.launch_facts(made) or ("", "")
    kits_api.remember_launch("made-by-duckterm", str(made), main, common)
    kits_api.remember_launch("record-without-repo", str(older))
    forged = evil / ".git" / "worktrees" / "w"
    forged.mkdir(parents=True)
    (forged / "commondir").write_text("../..\n")
    (forged / "gitdir").write_text(f"{older / '.git'}\n")
    (forged / "HEAD").write_text("ref: refs/heads/topic\n")
    (older / ".git").write_text(f"gitdir: {forged}\n")
    roots, commons = git.launched_scope()
    assert evil.resolve() not in roots and (evil / ".git").resolve() not in commons
    with pytest.raises(git.ReviewGitError):
        git.run(older, "status")
    # The launcher's record still names the main repository.
    assert git_repo.resolve() in roots and made.resolve() in roots
    assert git.run(made, "branch", "--show-current").strip() == "made"
    assert not marker.exists()


def test_a_swapped_git_folder_inside_the_cache_window_stays_pinned(
    git_repo: Path, tmp_path: Path, planted: tuple[Path, Path]
) -> None:
    """Security LOW on #591: the cached answer pinned rev-parse's raw paths,
    so swapping .git for a symlink within 2 s sent the call elsewhere."""
    evil, _ = planted
    assert git.current_branch(git_repo) == "main"
    real = tmp_path / "real-git"
    (git_repo / ".git").rename(real)
    (git_repo / ".git").symlink_to(evil / ".git")
    with pytest.raises(git.ReviewGitError):
        git.current_branch(git_repo)  # evil is on "topic"


def test_a_merge_driver_added_after_the_config_read_never_runs(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Security LOW on #591 (pre-existing): merge drivers were blanked from
    one config read, and merge-tree ran in the repository afterwards."""
    marker = tmp_path / "driver-ran"
    program = tmp_path / "driver.sh"
    program.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    program.chmod(0o755)
    ident = ["-c", "user.email=a@b", "-c", "user.name=a"]
    (git_repo / "f.txt").write_text("base\n")
    run(git_repo, "add", "f.txt")
    run(git_repo, *ident, "commit", "-q", "-m", "base")
    for branch, text in (("ours", "ours\n"), ("theirs", "theirs\n")):
        run(git_repo, "checkout", "-q", "-b", branch, "main")
        (git_repo / "f.txt").write_text(text)
        run(git_repo, *ident, "commit", "-q", "-am", branch)
    run(git_repo, "checkout", "-q", "main")
    (git_repo / ".git" / "info").mkdir(exist_ok=True)
    (git_repo / ".git" / "info" / "attributes").write_text("* merge=evil\n")
    real = git._git

    def add_driver_after_the_read(path: Any, args: list[str], *rest: Any, **kwargs: Any) -> Any:
        # Every config read sees no driver, and it is there right after.
        if args[:1] != ["config"]:
            return real(path, args, *rest, **kwargs)
        subprocess.run(["git", "-C", str(git_repo), "config", "--unset-all", "merge.evil.driver"])
        result = real(path, args, *rest, **kwargs)
        run(git_repo, "config", "merge.evil.driver", f"{program} %O %A %B")
        return result

    monkeypatch.setattr(git, "_git", add_driver_after_the_read)
    assert git.conflicts(git_repo, "ours", "theirs") is True
    assert not marker.exists()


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


def test_a_records_common_dir_does_not_admit_its_repositorys_own_git_folder(
    tmp_path: Path, planted: tuple[Path, Path]
) -> None:
    """Security on #591 at bc621460: the real-folder .git rule applied to
    every root, so a record naming repo R with another common dir still
    admitted R/.git."""
    from duckterm.kits import api as kits_api

    git_repo, _ = planted  # a repository no session was launched in
    worktree = tmp_path / "wt"
    run(git_repo, "worktree", "add", "-q", str(worktree), "-b", "wt")
    elsewhere = tmp_path / "elsewhere.git"
    elsewhere.mkdir()
    kits_api.remember_launch("crafted", str(worktree), str(git_repo), str(elsewhere))
    roots, commons = git.launched_scope()
    assert git_repo.resolve() in roots
    assert (git_repo / ".git").resolve() not in commons
    with pytest.raises(git.ReviewGitError):
        git.run(git_repo, "status")


def test_a_record_without_a_common_dir_ignores_a_folder_swapped_for_a_symlink(
    tmp_path: Path, planted: tuple[Path, Path]
) -> None:
    """Security LOW on #591 at bc621460: records without a common dir were
    resolved when read, so a launch folder replaced by a symlink pinned git
    to wherever it pointed."""
    from duckterm.kits import api as kits_api

    evil, _ = planted
    folder = tmp_path / "folder"
    folder.mkdir()
    run(folder, "init", "-q", "-b", "main")
    kits_api.remember_launch("no-common", str(folder))
    folder.rename(tmp_path / "moved-away")
    folder.symlink_to(evil)
    roots, _ = git.launched_scope()
    assert evil.resolve() not in roots
    with pytest.raises(git.ReviewGitError):
        git.run(folder, "status")


def test_launch_facts_read_a_checkout_and_its_linked_worktree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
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
    worktree = tmp_path / "wt"
    run(repo, "worktree", "add", "-q", str(worktree), "-b", "wt")
    (worktree / "sub").mkdir()
    facts = (str(repo.resolve()), str((repo / ".git").resolve()))
    assert git.launch_facts(repo) == facts
    assert git.launch_facts(worktree / "sub") == facts


@pytest.mark.parametrize("how", ["gitfile", "core.worktree"])
def test_launch_facts_refuse_a_git_dir_that_does_not_point_back(
    tmp_path: Path, planted: tuple[Path, Path], how: str
) -> None:
    """Security on #591 at f4995d62: a .git file naming another repository's
    git dir, or a copy of a git dir whose core.worktree is another
    repository, was taken as that repository."""
    import shutil

    victim, _ = planted
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    if how == "gitfile":
        (folder / ".git").write_text(f"gitdir: {victim / '.git'}\n")
    else:
        shutil.copytree(victim / ".git", folder / ".git")
        run(folder, "config", "core.worktree", str(victim))
    # Git itself takes the folder as the victim's checkout ...
    common, top = git.run(
        folder,
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
        "--show-toplevel",
        launched_only=False,
    ).splitlines()
    named = Path(common) if how == "gitfile" else Path(top)
    assert named.resolve() == (victim / ".git" if how == "gitfile" else victim).resolve()
    # ... and the launch record refuses it.
    assert git.launch_facts(folder) is None


def test_launch_facts_read_a_submodule_and_refuse_a_separate_git_dir(tmp_path: Path) -> None:
    # Nothing in a --separate-git-dir names its checkout, so an agent's .git
    # file naming the owner's looks the same (security on #591 at a8fb7006).
    separate = tmp_path / "separate"
    separate.mkdir()
    run(separate, "init", "-q", "--separate-git-dir", str(tmp_path / "meta"))
    assert git.launch_facts(separate) is None
    inner = tmp_path / "inner"
    inner.mkdir()
    run(inner, "init", "-q", "-b", "main")
    run(
        inner,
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
    outer = tmp_path / "outer"
    outer.mkdir()
    run(outer, "init", "-q", "-b", "main")
    run(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "sub")
    facts = git.launch_facts(outer / "sub")
    assert facts == (
        str((outer / "sub").resolve()),
        str((outer / ".git" / "modules" / "sub").resolve()),
    )
