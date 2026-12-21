"""A workspace's Flows tab: its repositories, the automations and commands
of the MetaHarnesses enabled for it, and flows its own agents started."""

import json
import subprocess
from pathlib import Path

import pytest

from duckterm.autopilot import workspace
from duckterm.kits import api as kits_api


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    workspace._slugs.clear()
    return tmp_path


def _repo(path: Path, origin: str) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
    return path


def _run(project: Path, run_id: str, session: str, started: int) -> None:
    run = project / ".duckterm" / "runs" / run_id
    run.mkdir(parents=True)
    state = {
        "run_id": run_id,
        "flow": "autopilot/ship",
        "state": "running",
        "started_at": started,
        "executor_state": {"session": session},
        "attempts": [],
    }
    (run / "run.json").write_text(json.dumps(state))


def test_a_workspace_lists_its_repos_enabled_automations_and_its_agents_runs(
    home: Path,
) -> None:
    main = _repo(home / "duckterm", "git@github.com:o/duckterm.git")
    other = _repo(home / "kaho", "https://github.com/o/kaho")
    linked = home / "linked"  # an agent's own worktree of the main checkout
    subprocess.run(
        [
            "git",
            "-C",
            str(main),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
        check=True,
    )
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(linked)], check=True)
    kaho = home / "kaho" / "sub"  # a folder inside a checkout
    kaho.mkdir()
    plain = home / "plain"
    plain.mkdir()
    sessions = [
        {"session_key": "s1", "name": "release-dev", "worktree_path": str(main)},
        {"session_key": "s2", "name": "", "cwd": str(plain)},
        {"session_key": "s3", "name": "gone", "cwd": str(home / "deleted")},
        {"session_key": "s4", "name": "", "worktree_path": str(linked)},
        {"session_key": "s5", "name": "", "cwd": str(kaho)},
    ]
    _run(main, "r-1", "s1", 100)
    _run(main, "r-2", "s2", 200)  # its session ran elsewhere, but it's still this workspace's
    _run(main, "r-3", "outsider", 300)
    _run(other, "r-4", "s1", 400)  # a folder no session here ran in (s5 ran in a subfolder)
    kits_api._save_policies({"autopilot": {"scope": "workspaces", "workspaces": ["ws"]}})

    shown = workspace.flows("ws", sessions)

    assert shown["repos"] == ["o/duckterm", "o/kaho"]
    assert {a["id"] for a in shown["automations"]} == {
        "autopilot/issue-to-merge",
        "autopilot/fix-failing-ci",
    }
    assert "/ship" in shown["commands"]
    assert [(r["run_id"], r["agent"]) for r in shown["hand_runs"]] == [
        ("r-2", "s2"),
        ("r-1", "release-dev"),
    ]
    # a workspace the MetaHarness isn't enabled for offers none of it
    elsewhere = workspace.flows("ws2", sessions)
    assert (elsewhere["automations"], elsewhere["commands"]) == ([], [])


def test_the_autopilot_page_sees_only_hand_runs_still_going_with_their_workspace(
    home: Path,
) -> None:
    repo = _repo(home / "r", "https://github.com/o/r")
    sessions = [
        {"session_key": "a", "name": "release-dev", "grp": "DT", "cwd": str(repo)},
        {"session_key": "b", "name": "", "grp": "Kaho", "cwd": str(repo)},
    ]
    _run(repo, "r-1", "a", 100)
    _run(repo, "r-2", "b", 200)
    _run(repo, "r-3", "a", 300)
    state = repo / ".duckterm" / "runs" / "r-3" / "run.json"
    state.write_text(state.read_text().replace('"running"', '"succeeded"'))
    going = workspace.active_hand_runs(sessions)
    assert [(r["run_id"], r["agent"], r["workspace"]) for r in going] == [
        ("r-2", "b", "Kaho"),
        ("r-1", "release-dev", "DT"),
    ]
