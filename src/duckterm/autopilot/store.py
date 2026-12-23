"""Flows put on autopilot, saved in DuckTerm's home (not in the repository):
<home>/autopilot/autopilots.json. One file, rewritten whole; there are a
handful of entries, edited from one server."""

import json
import os
import shlex
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from duckterm.autopilot import catalog, github_ci
from duckterm.github_projects import repository_name
from duckterm.helpers import instance

_LOCK = threading.Lock()
MAX_LABELS = 20
# Auto-approve: "off" asks before every merge, "on" merges a low-risk change
# alone; turning it on takes Touch ID (owner, 2026-11-30).
AUTO_MERGE = ("off", "on")
# the three path-rule boxes autopilots saved before the one box (2026-11-30)
RULE_FIELDS = ("security", "data", "ai")
# Who merges a pull request once CI passes: the autopilot (with the owner's
# approval where the policy asks), the owner on GitHub, or an agent session
# the PR is handed to (owner, 2026-11-30).
MERGE_BY = ("autopilot", "owner", "agent")
# Paths a new autopilot asks the owner about before merging, filled into the
# one path-rules box; the owner edits them from there. Matched with fnmatch,
# where * also crosses folders.
DEFAULT_PATH_RULES = (
    "*auth*",
    "*secret*",
    "*credential*",
    "*migrations/*",
    "*.sql",
    ".github/*",
    "*Dockerfile*",
    "*.lock",
)


def root() -> Path:
    return instance.home() / "autopilot"


def _path() -> Path:
    return root() / "autopilots.json"


def load() -> list[dict[str, Any]]:
    try:
        data = json.loads(_path().read_text())
    except FileNotFoundError:
        return []
    return list(data.get("autopilots") or [])


def _save(entries: list[dict[str, Any]]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"autopilots": entries}, indent=2) + "\n")
    os.replace(tmp, path)


def get(autopilot_id: str) -> dict[str, Any]:
    for entry in load():
        if entry["id"] == autopilot_id:
            return entry
    raise KeyError(autopilot_id)


def create(body: dict[str, Any]) -> dict[str, Any]:
    base = {"id": "ap-" + uuid.uuid4().hex[:8], "on": True, "created_at": int(time.time() * 1000)}
    entry = validated(body, base)
    with _LOCK:
        entries = load()
        entries.append(entry)
        _save(entries)
    return entry


