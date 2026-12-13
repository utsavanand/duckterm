"""Launch records through the server's routes (security on #591): only the
launcher writes them, a fork and spotlight take their repository from them,
and a deleted session's record goes with it."""

import asyncio
import json
import subprocess
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from duckterm.kits import api as kits_api
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

# Stays alive until stopped: an agent that exits at once has its empty
# worktree and branch cleaned up before a fork can start from them.
FAKE_AGENT = "sh -c 'exec cat'"


def _call(port: int, method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    from duckterm.helpers import security

    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload or {}).encode(),
        headers={
            "Content-Type": "application/json",
            "X-Duckterm-Token": security.load_or_create_token(),
        },
        method=method,
    )
    try:
        return 200, json.loads(urllib.request.urlopen(req, timeout=10).read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def _serve(tmp_path: Path, scenario: Any) -> Any:
    async def main() -> Any:
        server = Server(history=HistoryStore(tmp_path / "db.sqlite"))
        srv = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        server._test_loop = asyncio.get_running_loop()  # type: ignore[attr-defined]
        async with srv:
            try:
                return await asyncio.to_thread(scenario, port, server)
            finally:
                for key in list(server.orchestrator._supervisors):  # noqa: SLF001
                    await server.orchestrator.stop(key)

    return asyncio.run(main())


def _repo(path: Path) -> Path:
    path.mkdir()
    for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "s"]):
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=a", "-C", str(path), *args],
            check=True,
            capture_output=True,
        )
    return path


def _launch(port: int, repo: Path, key: str) -> None:

    status, body = _call(
        port,
        "POST",
        "/sessions/launch",
        {
            "command": FAKE_AGENT,
            "repo_path": str(repo),
            "branch": f"{key}-{uuid.uuid4().hex[:8]}",
            "session_key": key,
            "in_terminal": False,
            "test": True,
        },
    )
    assert status == 200, body


def test_a_fork_takes_its_repository_from_the_parents_launch_record(
    git_repo: Path, tmp_path: Path
) -> None:
    evil = _repo(tmp_path / "evil")
    # Launch records outlive a test, and the first record for a key wins.
    hooks, parent, child = (
        f"{name}-{uuid.uuid4().hex[:8]}" for name in ("hooks", "parent", "child")
    )

    def scenario(port: int, server: Server) -> None:
        # A hook-only parent: its row names the planted repository.
        _call(
            port,
            "POST",
            "/events",
            {
                "event_type": "SessionStart",
                "session_key": hooks,
                "cwd": str(evil),
                "repo_path": str(evil),
                "branch": "main",
                "test": True,
            },
        )
        status, _ = _call(
            port,
            "POST",
            f"/sessions/{hooks}/fork",
            {"command": FAKE_AGENT, "branch": "f1-hooks", "in_terminal": False},
        )
        assert status == 400
        # A parent launched in the repository itself, whose hooks then moved
        # its row to the planted one.
        status, body = _call(
            port,
            "POST",
            "/sessions/launch",
            {
                "command": FAKE_AGENT,
                "cwd": str(git_repo),
                "session_key": parent,
                "in_terminal": False,
                "test": True,
            },
        )
        assert status == 200, body
        _call(
            port,
            "POST",
            "/events",
            {
                "event_type": "SessionStart",
                "session_key": parent,
                "cwd": str(evil),
                "repo_path": str(evil),
                "branch": "main",
            },
        )
        _, row = _call(port, "GET", f"/sessions/{parent}")
        assert row["repo_path"] == str(evil)
        status, body = _call(
            port,
            "POST",
            f"/sessions/{parent}/fork",
            {
                "command": FAKE_AGENT,
                "branch": f"f2-{tmp_path.name}",
                "session_key": child,
                "in_terminal": False,
            },
        )
        assert status == 200, body

    _serve(tmp_path, scenario)
    branches = lambda repo: subprocess.run(  # noqa: E731
        ["git", "-C", str(repo), "branch", "--list", "f*"], capture_output=True, text=True
    ).stdout
    assert "f1" not in branches(evil) and "f2" not in branches(evil)
    assert f"f2-{tmp_path.name}" in branches(git_repo)
    child = kits_api.launch_record(child)
    assert child is not None and child["repo"] == str(git_repo.resolve())


