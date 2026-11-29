"""The failed CI trigger: whether CI failed on the newest commit of a branch,
so a run should fix it. Polled with the issues trigger (every 2 minutes).

A commit starts a run once. The first poll after a flow is put on autopilot
only records the branch's newest commit, so turning a flow on never starts a
run for a failure already there; Run once fixes that one. Only a push moves
the branch, and pushing needs write access, so unlike issues there is no check
on who started it.
"""

import base64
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


# What a run's branch looks like to a workflow's branch filters.
RUN_BRANCH = "autopilot/20260101-000000-abcd"
_SECRETS = re.compile(r"\bsecrets\b")
_GITHUB_TOKEN = re.compile(r"\bsecrets\.GITHUB_TOKEN\b")
_WRITE = re.compile(r"\bwrite-all\b|^\s*[\w-]+\s*:\s*write\b", re.M)
# runs with the base repository's secrets whatever the branch or pull request
_ALWAYS = ("pull_request_target", "workflow_run")


def secret_workflows(get: Get, repo: str, ref: str, base: str) -> list[str]:
    """Workflows at `ref` (the default branch when empty) that could be made
    to leak a secret by a run: see privileged_workflows. `base` is where its
    pull requests go, the default branch when empty. Read through the GitHub
    API, for setup and the triggers; at push time the run reads its clone."""
    quoted = urllib.parse.quote(ref, safe="")
    query = f"?ref={quoted}" if ref else ""
    listing = get(f"/repos/{repo}/contents/.github/workflows{query}")
    files: dict[str, str | None] = {}
    for f in listing if isinstance(listing, list) else []:
        name = str(f.get("name") or "")
        if not name.endswith((".yml", ".yaml")):
            continue
        file = get(f"/repos/{repo}/contents/.github/workflows/{urllib.parse.quote(name)}{query}")
        try:
            files[name] = base64.b64decode(str((file or {})["content"])).decode()
        except (KeyError, ValueError):
            files[name] = None
    if not files:
        return []
    if not base:
        base = str((get(f"/repos/{repo}") or {}).get("default_branch") or "")
        if not base:
            raise ValueError(f"Could not read the default branch of {repo}")
    return privileged_workflows(files, base, default_write(get, repo))


def default_write(get: Get, repo: str) -> bool:
    """Whether the repository's workflow token can write unless a workflow
    says otherwise. Unreadable counts as yes."""
    found = get(f"/repos/{repo}/actions/permissions/workflow")
    return not isinstance(found, dict) or found.get("default_workflow_permissions") != "read"


def privileged_workflows(files: dict[str, str | None], base: str, write: bool) -> list[str]:
    """The workflows (name: text, None when unreadable) that hold a secret or
    a token that can write and would run for a run's pushed autopilot/**
    branch or its pull request into `base`. A CI log, or an issue, can steer
    what a run pushes, so such a workflow could be made to leak. Read without
    a YAML parser (the server is stdlib only): anything it can't place, and
    any file it can't read, counts."""
    return [
        name
        for name, text in files.items()
        if text is None or (_privileged(text, write) and runs_for_a_run(text, base))
    ]


def _privileged(text: str, default_write: bool) -> bool:
    text = "\n".join(
        ln.split(" #", 1)[0] for ln in text.splitlines() if not ln.lstrip().startswith("#")
    )
    if _SECRETS.search(_GITHUB_TOKEN.sub("", text)):  # any secret but the workflow token
        return True
    if _WRITE.search(text):  # a token that can write, an OIDC id-token among them
        return True
    # without a top-level permissions block every job gets the repository's default
    return default_write and not re.search(r"^permissions\s*:", text, re.M)


def runs_for_a_run(text: str, base: str) -> bool:
    """Whether a workflow runs when a run pushes its autopilot/** branch or
    opens its pull request into `base`. Unreadable `on:` reads as yes."""
    triggers = _triggers(text)
    if triggers is None:
        return True
    for event, filters in triggers.items():
        if event in _ALWAYS:
            return True
        if event == "push" and _branch_runs(filters, RUN_BRANCH, tags_only_skip=True):
            return True
        if event == "pull_request" and _branch_runs(filters, base, tags_only_skip=False):
            return True
    return False


def _branch_runs(filters: dict[str, list[str]] | None, branch: str, tags_only_skip: bool) -> bool:
    if not filters:
        return True
    if "branches" in filters:
        return _filtered_in(filters["branches"], branch)
    if "branches-ignore" in filters:
        return not any(_glob(p).fullmatch(branch) for p in filters["branches-ignore"])
    # a push filtered by tags alone never runs for a branch
    return not (tags_only_skip and ("tags" in filters or "tags-ignore" in filters))


def _triggers(text: str) -> dict[str, dict[str, list[str]] | None] | None:
    """Each event under `on:` with its filters (None: none, or not a plain
    block), or None when the `on:` can't be read."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    on = next(
        (i for i, ln in enumerate(lines) if re.match(r"""['"]?(on|true)['"]?\s*:""", ln)), None
    )
    if on is None:
        return None
    inline = lines[on].split(":", 1)[1].strip()
    if inline:
        if inline.startswith("{"):
            return None
        return {e.strip().strip("'\""): None for e in inline.strip("[]").split(",") if e.strip()}
    block = []
    for ln in lines[on + 1 :]:
        if not ln[0].isspace():
            break
        block.append(ln)
    if not block:
        return None
    indent = len(block[0]) - len(block[0].lstrip())
    triggers: dict[str, dict[str, list[str]] | None] = {}
    event = ""
    key = ""
    for ln in block:
        depth = len(ln) - len(ln.lstrip())
        if depth == indent:
            pair = re.match(r"\s*([\w-]+)\s*:\s*(.*)", ln)
            if not pair:
                return None
            event, value = pair[1], pair[2].strip()
            # a flow mapping on the event's own line is not read: no filters
            triggers[event] = None if value not in ("", "null", "~") else {}
            key = ""
            continue
        filters = triggers.get(event)
        if filters is None or depth < indent:
            continue
        item = re.match(r"\s*-\s*(.+)", ln)
        if item:
            if key:
                filters[key].append(_unquote(item[1]))
            # else an event that takes a list (schedule's crons): nothing to filter
            continue
        pair = re.match(r"\s*([\w-]+)\s*:\s*(.*)", ln)
        if not pair:
            return None
        key, value = pair[1], pair[2].strip()
        filters[key] = [_unquote(v) for v in value.strip("[]").split(",") if v.strip()]
    return triggers


def _filtered_in(patterns: list[str], branch: str) -> bool:
    matched = False
    for p in patterns:  # later patterns win; "!" excludes (GitHub's filter rules)
        if p.startswith("!"):
            matched = matched and not _glob(p[1:]).fullmatch(branch)
        elif _glob(p).fullmatch(branch):
            matched = True
    return matched


def _glob(pattern: str) -> re.Pattern[str]:
    out = ""
    for part in re.split(r"(\*\*|\*|\?)", pattern):
        out += {"**": ".*", "*": "[^/]*", "?": "."}.get(part, re.escape(part))
    return re.compile(out)


def _unquote(value: str) -> str:
    return value.strip().split(" #", 1)[0].strip().strip("'\"")


def forget(seen_path: Path, sha: str) -> None:
    """Un-record a commit, so the next poll looks at its CI again."""
    state = _read(seen_path)
    if sha in (state.get("seen") or []):
        _write(seen_path, {**state, "seen": [s for s in state["seen"] if s != sha]})
