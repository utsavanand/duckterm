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


# A workflow counts unless its whole `on:` is one line of events a push or a
# pull request can't start. Branch filters aren't read: telling a filter
# from text that looks like one needs a YAML parser (the server is stdlib only).
_SAFE = r"(?:schedule|workflow_dispatch|workflow_call)"
_SAFE_ON = re.compile(
    rf"on:[ ]+(?:{_SAFE}|\[[ ]*{_SAFE}(?:[ ]*,[ ]*{_SAFE})*[ ]*\])[ ]*(?:[ ]#.*)?"
)
# or a block of nothing but those events, quoted crons, blanks and comments
_ON_BLOCK = re.compile(r"on:[ ]*(?:[ ]#.*)?")
_SAFE_BLOCK_LINE = re.compile(
    rf"""[ ]+(?:{_SAFE}:|- cron:[ ]+(['"])[0-9A-Za-z*/,? -]+\1)[ ]*(?:[ ]#.*)?|[ ]*(?:#.*)?"""
)
_TOP_KEY = re.compile(r"(name|run-name|on|permissions|env|defaults|concurrency|jobs):(?:[ ].*)?")
# line breaks YAML may read that splitting on \n doesn't see
_ODD_BREAK = re.compile("\r(?!\n)|[\x85  ]")
_SECRETS = re.compile(r"secrets", re.I)
_GITHUB_TOKEN = re.compile(r"secrets\.GITHUB_TOKEN\b", re.I)
_WRITE = re.compile(r"write", re.I)
# !!x and !<...> name a standard tag, and a %TAG directive can make any
# other handle (!e!binary, or !binary after `%TAG ! tag:yaml.org,2002:`) one.
# A byte order mark (U+FEFF) before the directive hides it from ^%, so any
# BOM counts as well.
_TAG = re.compile(r"!!|!<|^%|\ufeff", re.M)
# A runs-on that isn't plainly a GitHub-hosted image may pick a self-hosted
# runner, which runs a pushed branch's code with that machine's access;
# so may a reusable workflow, whose own runs-on this file doesn't show.
_RUNS_ON = re.compile(r"runs-on", re.I)
_HOSTED = re.compile(
    r"""['"]?[ \t]*:[ \t]+['"]?(?:ubuntu|windows|macos)-[\w.-]+['"]?[ \t]*(?:#.*)?(?:[,}]|\r?$)""",
    re.M,
)
# a call is ./.github/workflows/x.yml or owner/repo/.github/workflows/x.yml@ref;
# a paths filter naming a workflow file is neither
_REUSABLE = re.compile(r"\./\.github/workflows/|\.github/workflows/[^\s'\",\]}]*@", re.I)
UNREADABLE = "(the workflows folder, unreadable)"


def secret_workflows(get: Get, repo: str, ref: str) -> list[str]:
    """Workflows at `ref` (the default branch when empty) that could be made
    to leak a secret by a run: see privileged_workflows. Read through the
    GitHub API, for setup and the triggers; at push time the run reads its
    clone."""
    quoted = urllib.parse.quote(ref, safe="")
    query = f"?ref={quoted}" if ref else ""
    listing = get(f"/repos/{repo}/contents/.github/workflows{query}")
    if listing is None:  # no such folder
        return []
    if not isinstance(listing, list):  # a symlink or a file in its place
        return [UNREADABLE]
    files: dict[str, str | None] = {}
    for f in listing:
        name = str(f.get("name") or "")
        if not name.lower().endswith((".yml", ".yaml")):
            continue
        file = get(f"/repos/{repo}/contents/.github/workflows/{urllib.parse.quote(name)}{query}")
        try:
            files[name] = base64.b64decode(str((file or {})["content"])).decode()
        except (KeyError, ValueError):
            files[name] = None
    if not files:
        return []
    return privileged_workflows(files, default_write(get, repo))


def default_write(get: Get, repo: str) -> bool:
    """Whether the repository's workflow token can write unless a workflow
    says otherwise. Unreadable counts as yes."""
    found = get(f"/repos/{repo}/actions/permissions/workflow")
    return not isinstance(found, dict) or found.get("default_workflow_permissions") != "read"


def privileged_workflows(files: dict[str, str | None], write: bool) -> list[str]:
    """The workflows (name: text, None when unreadable) that could hold a
    secret or a token that can write and could run for a run's pushed
    autopilot/** branch or its pull request. A CI log, or an issue, can steer
    what a run pushes, so such a workflow could be made to leak. A false
    alarm only stops a push, with the workflow named."""
    # A file saved as UTF-16/32 without a BOM decodes as UTF-8 with a NUL
    # between letters, which no pattern here matches; YAML forbids NUL, so it counts.
    return [
        name
        for name, text in files.items()
        if text is None
        or _ODD_BREAK.search(text)
        or "\x00" in text
        or ((write or _privileged(text)) and runs_for_a_run(text))
    ]


def _privileged(text: str) -> bool:
    """Whether a workflow mentions a secret (but the workflow token) or
    `write` anywhere, comments included, double-quoted escapes decoded too,
    or could run on a self-hosted runner. A tag (!!binary) or a directive
    that defines one can hide any of these, so either counts."""
    if _TAG.search(text):
        return True
    return any(
        _SECRETS.search(_GITHUB_TOKEN.sub("", version))
        or _WRITE.search(version)
        or _REUSABLE.search(version)
        or any(not _HOSTED.match(version, m.end()) for m in _RUNS_ON.finditer(version))
        for version in (text, _unescaped(text))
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


def runs_for_a_run(text: str) -> bool:
    """Whether a workflow could run when a run pushes its branch or opens its
    pull request: yes unless its one `on:` is a single line of schedule,
    workflow_dispatch or workflow_call, followed by another top-level key,
    or a block of only those, and every top-level line is a plain key GitHub
    knows (so no second document, quoted, tagged or explicit key hides
    another `on`)."""
    lines = text.replace("\r\n", "\n").split("\n")
    top = [(i, ln) for i, ln in enumerate(lines) if ln and not ln[0].isspace() and ln[0] != "#"]
    if any(not _TOP_KEY.fullmatch(ln) for _, ln in top):
        return True
    on = [i for i, ln in top if ln.startswith("on:")]
    if len(on) != 1:
        return True
    if _ON_BLOCK.fullmatch(lines[on[0]]):
        block = []
        for ln in lines[on[0] + 1 :]:
            if ln and not ln[0].isspace() and ln[0] != "#":
                break
            block.append(ln)
        events = [ln for ln in block if ln.strip().endswith(":")]
        return not events or not all(_SAFE_BLOCK_LINE.fullmatch(ln) for ln in block)
    if not _SAFE_ON.fullmatch(lines[on[0]]):
        return True
    # a plain value can go on over indented lines: `on: workflow_dispatch\n  push`
    after = next((ln for ln in lines[on[0] + 1 :] if ln.strip()), "")
    return after[:1].isspace()


def forget(seen_path: Path, sha: str) -> None:
    """Un-record a commit, so the next poll looks at its CI again."""
    state = _read(seen_path)
    if sha in (state.get("seen") or []):
        _write(seen_path, {**state, "seen": [s for s in state["seen"] if s != sha]})
