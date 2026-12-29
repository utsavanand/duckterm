"""What a workspace's Flows tab shows: the GitHub repositories its sessions
run in, the automations and /commands of the MetaHarnesses enabled for it,
and the flows its agents started by hand. The session rows come from the
server thread, which owns the database."""

from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path
from typing import Any

from duckterm.autopilot import catalog
from duckterm.kits import api as kits_api
from duckterm.kits import runner

HAND_RUNS = 50
# An agent controls its checkout's .git, so a file read there is capped.
MAX_GIT_FILE = 64 * 1024
# Only a remote on github.com itself names a GitHub repository:
# https://evil.example/github.com/o/r is not o/r.
_GITHUB = re.compile(
    r"^(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
# A workspace's folders keep their origin for minutes at a time, and the tab
# polls; asking git for every folder on every poll costs a process each.
_SLUG_SECONDS = 60
_slugs: dict[str, tuple[float, str | None]] = {}


def _root(row: dict[str, Any]) -> str:
    return str(row.get("worktree_path") or row.get("repo_path") or row.get("cwd") or "")


def _slug(folder: str) -> str | None:
    now = time.monotonic()
    cached = _slugs.get(folder)
    if cached and now - cached[0] < _SLUG_SECONDS:
        return cached[1]
    try:
        url = _origin(Path(folder))
    except (OSError, UnicodeDecodeError):
        url = None
    match = _GITHUB.match(url.strip()) if url else None
    slug = f"{match[1]}/{match[2]}" if match else None
    _slugs[folder] = (now, slug)
    return slug


def _origin(folder: Path) -> str | None:
    """The origin URL in the git config of the checkout holding `folder`,
    read as text: running git there is limited to folders DuckTerm launched
    sessions in, and an agent's own worktree isn't one. Nothing here runs."""
    for d in (folder, *folder.parents):
        dot = d / ".git"
        if dot.is_dir():
            config = dot / "config"
            break
        if dot.is_file():  # a linked worktree: its git dir, then the shared one
            gitdir = d / _small_text(dot).strip().removeprefix("gitdir:").strip()
            common = gitdir / "commondir"
            if common.is_file():
                gitdir = gitdir / _small_text(common).strip()
            config = gitdir / "config"
            break
    else:
        return None
    section = ""
    for line in _small_text(config).splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == '[remote "origin"]' and line.split("=")[0].strip() == "url":
            return line.split("=", 1)[1].strip()
    return None


def _small_text(path: Path) -> str:
    """A git metadata file's text: a regular file, not a link, at most
    MAX_GIT_FILE. A FIFO would block a worker thread and /dev/zero never
    ends, so neither is read."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        data = os.read(fd, MAX_GIT_FILE + 1)
    finally:
        os.close(fd)
    if len(data) > MAX_GIT_FILE:
        raise OSError(f"{path} is larger than {MAX_GIT_FILE} bytes")
    return data.decode()


def repos(sessions: list[dict[str, Any]]) -> list[str]:
    """owner/name of every GitHub origin the workspace's sessions ran in."""
    return sorted({s for f in {_root(r) for r in sessions if _root(r)} if (s := _slug(f))})


def enabled(workspace: str) -> set[str]:
    return {
        name
        for name, policy in kits_api.policies().items()
        if kits_api.policy_matches(policy, workspace)
    }


def placement_error(entry: dict[str, Any], sessions: list[dict[str, Any]]) -> str:
    """Why an automation can't be saved where it says it is, or ""."""
    workspace = str(entry.get("workspace") or "")
    if not workspace:
        return "Set an automation up from a workspace's Flows tab"
    if entry["repo"] not in repos(sessions):
        return "Choose one of this workspace's repositories"
    kit = str(entry["flow"]).split("/")[0]
    if kit not in enabled(workspace):
        return f"The {kit} MetaHarness isn't enabled in this workspace"
    return ""


def hand_runs(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kit runs in the sessions' folders that one of them started, newest
    first, each with its agent's name and workspace."""
    by_key = {str(r["session_key"]): r for r in sessions}
    out = []
    for folder in sorted({_root(r) for r in sessions if _root(r)}):
        if not Path(folder).is_dir():
            continue
        for run in runner.list_runs(Path(folder)):
            # the session named in a run file counts only when DuckTerm wrote that
            # file (its ledger matches); an agent can write any run.json
            row = by_key.get(str(run.get("session"))) if run.get("recorded") else None
            if row is not None:
                agent = str(row.get("name") or row["session_key"])
                out.append({**run, "agent": agent, "workspace": str(row.get("grp") or "")})
    out.sort(key=lambda r: r.get("started_at") or 0, reverse=True)
    return out


def active_hand_runs(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For the Autopilot page: hand-started runs still going, in any workspace."""
    return [r for r in hand_runs(sessions) if r.get("state") in ("running", "waiting_gate")]


def flows(workspace: str, sessions: list[dict[str, Any]]) -> dict[str, Any]:
    kits = enabled(workspace)
    found, errors = catalog.load()
    return {
        "repos": repos(sessions),
        "automations": [f.public() for f in found if f.kit in kits],
        "kit_errors": {kit: why for kit, why in errors.items() if kit in kits},
        "commands": sorted(
            f"/{n}" for kit, ns in catalog.manual().items() if kit in kits for n in ns
        ),
        "hand_runs": hand_runs(sessions)[:HAND_RUNS],
    }