def update(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    with _LOCK:
        entries = load()
        for i, entry in enumerate(entries):
            if entry["id"] == autopilot_id:
                merged = {**entry, **body}
                updated = validated(merged, entry)
                if "on" in body:
                    updated["on"] = bool(body["on"])
                entries[i] = updated
                _save(entries)
                return updated
    raise KeyError(autopilot_id)


def delete(autopilot_id: str) -> None:
    with _LOCK:
        entries = load()
        kept = [e for e in entries if e["id"] != autopilot_id]
        if len(kept) == len(entries):
            raise KeyError(autopilot_id)
        _save(kept)


def turn_off_auto_merge(autopilot_id: str) -> None:
    """Back to asking before every merge: after a merge the owner rejected
    or one that failed (owner, 2026-11-28). Turning it on again takes Touch ID."""
    with _LOCK:
        entries = load()
        for entry in entries:
            if entry["id"] == autopilot_id and entry.get("auto_merge") == "on":
                entry["auto_merge"] = "off"
                _save(entries)
                return


def turn_on_auto_merge(
    autopilot_id: str, refuse: Callable[[dict[str, Any]], str | None]
) -> dict[str, Any]:
    """Set auto-merge "on" if `refuse` finds nothing wrong with the entry as
    stored, checked under the same lock as the write, so an edit saved
    between an approval's check and this write cannot be turned on unseen."""
    with _LOCK:
        entries = load()
        entry = next((e for e in entries if e["id"] == autopilot_id), None)
        if entry is None:
            raise KeyError(autopilot_id)
        problem = refuse(entry)
        if problem:
            raise ValueError(problem)
        entry["auto_merge"] = "on"
        _save(entries)
        return entry


def paths(entry: dict[str, Any]) -> list[str]:
    """The autopilot's path rules: its one box, or for one saved before
    that, its three boxes together."""
    if "paths" in entry:
        return list(entry["paths"])
    old = entry.get("rules") or {}
    return list(dict.fromkeys(p for field in RULE_FIELDS for p in old.get(field) or []))


def issue_repo(entry: dict[str, Any]) -> str:
    """Where the autopilot watches issues; records saved before issue_repo
    existed watch their code repository."""
    return str(entry.get("issue_repo") or entry["repo"])


def validated(body: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """The saved shape, from an untrusted request body. Raises ValueError with
    a message the app can show."""
    try:
        flow = catalog.find(str(body.get("flow") or ""))
    except KeyError:
        raise ValueError("Choose an automation") from None
    if not flow.reviewed:
        raise ValueError(catalog.changed(flow))
    repo = repository_name(str(body.get("repo") or ""))
    # Issues may live apart from the code, as Kaho's reports do in their own
    # repository; the run still clones, pushes and opens its PR on `repo`.
    issue_repo = repository_name(str(body.get("issue_repo") or repo))
    raw = body.get("triggers")
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Turn on at least one trigger")
    triggers: dict[str, dict[str, Any]] = {}
    for kind, settings in raw.items():
        if kind not in flow.triggers:
            raise ValueError(f"{flow.name} cannot be started by {kind}")
        if kind not in catalog.BUILT:
            raise ValueError(f"The {kind} trigger is not available yet")
        settings = settings if isinstance(settings, dict) else {}
        if kind == "github-ci":
            branch = str(settings.get("branch") or "").strip()
            if not github_ci.BRANCH.fullmatch(branch):
                raise ValueError("Name the branch whose CI failures to fix")
            triggers[kind] = {"branch": branch}
            continue
        labels = settings.get("labels") or []
        if not isinstance(labels, list) or len(labels) > MAX_LABELS:
            raise ValueError(f"Use at most {MAX_LABELS} labels")
        triggers[kind] = {"labels": sorted({str(x).strip() for x in labels if str(x).strip()})}
    name = str(body.get("name") or "").strip()[:80] or f"{repo.split('/')[1]} {flow.name}"
    workspace = str(body.get("workspace") or "").strip().strip("/")
    if len(workspace) > 200:
        raise ValueError("Workspace name is too long")
    # run by the flow's tests step, split like a shell would but never through
    # one; empty leaves testing to QA
    test_command = str(body.get("test_command") or "").strip()
    try:
        shlex.split(test_command)
    except ValueError:
        raise ValueError("The test command has an unclosed quote") from None
    if len(test_command) > 300:
        raise ValueError("The test command is too long")
    # "shadow" was asking every time while merges were counted (until 2026-11-30)
    was = "on" if base.get("auto_merge") == "on" else "off"
    mode = str(body.get("auto_merge") or was).replace("shadow", "off")
    if mode not in AUTO_MERGE:
        raise ValueError("Choose whether merges are approved automatically")
    if mode == "on" and was != "on":
        raise ValueError("Turning on auto-approve needs Touch ID in the DuckTerm app")
    raw_paths = body.get("paths")
    if isinstance(raw_paths, list):
        rules = list(dict.fromkeys(str(p).strip() for p in raw_paths if str(p).strip()))[:50]
    else:
        rules = paths(base) if "repo" in base else list(DEFAULT_PATH_RULES)
    # What auto-approve was turned on for was this repository under these
    # rules: another one, or other rules, turn it off (owner, 2026-11-28).
    if "repo" in base and (repo, issue_repo, rules) != (
        base["repo"],
        str(base.get("issue_repo") or base["repo"]),
        paths(base),
    ):
        mode = "off"
    raw_approvals = body.get("approvals")
    approvals = raw_approvals if isinstance(raw_approvals, dict) else {}
    merge_by = str(body.get("merge_by") or base.get("merge_by") or "autopilot")
    if merge_by not in MERGE_BY:
        raise ValueError("Choose who merges the pull requests")
    agent = body.get("merge_agent") if merge_by == "agent" else None
    agent = agent if isinstance(agent, dict) else {}
    merge_agent = {
        "key": str(agent.get("key") or "").strip()[:128],
        "name": str(agent.get("name") or "").strip()[:80],
    }
    if merge_by == "agent" and not merge_agent["key"]:
        raise ValueError("Choose the agent that merges the pull requests")
    return {
        "id": base["id"],
        "on": bool(base.get("on", True)),
        "created_at": base["created_at"],
        "flow": flow.id,
        "name": name,
        "workspace": workspace,
        "repo": repo,
        "issue_repo": issue_repo,
        "triggers": triggers,
        "approvals": {
            # on unless the owner turns it off (owner, 2026-11-30)
            "spec_on_visible": bool(approvals.get("spec_on_visible", True)),
        },
        "test_command": test_command,
        "merge_by": merge_by,
        **({"merge_agent": merge_agent} if merge_by == "agent" else {}),
        "auto_merge": mode,
        "paths": rules,
        "budget_m": max(1, min(50, int(body.get("budget_m") or 5))),
        "max_runs": max(1, min(4, int(body.get("max_runs") or 2))),
    }
