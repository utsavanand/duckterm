"""Every pull request in the repositories the fleet works in, kept locally.

Home's list starts from branches sessions pushed, so a PR opened any other way
never shows, and GitHub's list endpoint returns 100 rows a call. This table is
filled from GitHub instead: each sync pages back from the newest update to the
last one it saw, so after the first run it is usually one request per
repository. A merged PR doesn't change, and its release (the first v* tag that
contains the merge) is looked up once in the local clone.

Rows are keyed by GitHub slug and number and hold no local paths, so the same
table means the same thing on another machine (owner, 2026-12-28: open Home
from another laptop later). Older builds ignore the tables, so no schema
version bump.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from duckterm.review import git, github

SCHEMA = """
CREATE TABLE IF NOT EXISTS pull_requests (
 repo TEXT NOT NULL, number INTEGER NOT NULL,
 title TEXT NOT NULL, url TEXT NOT NULL, state TEXT NOT NULL, draft INTEGER NOT NULL,
 author TEXT NOT NULL, head TEXT NOT NULL, base TEXT NOT NULL, merge_commit_sha TEXT,
 created_at INTEGER, updated_at INTEGER, merged_at INTEGER, closed_at INTEGER,
 release TEXT,
 PRIMARY KEY (repo, number)
);
CREATE INDEX IF NOT EXISTS idx_pull_requests_merged ON pull_requests(merged_at);
CREATE TABLE IF NOT EXISTS pull_request_sync (
 repo TEXT PRIMARY KEY, updated_through INTEGER, synced_at INTEGER NOT NULL, error TEXT
);
"""

# The first sync of a repository reaches back this far; later ones stop at
# the newest update they already have.
FIRST_SYNC_DAYS = 90
# 10 pages of 100 bound one repository's sync, first run included.
MAX_PAGES = 10
# Release lookups run git in the clone; a first sync can owe hundreds.
MAX_RELEASE_LOOKUPS = 300
DAY_MS = 86_400_000


def initialize(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _ms(value: Any) -> int | None:
    if not value:
        return None
    return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)


def _row(slug: str, pull: dict[str, Any]) -> tuple[Any, ...]:
    merged = _ms(pull.get("merged_at"))
    state = "merged" if merged else str(pull.get("state") or "open")
    return (
        slug,
        int(pull["number"]),
        str(pull.get("title") or ""),
        str(pull.get("html_url") or ""),
        state,
        int(bool(pull.get("draft"))),
        str((pull.get("user") or {}).get("login") or ""),
        str((pull.get("head") or {}).get("ref") or ""),
        str((pull.get("base") or {}).get("ref") or ""),
        pull.get("merge_commit_sha") if merged else None,
        _ms(pull.get("created_at")),
        _ms(pull.get("updated_at")),
        merged,
        _ms(pull.get("closed_at")),
    )


def sync_repo(conn: sqlite3.Connection, slug: str, clone: str, token: str, now_ms: int) -> None:
    """Bring one repository's rows up to date. A failure is recorded on the
    repository and leaves its rows and high-water mark as they were."""
    found = conn.execute(
        "SELECT updated_through FROM pull_request_sync WHERE repo = ?", (slug,)
    ).fetchone()
    through = found[0] if found and found[0] is not None else now_ms - FIRST_SYNC_DAYS * DAY_MS
    newest = through
    rows: list[tuple[Any, ...]] = []
    try:
        for page in range(1, MAX_PAGES + 1):
            batch = github.request(
                f"/repos/{slug}/pulls?state=all&sort=updated&direction=desc"
                f"&per_page=100&page={page}",
                token,
            )
            if not isinstance(batch, list):
                raise github.GitHubError("Unexpected pull request response")
            done = len(batch) < 100
            for pull in batch:
                updated = _ms(pull.get("updated_at")) or 0
                if updated < through:
                    done = True
                    break
                newest = max(newest, updated)
                rows.append(_row(slug, pull))
            if done:
                break
    except github.GitHubError as exc:
        with conn:
            conn.execute(
                "INSERT INTO pull_request_sync (repo, updated_through, synced_at, error) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(repo) DO UPDATE SET "
                "synced_at = excluded.synced_at, error = excluded.error",
                (slug, found[0] if found else None, now_ms, str(exc)),
            )
        return
    with conn:
        # A release found earlier survives the update: the merge it was read
        # from can't change once the PR is merged.
        conn.executemany(
            "INSERT INTO pull_requests (repo, number, title, url, state, draft, author, head, "
            "base, merge_commit_sha, created_at, updated_at, merged_at, closed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(repo, number) DO UPDATE SET title = excluded.title, url = excluded.url, "
            "state = excluded.state, draft = excluded.draft, author = excluded.author, "
            "head = excluded.head, base = excluded.base, "
            "merge_commit_sha = excluded.merge_commit_sha, created_at = excluded.created_at, "
            "updated_at = excluded.updated_at, merged_at = excluded.merged_at, "
            "closed_at = excluded.closed_at",
            rows,
        )
        conn.execute(
            "INSERT INTO pull_request_sync (repo, updated_through, synced_at, error) "
            "VALUES (?, ?, ?, NULL) ON CONFLICT(repo) DO UPDATE SET "
            "updated_through = excluded.updated_through, synced_at = excluded.synced_at, "
            "error = NULL",
            (slug, newest, now_ms),
        )
    _fill_releases(conn, slug, clone)


def _fill_releases(conn: sqlite3.Connection, slug: str, clone: str) -> None:
    owed = conn.execute(
        "SELECT number, merge_commit_sha FROM pull_requests WHERE repo = ? AND release IS NULL "
        "AND merge_commit_sha IS NOT NULL ORDER BY merged_at DESC LIMIT ?",
        (slug, MAX_RELEASE_LOOKUPS),
    ).fetchall()
    found = [(tag, slug, number) for number, sha in owed if (tag := git.tag_containing(clone, sha))]
    with conn:
        conn.executemany(
            "UPDATE pull_requests SET release = ? WHERE repo = ? AND number = ?", found
        )


def sync(conn: sqlite3.Connection, clones: dict[str, str], now_ms: int) -> str | None:
    """Sync every repository (slug → local clone). Returns why nothing could
    be synced, or None."""
    token, reason = github.token()
    if not token:
        return reason
    for slug, clone in clones.items():
        sync_repo(conn, slug, clone, token, now_ms)
    return None


def repositories(roots: list[str]) -> dict[str, str]:
    """GitHub slug → local clone, for clones that have a GitHub origin."""
    found: dict[str, str] = {}
    for root in roots:
        slug = git.github_slug(root)
        if slug and slug not in found:
            found[slug] = root
    return found


def history(conn: sqlite3.Connection, since_ms: int, repos: list[str]) -> dict[str, Any]:
    """Open PRs, PRs merged since since_ms, newest first, and each
    repository's sync state."""
    if not repos:
        return {"open": [], "merged": [], "repos": []}
    marks = ",".join("?" * len(repos))
    columns = (
        "repo, number, title, url, state, draft, author, head, base, created_at, "
        "updated_at, merged_at, release"
    )
    conn.row_factory = sqlite3.Row
    opened = conn.execute(
        f"SELECT {columns} FROM pull_requests WHERE state = 'open' AND repo IN ({marks}) "
        "ORDER BY updated_at DESC",
        repos,
    ).fetchall()
    merged = conn.execute(
        f"SELECT {columns} FROM pull_requests WHERE merged_at >= ? AND repo IN ({marks}) "
        "ORDER BY merged_at DESC",
        (since_ms, *repos),
    ).fetchall()
    state = conn.execute(
        f"SELECT repo, synced_at, error FROM pull_request_sync WHERE repo IN ({marks}) "
        "ORDER BY repo",
        repos,
    ).fetchall()
    return {
        "open": [dict(r) for r in opened],
        "merged": [dict(r) for r in merged],
        "repos": [dict(r) for r in state],
    }


def release_dates(clone: str) -> dict[str, int]:
    """Each v* tag's date, so the page can say when a release shipped."""
    try:
        out = git.run(
            clone, "for-each-ref", "--format=%(refname:short) %(creatordate:unix)", "refs/tags/v*"
        )
    except git.ReviewGitError:
        return {}
    dates: dict[str, int] = {}
    for line in out.splitlines():
        tag, _, when = line.rpartition(" ")
        if tag and when.isdigit():
            dates[tag] = int(when) * 1000
    return dates


def attribute(rows: list[dict[str, Any]], sessions: list[dict[str, Any]]) -> None:
    """Name the session that made each PR where its branch says so: the branch
    a session row is on, or a launched session's duckterm/<key prefix> branch."""
    by_branch = {str(s["branch"]): s for s in sessions if s.get("branch")}
    by_prefix = {str(s["session_key"])[:8]: s for s in sessions if s.get("session_key")}
    for row in rows:
        head = str(row.get("head") or "")
        found = by_branch.get(head)
        if found is None and head.startswith("duckterm/"):
            found = by_prefix.get(head[len("duckterm/") :][:8])
        row["session_key"] = found["session_key"] if found else None
        row["session"] = (found.get("name") or None) if found else None