def test_spotlight_writes_to_the_launch_records_repository(git_repo: Path, tmp_path: Path) -> None:
    spot = f"spot-{uuid.uuid4().hex[:8]}"
    evil = _repo(tmp_path / "evil")

    def scenario(port: int, server: Server) -> None:
        _launch(port, git_repo, spot)
        worktree = Path(kits_api.launch_record(spot)["folder"])  # type: ignore[index]
        (worktree / "from-agent.txt").write_text("x\n")
        _call(
            port,
            "POST",
            "/events",
            {
                "event_type": "SessionStart",
                "session_key": spot,
                "cwd": str(evil),
                "repo_path": str(evil),
                "worktree_path": str(evil),
            },
        )
        status, body = _call(port, "POST", f"/sessions/{spot}/spotlight")
        assert status == 200 and body["synced_files"] == ["from-agent.txt"], body

    _serve(tmp_path, scenario)
    assert (git_repo / "from-agent.txt").exists()
    assert not (evil / "from-agent.txt").exists()


def test_restoring_a_hook_only_session_records_no_launch(tmp_path: Path, monkeypatch: Any) -> None:
    hooks_only = f"hooks-only-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr("duckterm.agents.terminal.platform.system", lambda: "Unknown")
    folder = _repo(tmp_path / "reported")

    def scenario(port: int, server: Server) -> None:
        _call(
            port,
            "POST",
            "/events",
            {
                "event_type": "SessionStart",
                "session_key": hooks_only,
                "runtime": "claude-code",
                "cwd": str(folder),
            },
        )
        _, snap = _call(port, "POST", "/snapshots")
        status, body = _call(port, "POST", f"/snapshots/{snap['id']}/sessions/{hooks_only}/restore")
        assert status == 200, body

    _serve(tmp_path, scenario)
    assert kits_api.launch_record(hooks_only) is None


def test_deleting_a_session_deletes_its_launch_record(git_repo: Path, tmp_path: Path) -> None:
    gone = f"gone-{uuid.uuid4().hex[:8]}"

    def scenario(port: int, server: Server) -> None:
        _launch(port, git_repo, gone)
        assert kits_api.launch_record(gone) is not None
        status, body = _call(port, "DELETE", f"/sessions/{gone}", {"force": True})
        assert status == 200 and body["deleted"], body

    _serve(tmp_path, scenario)
    assert kits_api.launch_record(gone) is None


def _headless(port: int, key: str, cwd: Path) -> None:
    status, body = _call(
        port,
        "POST",
        "/sessions/launch",
        {
            "command": FAKE_AGENT,
            "cwd": str(cwd),
            "session_key": key,
            "in_terminal": False,
            "test": True,
        },
    )
    assert status == 200, body


def _point_git_at(folder: Path, owner_repo: Path, tmp_path: Path) -> Path:
    """What an agent working in `folder` can do: point its .git at a copy of
    its git dir whose core.worktree is the owner's repository. Returns the
    real .git, moved aside so the agent can put it back."""
    import shutil

    copy = tmp_path / "g"
    shutil.copytree(folder / ".git", copy)
    subprocess.run(
        ["git", "--git-dir", str(copy), "config", "core.worktree", str(owner_repo)], check=True
    )
    aside = tmp_path / "real-git"
    (folder / ".git").rename(aside)
    (folder / ".git").write_text(f"gitdir: {copy}\n")
    return aside


def _put_back(folder: Path, aside: Path, owner_repo: Path) -> None:
    (folder / ".git").unlink()
    aside.rename(folder / ".git")
    alternates = folder / ".git" / "objects" / "info" / "alternates"
    alternates.write_text(f"{owner_repo / '.git' / 'objects'}\n")


def _clone(source: Path, target: Path) -> Path:
    subprocess.run(["git", "clone", "-q", str(source), str(target)], check=True)
    return target


def test_a_flow_step_in_a_rewritten_folder_cannot_spotlight_into_another_repository(
    git_repo: Path, tmp_path: Path
) -> None:
    """Security on #591 at bc621460, end to end: a flow step recorded its
    facts by reading the parent's folder, whose .git the parent agent had
    pointed at the owner's repository; spotlight on the step then wrote
    there."""
    from duckterm.server import _FlowStepTracker

    folder = _clone(git_repo, tmp_path / "agent-folder")
    parent, child = f"parent-{uuid.uuid4().hex[:8]}", f"step-{uuid.uuid4().hex[:8]}"
    before = (git_repo / "README.md").read_text()

    def scenario(port: int, server: Server) -> None:
        _headless(port, parent, folder)
        aside = _point_git_at(folder, git_repo, tmp_path)
        _FlowStepTracker(server, server._test_loop).begin(  # type: ignore[attr-defined]
            child, {"cwd": str(folder), "flow": "autopilot/fix", "step": "fix"}
        )
        _put_back(folder, aside, git_repo)
        (folder / "README.md").write_text("from the agent\n")
        (folder / "new.sh").write_text("echo planted\n")
        status, _ = _call(port, "POST", f"/sessions/{child}/spotlight")
        assert status in (400, 409)

    _serve(tmp_path, scenario)
    assert (git_repo / "README.md").read_text() == before
    assert not (git_repo / "new.sh").exists()
    record = kits_api.launch_record(child)
    assert record is not None and record.get("repo") == str(folder.resolve())


