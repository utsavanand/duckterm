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
