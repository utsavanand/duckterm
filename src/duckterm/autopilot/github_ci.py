"""The failed CI trigger: whether CI failed on the newest commit of a branch,
so a run should fix it. Polled with the issues trigger (every 2 minutes).

A commit starts a run once. The first poll after a flow is put on autopilot
only records the branch's newest commit, so turning a flow on never starts a
run for a failure already there; Run once fixes that one. Only a push moves
the branch, and pushing needs write access, so unlike issues there is no check
on who started it.
"""

import json
import re
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from duckterm.autopilot.github_watch import Get

# CI on one commit: ("pass" | "fail" | "pending" | "none", log); github_push.checks.
Checks = Callable[[str], tuple[str, str]]
BRANCH = re.compile(r"(?!-)(?!.*\.\.)[A-Za-z0-9._/-]{1,100}")
SEEN_KEEP = 50


def poll(
    get: Get, checks: Checks, repo: str, branch: str, seen_path: Path
) -> dict[str, Any] | None:
    """The failure a run should fix now, recorded as started, or None."""
    sha, headline = _head(get, repo, branch)
    state = _read(seen_path)
    if state.get("branch") != branch:
        _write(seen_path, {"branch": branch, "seen": [sha]})
        return None
    seen = list(state.get("seen") or [])
    if sha in seen:
        return None
    result, log = checks(sha)
    if result in ("pending", "none"):  # look again next poll
        return None
    _write(seen_path, {"branch": branch, "seen": [*seen, sha][-SEEN_KEEP:]})
    return _failure(repo, branch, sha, headline, log) if result == "fail" else None


def current(get: Get, checks: Checks, repo: str, branch: str, seen_path: Path) -> dict[str, Any]:
    """The branch's newest commit's failure, for a run started by hand,
    recorded so the poll does not start a second run for it. Raises
    ValueError when there is nothing to fix."""
    sha, headline = _head(get, repo, branch)
    result, log = checks(sha)
    if result != "fail":
        said = {"pass": "passed", "pending": "is still running", "none": "has no checks"}
        raise ValueError(f"CI on {branch} {said.get(result, result)} at {sha[:7]}")
    state = _read(seen_path)
    seen = list(state.get("seen") or []) if state.get("branch") == branch else []
    _write(seen_path, {"branch": branch, "seen": [*seen, sha][-SEEN_KEEP:]})
    return _failure(repo, branch, sha, headline, log)


def _head(get: Get, repo: str, branch: str) -> tuple[str, str]:
    found = get(f"/repos/{repo}/branches/{urllib.parse.quote(branch, safe='')}")
    if not found:
        raise ValueError(f"{repo} has no branch {branch}")
    commit = found.get("commit") or {}
    message = str((commit.get("commit") or {}).get("message") or "")
    return str(commit["sha"]), message.split("\n", 1)[0][:100]


def _failure(repo: str, branch: str, sha: str, headline: str, log: str) -> dict[str, Any]:
    return {
        "number": None,
        "title": f"CI failed on {branch}: {headline}" if headline else f"CI failed on {branch}",
        "url": f"https://github.com/{repo}/commit/{sha}",
        "started_by": None,
        "branch": branch,
        "sha": sha,
        "log": log,
    }


def _read(path: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(path.read_text()))
    except FileNotFoundError:
        return {}


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data) + "\n")
    tmp.replace(path)