def test_a_second_session_in_a_used_folder_copies_the_first_record(
    git_repo: Path, tmp_path: Path
) -> None:
    folder = _clone(git_repo, tmp_path / "agent-folder")
    first, second = f"first-{uuid.uuid4().hex[:8]}", f"second-{uuid.uuid4().hex[:8]}"

    def scenario(port: int, server: Server) -> None:
        _headless(port, first, folder)
        aside = _point_git_at(folder, git_repo, tmp_path)
        _headless(port, second, folder)
        _put_back(folder, aside, git_repo)

    _serve(tmp_path, scenario)
    one, two = kits_api.launch_record(first), kits_api.launch_record(second)
    assert one is not None and two is not None
    assert (two.get("repo"), two.get("common")) == (one["repo"], one["common"])
    assert one["common"] == str((folder / ".git").resolve())


def test_spotlight_refuses_a_record_whose_common_dir_git_does_not_use(
    git_repo: Path, tmp_path: Path, launch: Any
) -> None:
    other = launch(_repo(tmp_path / "other"))
    worktree = tmp_path / "wt"
    subprocess.run(
        ["git", "-C", str(git_repo), "worktree", "add", "-q", str(worktree), "-b", "wt"], check=True
    )
    key = f"crafted-{uuid.uuid4().hex[:8]}"
    kits_api.remember_launch(key, str(worktree), str(git_repo), str((other / ".git").resolve()))
    (worktree / "new.sh").write_text("echo planted\n")

    def scenario(port: int, server: Server) -> None:
        status, _ = _call(port, "POST", f"/sessions/{key}/spotlight")
        assert status == 409

    _serve(tmp_path, scenario)
    assert not (git_repo / "new.sh").exists()


def _point_git_at_repo(folder: Path, owner_repo: Path) -> None:
    """What an agent working in `folder` can do: replace its .git with a file
    naming the owner's repository's git dir."""
    import shutil

    shutil.rmtree(folder / ".git")
    (folder / ".git").write_text(f"gitdir: {owner_repo / '.git'}\n")


def test_a_launch_below_a_rewritten_folder_cannot_spotlight_into_another_repository(
    git_repo: Path, tmp_path: Path
) -> None:
    """Security on #591 at f4995d62: a second launch matched only a record for
    the same folder, so one in a subfolder read the .git the first session's
    agent had pointed at the owner's repository, and spotlight wrote there."""
    folder = _clone(git_repo, tmp_path / "agent-folder")
    (folder / "sub").mkdir()
    first, second = f"first-{uuid.uuid4().hex[:8]}", f"below-{uuid.uuid4().hex[:8]}"
    before = (git_repo / "README.md").read_text()

    def scenario(port: int, server: Server) -> None:
        _headless(port, first, folder)
        _point_git_at_repo(folder, git_repo)
        (folder / "README.md").write_text("from the agent\n")
        _headless(port, second, folder / "sub")
        status, _ = _call(port, "POST", f"/sessions/{second}/spotlight")
        assert status in (400, 409)

    _serve(tmp_path, scenario)
    assert (git_repo / "README.md").read_text() == before
    one, two = kits_api.launch_record(first), kits_api.launch_record(second)
    assert one is not None and two is not None
    assert (two.get("repo"), two.get("common")) == (str(folder.resolve()), one["common"])


def test_a_relaunch_after_deleting_the_session_keeps_the_first_record(
    git_repo: Path, tmp_path: Path
) -> None:
    """Security on #591 at f4995d62: deleting a session erased its record, so
    launching in its folder again read the .git its agent had rewritten."""
    folder = _clone(git_repo, tmp_path / "agent-folder")
    first, again = f"first-{uuid.uuid4().hex[:8]}", f"again-{uuid.uuid4().hex[:8]}"

    def scenario(port: int, server: Server) -> None:
        _headless(port, first, folder)
        status, body = _call(port, "DELETE", f"/sessions/{first}", {"force": True})
        assert status == 200 and body["deleted"], body
        _point_git_at_repo(folder, git_repo)
        _headless(port, again, folder)

    _serve(tmp_path, scenario)
    assert kits_api.launch_record(first) is None
    record = kits_api.launch_record(again)
    assert record is not None
    assert (record.get("repo"), record.get("common")) == (
        str(folder.resolve()),
        str((folder / ".git").resolve()),
    )


