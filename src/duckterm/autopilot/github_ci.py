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


def secret_workflows(get: Get, repo: str, branch: str) -> list[str]:
    """Workflows on `branch` that use secrets and would run when a fix pushes
    its autopilot/** branch, which is cut from `branch`. A CI log can steer
    what a run pushes, so such a workflow could be made to leak its secrets.
    A file that can't be read counts as one."""
    ref = urllib.parse.quote(branch, safe="")
    listing = get(f"/repos/{repo}/contents/.github/workflows?ref={ref}")
    found = []
    for f in listing if isinstance(listing, list) else []:
        name = str(f.get("name") or "")
        if not name.endswith((".yml", ".yaml")):
            continue
        file = get(f"/repos/{repo}/contents/.github/workflows/{urllib.parse.quote(name)}?ref={ref}")
        try:
            text = base64.b64decode(str((file or {})["content"])).decode()
        except (KeyError, ValueError):
            found.append(name)
            continue
        if _SECRETS.search(_GITHUB_TOKEN.sub("", text)) and runs_on_run_push(text):
            found.append(name)
    return found


def runs_on_run_push(text: str) -> bool:
    """Whether a workflow's `on:` runs it for a push to a run's branch. Read
    without a YAML parser (the server is stdlib only), so anything it can't
    place reads as yes."""
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    on = next(
        (i for i, ln in enumerate(lines) if re.match(r"""['"]?(on|true)['"]?\s*:""", ln)), None
    )
    if on is None:
        return True
    inline = lines[on].split(":", 1)[1].strip()
    if inline:
        return bool(re.search(r"\bpush\b", inline))
    block = []
    for ln in lines[on + 1 :]:
        if not ln[0].isspace():
            break
        block.append(ln)
    if not block:
        return True
    indent = len(block[0]) - len(block[0].lstrip())
    push = next((i for i, ln in enumerate(block) if re.match(rf"\s{{{indent}}}push\s*:", ln)), None)
    if push is None:
        return False
    if block[push].split(":", 1)[1].strip() not in ("", "{}", "null", "~"):
        return True
    filters: dict[str, list[str]] = {}
    key = ""
    for ln in block[push + 1 :]:
        if len(ln) - len(ln.lstrip()) <= indent:
            break
        item = re.match(r"\s*-\s*(.+)", ln)
        if item and key:
            filters[key].append(_unquote(item[1]))
            continue
        pair = re.match(r"\s*([\w-]+)\s*:\s*(.*)", ln)
        if not pair:
            return True
        key, value = pair[1], pair[2].strip()
        filters[key] = [_unquote(v) for v in value.strip("[]").split(",") if v.strip()]
    if "branches" in filters:
        return _filtered_in(filters["branches"])
    if "branches-ignore" in filters:
        return not any(_glob(p).fullmatch(RUN_BRANCH) for p in filters["branches-ignore"])
    # a push filtered by tags alone never runs for a branch
    return not ("tags" in filters or "tags-ignore" in filters)


def _filtered_in(patterns: list[str]) -> bool:
    matched = False
    for p in patterns:  # later patterns win; "!" excludes (GitHub's filter rules)
        if p.startswith("!"):
            matched = matched and not _glob(p[1:]).fullmatch(RUN_BRANCH)
        elif _glob(p).fullmatch(RUN_BRANCH):
            matched = True
    return matched


def _glob(pattern: str) -> re.Pattern[str]:
    out = ""
    for part in re.split(r"(\*\*|\*|\?)", pattern):
        out += {"**": ".*", "*": "[^/]*", "?": "."}.get(part, re.escape(part))
    return re.compile(out)


def _unquote(value: str) -> str:
    return value.strip().split(" #", 1)[0].strip().strip("'\"")
