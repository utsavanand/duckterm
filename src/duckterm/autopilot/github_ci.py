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
_PERMISSIONS = re.compile(r"""^([ \t]*)(?:-[ \t]+)?['"]?permissions['"]?[ \t]*:(.*)$""", re.M)
_ALIAS = re.compile(r"(?:^|[\s:,\[{])[*&]|<<")
_QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
# events a push or a pull request can't start; every other event counts,
# `create` (a new branch) and merge_group among them
_SAFE = ("schedule", "workflow_dispatch", "workflow_call")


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
    """Read without dropping comments, and with double-quoted escapes decoded
    as well: a comment that mentions a secret counts, a hidden one does too."""
    if "!!binary" in text:
        return True
    for version in (text, _unescaped(text)):
        if _SECRETS.search(_GITHUB_TOKEN.sub("", version)):  # any secret but the workflow token
            return True
        for block in _permission_blocks(version):
            # a token that can write (an OIDC id-token among them), or a value
            # from an anchor, which this doesn't follow
            if re.search(r"\bwrite", block) or _ALIAS.search(_QUOTED.sub("''", block)):
                return True
    # without a top-level permissions block every job gets the repository's default
    return default_write and not any(
        m[1] == "" for m in _PERMISSIONS.finditer(text.replace("\r", ""))
    )


def _unescaped(text: str) -> str:
    """text with YAML's double-quoted escapes decoded wherever they appear:
    \\x73, \\u0073, \\U00000073, and a line break escaped away."""
    text = re.sub(r"\\\r?\n[ \t]*", "", text)
    return re.sub(
        r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|(.))",
        lambda m: chr(int(m[1] or m[2] or m[3], 16)) if not m[4] else m[4],
        text,
    )


def _permission_blocks(text: str) -> list[str]:
    """What each `permissions:` key holds: the rest of its line and the lines
    indented under it."""
    lines = text.replace("\r", "").split("\n")
    blocks = []
    for i, line in enumerate(lines):
        found = _PERMISSIONS.match(line)
        if not found:
            continue
        block = [found[2]]
        for below in lines[i + 1 :]:
            if below.strip() and len(below) - len(below.lstrip()) <= len(found[1]):
                break
            block.append(below)
        blocks.append("\n".join(block))
    return blocks


def runs_for_a_run(text: str, base: str) -> bool:
    """Whether a workflow runs when a run pushes its autopilot/** branch or
    opens its pull request into `base`, or on any other event but a schedule
    or a manual or reusable call. Unreadable `on:` reads as yes."""
    triggers = _triggers(text)
    if triggers is None:
        return True
    for event, filters in triggers.items():
        if event in _SAFE:
            continue
        if event == "push":
            if _branch_runs(filters, RUN_BRANCH, tags_only_skip=True):
                return True
        elif event == "pull_request":
            if _branch_runs(filters, base, tags_only_skip=False):
                return True
        else:
            return True
    return False


def _branch_runs(filters: dict[str, list[str]] | None, branch: str, tags_only_skip: bool) -> bool:
    if not filters:
        return True
    if "branches" in filters:
        return _filtered_in(filters["branches"], branch)
    if "branches-ignore" in filters:
        # a "!" pattern takes a branch back out of the ignored ones
        return not _filtered_in(filters["branches-ignore"], branch)
    # a push filtered by tags alone never runs for a branch
    return not (tags_only_skip and ("tags" in filters or "tags-ignore" in filters))


def _triggers(text: str) -> dict[str, dict[str, list[str]] | None] | None:
    """Each event under `on:` with its filters (None: none, or not a plain
    block), or None when the `on:` can't be read: a flow mapping, an anchor
    or alias, anything not a plain key or list item."""
    lines = [_uncommented(ln) for ln in text.replace("\r", "").split("\n")]
    lines = [ln for ln in lines if ln.strip()]
    on = next(
        (i for i, ln in enumerate(lines) if re.match(r"""['"]?(on|true)['"]?\s*:""", ln)), None
    )
    if on is None:
        return None
    inline = lines[on].split(":", 1)[1].strip()
    if inline:
        if inline[0] in "{&*!|>":
            return None
        events = [_unquote(e) for e in inline.strip("[]").split(",") if e.strip()]
        return {e: None for e in events}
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
        if _ALIAS.search(_QUOTED.sub("''", ln)):
            return None
        depth = len(ln) - len(ln.lstrip())
        if depth == indent:
            pair = re.match(r"""\s*['"]?([\w-]+)['"]?\s*:\s*(.*)""", ln)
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
        pair = re.match(r"""\s*['"]?([\w-]+)['"]?\s*:\s*(.*)""", ln)
        if not pair:
            return None
        key, value = pair[1], pair[2].strip()
        filters[key] = [_unquote(v) for v in value.strip("[]").split(",") if v.strip()]
    return triggers


def _uncommented(line: str) -> str:
    """line without its comment: a # at the start or after a space or tab,
    outside quotes."""
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "'\"" and (i == 0 or line[i - 1] in " \t[{,:-"):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
        i += 1
    return line.rstrip()


def _filtered_in(patterns: list[str], branch: str) -> bool:
    matched = False
    for p in patterns:  # later patterns win; "!" excludes (GitHub's filter rules)
        if p.startswith("!"):
            matched = matched and not _glob(p[1:]).fullmatch(branch)
        elif _glob(p).fullmatch(branch):
            matched = True
    return matched


def _glob(pattern: str) -> re.Pattern[str]:
    """GitHub's filter pattern: * within a path segment, ** across them, ?
    and + for zero-or-one and one-or-more of the character before, and
    [a-z0-9] for one of a set."""
    out = ""
    after_char = False  # whether ? or + has a character to apply to
    for part in re.split(r"(\*\*|\*|\?|\+|\[[A-Za-z0-9-]+\])", pattern):
        if part in ("?", "+"):
            out += part if after_char else re.escape(part)
            after_char = False
        elif part.startswith("[") and len(part) > 2:
            out += part
            after_char = True
        elif part in ("**", "*"):
            out += ".*" if part == "**" else "[^/]*"
            after_char = False
        elif part:
            out += re.escape(part)
            after_char = True
    return re.compile(out)


def _unquote(value: str) -> str:
    return value.strip().strip("'\"")


def forget(seen_path: Path, sha: str) -> None:
    """Un-record a commit, so the next poll looks at its CI again."""
    state = _read(seen_path)
    if sha in (state.get("seen") or []):
        _write(seen_path, {**state, "seen": [s for s in state["seen"] if s != sha]})
