"""What the server's /api/autopilot routes do, kept out of server.py. Each
function is blocking (files, docker, GitHub) and runs on a worker thread.
ValueError means a bad request, KeyError an unknown id."""

import threading
import time
import urllib.error
from pathlib import Path
from typing import Any

from duckterm import github_projects
from duckterm.autopilot import (
    catalog,
    github_ci,
    github_push,
    github_watch,
    repo_check,
    runs,
    store,
)

POLL_SECONDS = 120
# Per autopilot: when the GitHub watcher last looked, and what went wrong.
_watch: dict[str, dict[str, Any]] = {}


def in_workspace(item: dict[str, Any], workspace: str | None) -> bool:
    """A workspace includes its subfolders, as the workspace view does."""
    if workspace is None:
        return True
    own = str(item.get("workspace") or "")
    return own == workspace or own.startswith(workspace + "/")


def overview(workspace: str | None = None) -> dict[str, Any]:
    entries = [e for e in store.load() if in_workspace(e, workspace)]
    for entry in entries:
        entry["active"] = runs.active(entry["id"])
        entry["watch"] = _watch.get(entry["id"], {})
    flows, kit_errors = catalog.load()
    return {
        "flows": [f.public() for f in flows],
        "kit_errors": kit_errors,
        "triggers": {
            kind: {"needs": needs, "available": kind in catalog.BUILT}
            for kind, needs in catalog.TRIGGERS.items()
        },
        "autopilots": entries,
        "runs": [r for r in runs.list_runs() if in_workspace(r, workspace)][:200],
        "summary": runs.summary(),
        "problems": runs.readiness(),
        "defaults": {"path_rules": list(store.DEFAULT_PATH_RULES)},
    }


BACKLOG_ANSWERS = ("run", "new")


def create(body: dict[str, Any]) -> dict[str, Any]:
    proposed = store.validated(body, {"id": "", "created_at": 0})
    github_watch.check_access(_github(), proposed["repo"], store.issue_repo(proposed))
    _check_workflows(_github(), proposed)
    return store.create(body)


