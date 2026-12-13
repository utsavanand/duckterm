"""The GitHub issues trigger: which open issues should start a run.

Polled by the server (spec: every 2 minutes; a webhook needs a public
endpoint). An issue starts a run once. The first poll of an issue repository
only records what is already there, so turning a flow on never starts runs for
old issues. The record is kept per issue repository, so moving the autopilot
to another repository and back does not start the first one's issues again.
Changing the labels or the issue repository keeps it; the person editing
chooses whether open issues that now match should run (`waiting`, `relabel`).

Only people with write access to both the issue and the code repository start
runs: with labels, whoever added the matching label; without labels, the
issue's author. Issues that fail that check are looked at again next time, so
a maintainer can label one later.
"""

import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

WRITE = frozenset({"admin", "maintain", "write"})
Get = Callable[[str], Any]


def api(token: str) -> Get:
    def get(path: str) -> Any:
        req = urllib.request.Request(
            "https://api.github.com" + path,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "User-Agent": "duckterm-autopilot",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    return get


PER_PAGE = 100
PAGES = 10


def poll(
    get: Get,
    repo: str,
    labels: list[str],
    seen_path: Path,
    limit: int,
    code_repo: str | None = None,
) -> list[dict[str, Any]]:
    """Up to `limit` issues in repo that should start a run now, each
    recorded as started. The rest wait for a later poll. code_repo is where
    the run pushes, when the issues live elsewhere."""
    records = _records(seen_path, repo)
    found = _open_issues(get, repo, labels)
    record = records.get(repo.lower())
    if record is None:
        records[repo.lower()] = {"labels": labels, "started": sorted(found)}
        _write(seen_path, {"repos": records})
        return []
    started = set(record.get("started") or [])
    ready: list[dict[str, Any]] = []
    for number, issue in sorted(found.items()):
        if len(ready) >= limit:
            break
        if number in started:
            continue
        who = _starter(get, repo, issue, labels)
        if who and all(_can_write(get, r, who) for r in {repo, code_repo or repo}):
            ready.append(_summary(issue, who))
            started.add(number)
    if ready or record.get("labels") != labels:
        records[repo.lower()] = {**record, "labels": labels, "started": sorted(started)}
        _write(seen_path, {"repos": records})
    return ready


def waiting(get: Get, repo: str, labels: list[str], seen_path: Path) -> list[int]:
    """Open issues in repo with any of labels that have not started a run:
    what watching them would pick up, before the labeller check."""
    started = set((_records(seen_path, repo).get(repo.lower()) or {}).get("started") or [])
    return sorted(set(_open_issues(get, repo, labels)) - started)


def relabel(seen_path: Path, repo: str, labels: list[str], skip: list[int], answer: str) -> None:
    """Record a change of labels or issue repository. Issues already started
    stay started; those in skip are marked started too, so only issues
    labelled from now on run. answer is what the person chose, kept for the
    record."""
    records = _records(seen_path, repo)
    started = set((records.get(repo.lower()) or {}).get("started") or [])
    records[repo.lower()] = {
        "labels": labels,
        "started": sorted(started | set(skip)),
        "on_change": answer,
    }
    _write(seen_path, {"repos": records})


def _records(seen_path: Path, repo: str) -> dict[str, dict[str, Any]]:
    """Each issue repository's record, keyed by its lowercased name: GitHub
    names are case-insensitive, so Acme/Reports and acme/reports are one
    repository. Files from before per-repository records hold one, for
    `repo` in the file or, older still, for the repository being polled."""
    data = _read(seen_path)
    if "repos" in data:
        found = dict(data["repos"])
    elif data:
        found = {str(data.get("repo") or repo): {k: v for k, v in data.items() if k != "repo"}}
    else:
        return {}
    records: dict[str, dict[str, Any]] = {}
    for name, record in found.items():
        same = records.get(name.lower())
        if same is not None:  # written under two spellings before keys were lowercased
            record = {
                **record,
                "started": sorted(
                    set(same.get("started") or []) | set(record.get("started") or [])
                ),
            }
        records[name.lower()] = record
    return records


def check_access(get: Get, repo: str, issue_repo: str) -> None:
    """Raises ValueError unless the token can push to repo and to issue_repo,
    so a setup that cannot work is refused when it is saved."""
    code = get(f"/repos/{repo}")
    if not code:
        raise ValueError(f"The GitHub token can't reach {repo}")
    if not (code.get("permissions") or {}).get("push"):
        raise ValueError(f"The GitHub token can't push to {repo}")
    _check_branch(get, repo, code, issue_repo)
    if issue_repo != repo:
        issues = get(f"/repos/{issue_repo}")
        if not issues:
            raise ValueError(f"The GitHub token can't reach {issue_repo}")
        # who labelled an issue is checked through the collaborators API,
        # which needs push access to the issue repository too
        if not (issues.get("permissions") or {}).get("push"):
            raise ValueError(f"The GitHub token can't push to {issue_repo}")
    # push on the repository does not imply reading its issues: a fine-grained
    # token can have Contents without Issues, and then nothing would ever start
    if not isinstance(get(f"/repos/{issue_repo}/issues?state=open&per_page=1"), list):
        raise ValueError(f"The GitHub token can't read the issues in {issue_repo}")


def check_cloneable(get: Get, repo: str, issue_repo: str) -> None:
    """Raises ValueError when repo has no commits on its default branch. An
    empty repository passes every other check and only fails at clone, so
    this runs on save, on turning an autopilot on, on starting a run and
    before each scheduled pass starts issues."""
    code = get(f"/repos/{repo}")
    if not code:
        raise ValueError(f"The GitHub token can't reach {repo}")
    _check_branch(get, repo, code, issue_repo)


def _check_branch(get: Get, repo: str, code: dict[str, Any], issue_repo: str) -> None:
    branch = code.get("default_branch")
    if not isinstance(branch, str) or not branch:
        raise ValueError(f"GitHub names no default branch for {repo}, so a run can't clone it")
    # a name like "a#b" or "café" must be encoded, or it reads as empty
    if not get(f"/repos/{repo}/branches/{urllib.parse.quote(branch, safe='/')}"):
        swapped = " — are the code repository and the issue repository swapped?"
        raise ValueError(
            f"{repo} has no commits on its default branch, so a run has nothing to clone. "
            f"It looks like an issues-only repository{swapped if issue_repo != repo else '.'}"
        )


def labelled(get: Get, repo: str, labels: list[str]) -> set[int] | None:
    """Open issues that carry any of the labels now, or None when there are
    too many to read them all, so nothing is cancelled on a partial list."""
    found, complete = _listed(get, repo, labels)
    return set(found) if complete else None


def issue(get: Get, repo: str, number: int) -> dict[str, Any]:
    """One issue, for a run started by hand from the app."""
    found = get(f"/repos/{repo}/issues/{number}")
    if not found or "pull_request" in found:
        raise ValueError(f"{repo} has no issue #{number}")
    return _summary(found, None)


def _open_issues(get: Get, repo: str, labels: list[str]) -> dict[int, dict[str, Any]]:
    found, _ = _listed(get, repo, labels)
    return found


def _listed(get: Get, repo: str, labels: list[str]) -> tuple[dict[int, dict[str, Any]], bool]:
    """Open issues with any of the labels, and whether that is all of them
    (at most PAGES pages per label are read). An answer that is not a list,
    such as a 404 after the token lost access, raises: read as "no issues",
    it would cancel every run a label started."""
    found: dict[int, dict[str, Any]] = {}
    complete = True
    # GitHub's `labels` filter means all of them; a flow means any of them.
    for label in labels or [""]:
        for page in range(1, PAGES + 1):
            query = {"state": "open", "per_page": str(PER_PAGE), "page": str(page)}
            if label:
                query["labels"] = label
            items = get(f"/repos/{repo}/issues?{urllib.parse.urlencode(query)}")
            if not isinstance(items, list):
                raise ValueError(f"Could not read the open issues in {repo}")
            for item in items:
                if "pull_request" not in item:
                    found[int(item["number"])] = item
            if len(items) < PER_PAGE:
                break
        else:
            complete = False
    return found, complete


def _starter(get: Get, repo: str, issue: dict[str, Any], labels: list[str]) -> str | None:
    if not labels:
        return str((issue.get("user") or {}).get("login") or "") or None
    events = get(f"/repos/{repo}/issues/{issue['number']}/events?per_page=100") or []
    for event in reversed(events):
        if event.get("event") == "labeled" and (event.get("label") or {}).get("name") in labels:
            return str((event.get("actor") or {}).get("login") or "") or None
    return None


def _can_write(get: Get, repo: str, login: str) -> bool:
    found = get(f"/repos/{repo}/collaborators/{urllib.parse.quote(login)}/permission")
    return bool(found) and found.get("permission") in WRITE


def _summary(issue: dict[str, Any], started_by: str | None) -> dict[str, Any]:
    return {
        "number": int(issue["number"]),
        "title": str(issue.get("title") or ""),
        "body": str(issue.get("body") or ""),
        "labels": [str(lb.get("name")) for lb in issue.get("labels") or []],
        "url": str(issue.get("html_url") or ""),
        "author": str((issue.get("user") or {}).get("login") or ""),
        "started_by": started_by,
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