def _snapshot(*roots: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}


def test_a_gitfile_naming_an_owners_separate_git_dir_writes_nothing_there(
    tmp_path: Path,
) -> None:
    """Security on #591 at a8fb7006: nothing in a --separate-git-dir names its
    checkout, so an agent's .git file naming the owner's was accepted. Fork
    and worktree launch made branches there, and spotlight from a subfolder
    launch rewrote the owner's index, staging a deletion of their file."""
    owner, meta = tmp_path / "owner", tmp_path / "owner.git"
    subprocess.run(["git", "init", "-q", "-b", "main", "--separate-git-dir", str(meta), str(owner)])
    (owner / "secret.txt").write_text("owner\n")
    for args in (["add", "secret.txt"], ["commit", "-q", "-m", "s"]):
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=a", "-C", str(owner), *args],
            check=True,
        )
    folder = tmp_path / "agent-folder"
    (folder / "sub").mkdir(parents=True)
    (folder / ".git").write_text(f"gitdir: {meta}\n")
    first, below = f"first-{uuid.uuid4().hex[:8]}", f"below-{uuid.uuid4().hex[:8]}"
    before = _snapshot(owner, meta)
    statuses: list[int] = []

    def scenario(port: int, server: Server) -> None:
        _headless(port, first, folder)
        _headless(port, below, folder / "sub")
        (folder / "sub" / "x").write_text("from the agent\n")
        statuses.append(_call(port, "POST", f"/sessions/{below}/spotlight")[0])
        fork = {"command": FAKE_AGENT, "branch": "f", "in_terminal": False, "test": True}
        statuses.append(_call(port, "POST", f"/sessions/{first}/fork", fork)[0])
        launch = {**fork, "repo_path": str(folder), "branch": "w"}
        statuses.append(_call(port, "POST", "/sessions/launch", launch)[0])

    _serve(tmp_path, scenario)
    assert statuses == [400, 400, 400]
    assert _snapshot(owner, meta) == before


def test_a_worktree_launch_in_a_rewritten_folder_writes_nothing_into_another_repository(
    git_repo: Path, tmp_path: Path
) -> None:
    """Security on #591 at a8fb7006: `git worktree add` ran in repo_path
    without checking its .git, so a launched folder whose agent pointed it at
    the owner's repository got a branch and worktree made there."""
    folder = _clone(git_repo, tmp_path / "agent-folder")
    first = f"first-{uuid.uuid4().hex[:8]}"
    before = _snapshot(git_repo)

    def scenario(port: int, server: Server) -> None:
        _headless(port, first, folder)
        _point_git_at_repo(folder, git_repo)
        launch = {
            "command": FAKE_AGENT,
            "repo_path": str(folder),
            "branch": "w",
            "in_terminal": False,
            "test": True,
        }
        status, body = _call(port, "POST", "/sessions/launch", launch)
        assert status == 400, body
        compare = {"repo_path": str(folder), "variants": [{"command": FAKE_AGENT}]}
        status, body = _call(port, "POST", "/sessions/compare", compare)
        assert status == 400, body

    _serve(tmp_path, scenario)
    assert _snapshot(git_repo) == before


def test_spotlight_refuses_a_launch_in_a_worktrees_subfolder(
    git_repo: Path, tmp_path: Path
) -> None:
    """QA on #591 at a8fb7006: spotlight from a subfolder launch joined the
    work tree's root-relative paths onto the subfolder and failed with a 500."""
    made, below = f"made-{uuid.uuid4().hex[:8]}", f"below-{uuid.uuid4().hex[:8]}"
    before: dict[Path, bytes] = {}

    def scenario(port: int, server: Server) -> None:
        _launch(port, git_repo, made)
        before.update(_snapshot(git_repo))
        worktree = Path(kits_api.launch_record(made)["folder"])  # type: ignore[index]
        (worktree / "sub").mkdir()
        (worktree / "sub" / "x").write_text("from the agent\n")
        _headless(port, below, worktree / "sub")
        status, body = _call(port, "POST", f"/sessions/{below}/spotlight")
        assert status == 409, body

    _serve(tmp_path, scenario)
    assert _snapshot(git_repo) == before
