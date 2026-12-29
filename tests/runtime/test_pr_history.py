"""The local pull request table: synced from GitHub, read for Home's history."""

import sqlite3
import subprocess

import pytest
from tests.runtime.test_relay import world  # noqa: F401  (fixture)
from tests.runtime.test_session_api import dispatch

from duckterm import editions
from duckterm.review import github, pr_history

DAY = 86_400_000
NOW = 1_800_000_000_000
GIT = [
    "git",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "tag.gpgsign=false",
    "-c",
    "user.name=t",
    "-c",
    "user.email=t@t",
]


def iso(ms: int) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ms / 1000, UTC).isoformat().replace("+00:00", "Z")


def pull(
    number: int, updated: int, *, merged: int | None = None, sha: str | None = None, head: str = ""
) -> dict:
    return {
        "number": number,
        "title": f"PR {number}",
        "html_url": f"https://github.com/o/r/pull/{number}",
        "state": "closed" if merged else "open",
        "draft": False,
        "user": {"login": "me"},
        "head": {"ref": head or f"b{number}"},
        "base": {"ref": "main"},
        "merge_commit_sha": sha,
        "created_at": iso(updated - DAY),
        "updated_at": iso(updated),
        "merged_at": iso(merged) if merged else None,
        "closed_at": iso(merged) if merged else None,
    }


@pytest.fixture
def conn():
    db = sqlite3.connect(":memory:")
    pr_history.initialize(db)
    return db


@pytest.fixture
def clone(tmp_path, launch):
    path = tmp_path / "r"
    path.mkdir()
    subprocess.run([*GIT, "-C", str(path), "init", "-q", "-b", "main"], check=True)
    subprocess.run(
        [*GIT, "-C", str(path), "commit", "-q", "--allow-empty", "-m", "merged"], check=True
    )
    sha = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    subprocess.run([*GIT, "-C", str(path), "tag", "-a", "v1.2", "-m", "v1.2"], check=True)
    launch(path)
    return str(path), sha


def fake_github(monkeypatch, pages: list[list[dict]]):
    asked: list[str] = []

    def request(path, token):
        asked.append(path)
        page = int(path.rsplit("page=", 1)[1])
        return pages[page - 1] if page <= len(pages) else []

    monkeypatch.setattr(github, "request", request)
    return asked


def test_first_sync_pages_back_90_days_then_later_syncs_stop_at_what_they_have(
    monkeypatch, conn, clone
) -> None:
    path, sha = clone
    full = [pull(n, NOW - n * 60_000) for n in range(300, 200, -1)]  # 100 rows: the page is full
    older = [pull(200, NOW - 2 * DAY, merged=NOW - 2 * DAY, sha=sha), pull(199, NOW - 91 * DAY)]
    asked = fake_github(monkeypatch, [full, older])
    pr_history.sync_repo(conn, "o/r", path, "t", NOW)
    assert len(asked) == 2
    numbers = {n for (n,) in conn.execute("SELECT number FROM pull_requests")}
    assert 200 in numbers and 199 not in numbers and len(numbers) == 101
    assert conn.execute(
        "SELECT state, release FROM pull_requests WHERE number = 200"
    ).fetchone() == ("merged", "v1.2")

    # Next time only what changed since: PR 300 merged; PR 299 is older than the mark.
    asked = fake_github(
        monkeypatch, [[pull(300, NOW + 60_000, merged=NOW + 60_000), pull(299, NOW - 2 * 60_000)]]
    )
    pr_history.sync_repo(conn, "o/r", path, "t", NOW + 120_000)
    assert len(asked) == 1
    assert conn.execute("SELECT state FROM pull_requests WHERE number = 300").fetchone() == (
        "merged",
    )
    # The release found earlier is kept.
    assert conn.execute("SELECT release FROM pull_requests WHERE number = 200").fetchone() == (
        "v1.2",
    )


def test_a_failed_sync_is_recorded_and_keeps_rows_and_the_mark(monkeypatch, conn, clone) -> None:
    path, _ = clone
    fake_github(monkeypatch, [[pull(5, NOW - DAY)]])
    pr_history.sync_repo(conn, "o/r", path, "t", NOW)
    mark = conn.execute("SELECT updated_through FROM pull_request_sync").fetchone()

    def down(path, token):
        raise github.GitHubError("GitHub is unreachable")

    monkeypatch.setattr(github, "request", down)
    pr_history.sync_repo(conn, "o/r", path, "t", NOW + DAY)
    assert conn.execute("SELECT updated_through, error FROM pull_request_sync").fetchone() == (
        mark[0],
        "GitHub is unreachable",
    )
    assert conn.execute("SELECT count(*) FROM pull_requests").fetchone() == (1,)


def test_history_lists_open_prs_and_merges_in_range_for_the_given_repositories(
    monkeypatch, conn, clone
) -> None:
    path, sha = clone
    fake_github(
        monkeypatch,
        [
            [
                pull(1, NOW - DAY),
                pull(2, NOW - 2 * DAY, merged=NOW - 2 * DAY, sha=sha),
                pull(3, NOW - 20 * DAY, merged=NOW - 20 * DAY, sha=sha),
            ]
        ],
    )
    pr_history.sync_repo(conn, "o/r", path, "t", NOW)
    data = pr_history.history(conn, NOW - 7 * DAY, ["o/r"])
    assert [r["number"] for r in data["open"]] == [1]
    assert [(r["number"], r["release"]) for r in data["merged"]] == [(2, "v1.2")]
    assert pr_history.history(conn, NOW - 7 * DAY, ["other/repo"])["merged"] == []


def test_a_pr_is_named_by_the_session_on_its_branch_or_its_launch_branch() -> None:
    rows = [{"head": "fix/x"}, {"head": "duckterm/abcdef12-thing"}, {"head": "release-v1"}]
    sessions = [
        {"session_key": "k1", "name": "main-dev", "branch": "fix/x"},
        {"session_key": "abcdef1234567890", "name": "ui-dev", "branch": None},
    ]
    pr_history.attribute(rows, sessions)
    assert [r["session"] for r in rows] == ["main-dev", "ui-dev", None]


def test_the_history_route_follows_the_home_flag(world, monkeypatch) -> None:  # noqa: F811
    server, owner, _, _ = world
    monkeypatch.setattr(pr_history, "sync", lambda conn, clones, now: None)
    server.edition = editions.CODE
    status, body = dispatch(server, "GET", "/prs/history?days=7", owner)
    assert status == 200 and body["merged"] == [] and body["open"] == []
    assert dispatch(server, "GET", "/prs/history?days=week", owner)[0] == 400
    server.edition = editions.EditionConfig("code", editions.CODE.features - {"home"})
    assert dispatch(server, "GET", "/prs/history?days=7", owner)[0] == 403