def update(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Save an edit. When it changes which issues are watched, body's
    `backlog` says what happens to open issues that now match: "run" starts
    them, "new" (the default) runs only issues labelled from now on."""
    entry = store.get(autopilot_id)
    proposed = store.validated({**entry, **body}, entry)
    if "repo" in body or "issue_repo" in body:
        github_watch.check_access(_github(), proposed["repo"], store.issue_repo(proposed))
    elif body.get("on") and not entry.get("on"):
        # saved before the check existed, an empty repository failed at clone
        github_watch.check_cloneable(_github(), proposed["repo"], store.issue_repo(proposed))
    if "repo" in body or "triggers" in body:
        _check_workflows(_github(), proposed)
    answer = str(body.get("backlog")) if body.get("backlog") in BACKLOG_ANSWERS else "new"
    watch = _watched(proposed)
    skip: list[int] | None = None
    # Asked before saving, so a GitHub failure leaves the old settings in place.
    if watch is not None and watch != _watched(entry):
        skip = (
            [] if answer == "run" else github_watch.waiting(_github(), *watch, _seen(autopilot_id))
        )
    updated = store.update(autopilot_id, {k: v for k, v in body.items() if k != "backlog"})
    if watch is not None and skip is not None:
        github_watch.relabel(_seen(autopilot_id), *watch, skip, answer)
    return updated


def backlog(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Open issues that an edit's labels and issue repository would match and
    that have not started a run, for the edit dialog to ask about."""
    entry = store.get(autopilot_id)
    watch = _watched(store.validated({**entry, **body}, entry))
    if watch is None:
        return {"issues": []}
    return {"issues": github_watch.waiting(_github(), *watch, _seen(autopilot_id))}


def _watched(entry: dict[str, Any]) -> tuple[str, list[str]] | None:
    trigger = entry["triggers"].get("github-issue")
    return None if trigger is None else (store.issue_repo(entry), trigger["labels"])


def _seen(autopilot_id: str, trigger: str = "github-issue") -> Path:
    name = autopilot_id if trigger == "github-issue" else f"{autopilot_id}-{trigger}"
    return store.root() / "seen" / f"{name}.json"


def _github() -> github_watch.Get:
    """GitHub for a request from the app: a failure is a message to show."""
    token, _ = github_projects.local_token()
    get = github_watch.api(token)

    def shown(path: str) -> Any:
        try:
            return get(path)
        # a read that times out raises TimeoutError, not URLError
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ValueError(f"Couldn't reach GitHub: {exc}") from None

    return shown


def delete(autopilot_id: str) -> None:
    store.delete(autopilot_id)
    _watch.pop(autopilot_id, None)


def run_once(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Start a run for one issue now, whatever its labels; or, for a CI
    autopilot, for the failure on its branch's newest commit."""
    entry = store.get(autopilot_id)
    github_watch.check_cloneable(_github(), entry["repo"], store.issue_repo(entry))
    if "github-ci" in entry["triggers"]:
        with _CI_START:
            if _fixing(entry["id"]):
                raise ValueError("A run is already fixing CI for this autopilot")
            token, _ = github_projects.local_token()
            failure = github_ci.current(
                _github(),
                _checks(entry["repo"], token),
                entry["repo"],
                entry["triggers"]["github-ci"]["branch"],
                _seen(entry["id"], "github-ci"),
            )
            _check_failed_commit(_github(), entry, failure)
            return {"run_id": runs.start(entry, "github-ci", failure)}
    try:
        number = int(body.get("issue") or 0)
    except (TypeError, ValueError):
        number = 0
    if number <= 0:
        raise ValueError("Give an issue number")
    token, _ = github_projects.local_token()
    item = github_watch.issue(github_watch.api(token), store.issue_repo(entry), number)
    return {"run_id": runs.start(entry, "github-issue", item)}


def recover() -> None:
    runs.recover()


def run(run_id: str) -> dict[str, Any]:
    return runs.detail(run_id)


def answer(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.answer(run_id, body)


def cancel(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.cancel(run_id, "cancelled by the owner")


def rerun(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.rerun(run_id, body)


def transcript(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.transcript(run_id, body)


def merge_challenge(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.merge_challenge(run_id)


def merge_approve(run_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.merge_approve(run_id, body)


def auto_merge_challenge(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.auto_merge_challenge(autopilot_id)


def auto_merge_approve(autopilot_id: str, body: dict[str, Any]) -> dict[str, Any]:
    return runs.auto_merge_approve(autopilot_id, body)


def summary() -> dict[str, Any]:
    return runs.summary()


def tick() -> None:
    """One pass of the GitHub triggers over every autopilot that is on."""
    entries = [e for e in store.load() if e["on"] and catalog.BUILT & set(e["triggers"])]
    waiting = runs.waiting_merges()
    if not entries and not waiting:
        return
    try:
        token, _ = github_projects.local_token()
    except ValueError as exc:
        for entry in entries:
            _watch[entry["id"]] = {"checked_at": _now(), "error": str(exc)}
        return
    runs.close_merged_elsewhere(waiting, token)
    get = github_watch.api(token)
    for entry in entries:
        try:
            if "github-issue" in entry["triggers"]:
                _tick_issues(get, entry)
            if "github-ci" in entry["triggers"]:
                _tick_ci(get, token, entry)
            _watch[entry["id"]] = {"checked_at": _now()}
        except Exception as exc:  # noqa: BLE001 — one repository's failure must not stop the rest
            _watch[entry["id"]] = {"checked_at": _now(), "error": str(exc)[:300]}


def _tick_issues(get: github_watch.Get, entry: dict[str, Any]) -> None:
    room = entry["max_runs"] - runs.active(entry["id"])
    if room > 0:
        # before poll marks issues started: an autopilot turned on before the
        # check existed would otherwise use them up failing at clone
        github_watch.check_cloneable(get, entry["repo"], store.issue_repo(entry))
    labels = entry["triggers"]["github-issue"]["labels"]
    ready = github_watch.poll(
        get, store.issue_repo(entry), labels, _seen(entry["id"]), max(0, room), entry["repo"]
    )
    for item in ready:
        runs.start(entry, "github-issue", item)
    if labels:
        still = github_watch.labelled(get, store.issue_repo(entry), labels)
        if still is not None:
            runs.cancel_unlabelled(entry["id"], still)


def _tick_ci(get: github_watch.Get, token: str, entry: dict[str, Any]) -> None:
    # One fix at a time: a new commit that still fails while a fix is open
    # would start a second fix for the same cause. The lock keeps Run once
    # from starting one between the check and the start.
    with _CI_START:
        if _fixing(entry["id"]):
            return
        failure = github_ci.poll(
            get,
            _checks(entry["repo"], token),
            entry["repo"],
            entry["triggers"]["github-ci"]["branch"],
            _seen(entry["id"], "github-ci"),
        )
        if failure:
            _check_failed_commit(get, entry, failure)
            runs.start(entry, "github-ci", failure)


_CI_START = threading.Lock()


def _check_failed_commit(
    get: github_watch.Get, entry: dict[str, Any], failure: dict[str, Any]
) -> None:
    """Workflows can change after setup, and a fix starts from the failed
    commit, so its workflows are read there. A refused failure is forgotten,
    so the trigger tries it again once the workflow is fixed."""
    try:
        _check_workflows(get, entry, failure["sha"])
    except ValueError:
        github_ci.forget(_seen(entry["id"], "github-ci"), failure["sha"])
        raise


def _check_workflows(get: github_watch.Get, entry: dict[str, Any], ref: str = "") -> None:
    """Refuse an autopilot whose repository has a workflow that holds a
    secret or a writing token and would run for a run's autopilot/** branch
    or its pull request. The run checks its own clone again before pushing."""
    ci = entry["triggers"].get("github-ci")
    base = ci["branch"] if ci else ""  # an issue run's pull request goes to the default branch
    found = github_ci.secret_workflows(get, entry["repo"], ref or base)
    if found:
        raise ValueError(
            f"{', '.join(found)} in {entry['repo']} would run with secrets or a token that can "
            f"write when an autopilot pushes its branch or opens a pull request into "
            f"{base or 'the default branch'}. "
            "Give them no secrets and read-only permissions (and set the repository's default "
            "workflow permissions to read), or start them only with a one-line "
            "`on: workflow_dispatch`, `schedule` or `workflow_call`."
        )


def _fixing(autopilot_id: str) -> bool:
    return any(
        r["autopilot"] == autopilot_id and r["state"] in (*runs.ACTIVE, "waiting_gate")
        for r in runs.list_runs()
    )


def _checks(repo: str, token: str) -> github_ci.Checks:
    return lambda sha: github_push.checks(repo, sha, token)


def check_repo(body: dict[str, Any]) -> dict[str, Any]:
    """Test commands the code repository's own CI and project files run,
    for the setup's Check repo button."""
    repo = github_projects.repository_name(str(body.get("repo") or ""))
    github_watch.check_access(_github(), repo, repo)
    found = repo_check.check(_github(), repo)
    note = "" if found else f"No test command found in {repo}'s CI workflows or project files."
    return {"candidates": found, "note": note}


def handoffs() -> list[dict[str, Any]]:
    return runs.handoffs()


def handed(run_id: str, message_id: str | None, error: str = "") -> None:
    runs.handed(run_id, message_id, error)


def repositories() -> list[str]:
    try:
        listed = github_projects.list_repositories(1)
    except ValueError:
        return []
    return [str(r.get("full_name") or r.get("name")) for r in listed.get("repositories") or []]


def _now() -> int:
    return int(time.time() * 1000)
