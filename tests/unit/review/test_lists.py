import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from duckterm.persistence.history import HistoryStore
from duckterm.review import lists, workspace

NO_SIGNING = ["-c", "tag.gpgsign=false", "-c", "tag.forceSignAnnotated=false"]


def run(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-c",
            "tag.gpgsign=false",
            "-c",
            "tag.forceSignAnnotated=false",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text)
    run(repo, "add", name)
    run(repo, "commit", "-q", "-m", message)
    return run(repo, "rev-parse", "HEAD")


def pull(number: int, head: str, **extra: object) -> dict[str, object]:
    row = {
        "number": number,
        "title": f"PR {number}",
        "body": "",
        "url": f"https://github.com/o/r/pull/{number}",
        "state": "open",
        "draft": False,
        "author": "bot",
        "head": head,
        "head_sha": "0" * 40,
        "base": "main",
        "merge_commit_sha": None,
        "merged_at": None,
        "updated_at": "2026-10-22T10:00:00Z",
        "created_at": "2026-10-22T09:00:00Z",
    }
    row.update(extra)
    return row


@pytest.fixture
def launched_everywhere(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests of how pushes are parsed and placed: every directory counts
    as launched, so only the parsing decides."""
    monkeypatch.setattr(lists.git, "launched_roots", lambda: [Path("/")])


@pytest.fixture
def clone(git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launch: Any) -> Path:
    """A clone with `origin`, so pushes and remote heads are real, and GitHub
    stubbed to a fixed pull list. Recorded as a launch folder."""
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(git_repo), str(clone)], check=True)
    launch(clone)
    run(clone, "config", "user.email", "t@duckterm.local")
    run(clone, "config", "user.name", "T")
    run(clone, "remote", "set-url", "--push", "origin", str(git_repo))
    monkeypatch.setattr(lists.git, "github_slug", lambda repo: "o/r")
    monkeypatch.setattr(lists.github, "token", lambda: ("tok", None))
    monkeypatch.setattr(
        lists.github, "check_runs", lambda *a: {"total": 2, "failed": 0, "pending": 0, "passed": 2}
    )
    monkeypatch.setattr(lists.github, "review_state", lambda *a: "none")
    lists._cache.clear()
    return clone


def session(key: str, path: Path, grp: str = "team") -> dict[str, object]:
    return {"session_key": key, "name": key, "worktree_path": str(path), "cwd": None, "grp": grp}


def test_claims_pr_by_branch_and_reports_unpushed_work(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(clone, "checkout", "-q", "-b", "duckterm/aaa")
    commit(clone, "a.txt", "a\n", "a")
    run(clone, "push", "-q", "-u", "origin", "duckterm/aaa")
    commit(clone, "a2.txt", "a2\n", "a2 not pushed")
    monkeypatch.setattr(
        lists.github,
        "pulls",
        lambda slug, token: [pull(5, "duckterm/aaa"), pull(6, "someone/else")],
    )

    result = lists.build([session("s1", clone)])
    assert [r["branch"] for r in result["rows"]] == ["duckterm/aaa"]
    row = result["rows"][0]
    assert row["pr"]["number"] == 5
    assert row["session"] == {"key": "s1", "name": "s1"}
    assert row["status"] == "open"
    assert row["pushed"] is True
    assert row["unpushed_commits"] == 1
    assert row["ahead"] == 2
    assert row["size"] == {"files": 2, "additions": 2, "deletions": 0}
    assert row["conflict"] is False
    assert result["repos"][0]["connected"] is True


def test_folder_list_shows_only_its_own_sessions_prs(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(clone, "checkout", "-q", "-b", "duckterm/bbb")
    commit(clone, "b.txt", "b\n", "b")
    monkeypatch.setattr(
        lists.github,
        "pulls",
        lambda slug, token: [
            pull(9, "duckterm/bbb"),
            pull(10, "hand/made", author="utsav"),
            pull(11, "another-session/branch"),
        ],
    )
    result = lists.build([session("s2", clone)])
    assert [(r["branch"], r["pr"]["number"]) for r in result["rows"]] == [("duckterm/bbb", 9)]
    assert result["rows"][0]["session"] == {"key": "s2", "name": "s2"}


def test_no_pr_and_nothing_pushed_shows_unpushed_only_when_ahead(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lists.github, "pulls", lambda slug, token: [])
    run(clone, "checkout", "-q", "-b", "duckterm/idle")
    assert lists.build([session("s3", clone)])["rows"] == []
    commit(clone, "w.txt", "w\n", "work")
    lists._cache.clear()
    rows = lists.build([session("s3", clone)])["rows"]
    assert [(r["status"], r["label"]) for r in rows] == [("unpushed", "Not pushed")]
    assert rows[0]["compare_url"] is None


def test_merged_pr_names_the_release_tag(
    git_repo: Path, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(clone, "checkout", "-q", "-b", "duckterm/ccc")
    sha = commit(clone, "c.txt", "c\n", "c")
    run(clone, "push", "-q", "-u", "origin", "duckterm/ccc")
    # The merge and the release tag happen upstream, as they do on GitHub.
    run(git_repo, "merge", "-q", "--no-ff", "-m", "merge ccc", "duckterm/ccc")
    merge_sha = run(git_repo, "rev-parse", "HEAD")
    run(git_repo, "tag", "-m", "release", "v1.2.3")
    monkeypatch.setattr(
        lists.github,
        "pulls",
        lambda slug, token: [
            pull(
                12,
                "duckterm/ccc",
                state="merged",
                merged_at="2026-10-22T11:00:00Z",
                merge_commit_sha=merge_sha,
                head_sha=sha,
            )
        ],
    )
    row = lists.build([session("s4", clone)])["rows"][0]
    assert row["status"] == "merged"
    assert row["label"] == "Merged · v1.2.3"
    assert row["version"] == "v1.2.3"
    assert row["checks"] is None


def test_github_errors_keep_git_facts(clone: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(slug: str, token: str) -> list[dict[str, object]]:
        raise lists.github.GitHubError("GitHub rate limit reached; status will refresh later")

    monkeypatch.setattr(lists.github, "pulls", boom)
    run(clone, "checkout", "-q", "-b", "duckterm/ddd")
    commit(clone, "d.txt", "d\n", "d")
    run(clone, "push", "-q", "-u", "origin", "duckterm/ddd")
    result = lists.build([session("s5", clone)])
    assert result["rows"][0]["status"] == "pushed"
    assert (
        result["rows"][0]["compare_url"]
        == "https://github.com/o/r/compare/main...duckterm/ddd?expand=1"
    )
    assert result["repos"][0]["error"] == "GitHub rate limit reached; status will refresh later"


def test_cache_serves_within_ttl_and_refresh_bypasses_it(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def pulls(slug: str, token: str) -> list[dict[str, object]]:
        calls.append(1)
        return []

    monkeypatch.setattr(lists.github, "pulls", pulls)
    run(clone, "checkout", "-q", "-b", "duckterm/eee")
    commit(clone, "e.txt", "e\n", "e")
    lists.build([session("s6", clone)])
    lists.build([session("s6", clone)])
    assert len(calls) == 1
    lists.build([session("s6", clone)], refresh=True)
    assert len(calls) == 2


@pytest.mark.usefixtures("launched_everywhere")
def test_branch_owners_reads_pushes_and_pr_creates_from_recorded_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lists.git, "repo_root", lambda directory: "/repo")
    commands = [
        ("dev", 10, "cd /tmp/wt && git push -u origin feat/x 2>&1 | tail -1", "/w"),
        ("rel", 5, "git -C /p push origin HEAD:release-v1 +refs/heads/y:refs/heads/z", "/w"),
        ("lite", 20, 'gh pr create --base main --head owner:fix/q --title "don\'t"', "/w"),
        # The command after a heredoc is read; the heredoc body is not.
        ("dev", 30, "cat > body.md <<'EOF'\nit doesn't build\nEOF\ngit push origin other", "/w"),
        # A commit message quoted across lines does not hide the push on its last line.
        ("dev", 35, 'git commit -m "Fix it\n\nTested: gate." && git push -q origin docs/x', "/w"),
        # Deletions, bare pushes and a quoted mention name no branch.
        ("dev", 40, "git push origin --delete gone; git push; echo 'git push origin nope'", "/w"),
        # The release session pushing a merge later does not take the branch.
        ("rel", 50, "git push origin feat/x", "/w"),
    ]
    assert lists.branch_owners(commands) == {
        ("/repo", "release-v1"): "rel",
        ("/repo", "z"): "rel",
        ("/repo", "feat/x"): "dev",
        ("/repo", "fix/q"): "lite",
        ("/repo", "other"): "dev",
        ("/repo", "docs/x"): "dev",
    }


@pytest.mark.parametrize(
    "command",
    [
        "git push origin :fix/owned",
        "git push origin +:fix/owned",
        "git push --dry-run origin fix/owned",
        "git push -n origin fix/owned",
        "cat <<'EOF' > notes\ngit push origin fix/owned\nEOF",
        'cat > notes <<"DOC"\ngh pr create --head fix/owned\nDOC',
    ],
)
def test_deletes_dry_runs_and_heredoc_bodies_claim_no_branch(
    command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main-qa's regressions on #367."""
    monkeypatch.setattr(lists.git, "repo_root", lambda directory: "/repo")
    assert lists.branch_owners([("release", 1, command, "/w")]) == {}


@pytest.mark.usefixtures("launched_everywhere")
def test_the_same_branch_name_in_two_repositories_has_two_owners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lists.git, "repo_root", lambda directory: directory + "-root")
    commands = [
        ("a", 1, "git push origin fix/x", "/one"),
        ("b", 2, "git push origin fix/x", "/two"),
    ]
    assert lists.branch_owners(commands) == {
        ("/one-root", "fix/x"): "a",
        ("/two-root", "fix/x"): "b",
    }


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        # Every heredoc opened on a line is consumed before commands resume.
        (
            "cat <<FIRST <<SECOND\nfirst body\nFIRST\ngit push origin ghost\nSECOND\n"
            "git push origin real",
            ["real"],
        ),
        ("cat <<-EOF\n\tgit push origin ghost\n\tEOF\ngit push origin real", ["real"]),
        (
            "gh pr create --head real --body \"$(cat <<'EOF'\n"
            "it doesn't\ngit push origin ghost\nEOF\n)\"",
            ["real"],
        ),
        # A `<<` or `#` inside quotes or a comment opens nothing.
        ("printf '%s' 'example <<EOF'\ngit push origin real", ["real"]),
        ('echo "a <<EOF"\ngit push origin real', ["real"]),
        ("# notes <<EOF\ngit push origin real", ["real"]),
        ("git push origin real # not ghost", ["real"]),
        # Unreadable or unfinished syntax claims nothing.
        ("echo 'unclosed\ngit push origin ghost", []),
        ("cat <<E'OF'\ngit push origin ghost\nEOF\ngit push origin real", ["real"]),
        ("printf '%s' ';' 'git push origin ghost'", []),
        ("cat <<EOF\ngit push origin ghost", []),
    ],
)
@pytest.mark.usefixtures("launched_everywhere")
def test_heredocs_quotes_and_comments_are_read_as_the_shell_reads_them(
    command: str, expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """main-qa's second pass on #367."""
    monkeypatch.setattr(lists.git, "repo_root", lambda directory: "/repo")
    owners = lists.branch_owners([("dev", 1, command, "/w")])
    assert owners == {("/repo", branch): "dev" for branch in expected}


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git -C /other push origin topic", "/other"),
        ("git -C /other -C sub push origin topic", "/other/sub"),
        ("git -C sub push origin topic", "/recorded/sub"),
        ("cd /other && git push origin topic", "/other"),
        ("cd sub; cd ..; git -C x push origin topic", "/recorded/x"),
        ("(cd /other && git status); git push origin topic", "/recorded"),
        ("(cd /other; git push origin topic); git status", "/other"),
        ("cd /other\ngit push origin topic", "/other"),
        ("git -C/other push origin topic", "/other"),
        ("git -C ../other -C child push origin topic", "/other/child"),
        # The directory cannot be known: nothing is claimed.
        # Variables are never expanded, quoted or not, and an assignment in a
        # subshell cannot leak out (main-qa's third pass).
        ("S=/other; cd $S && git push origin topic", None),
        ("S=/other; cd '$S'; git push origin topic", None),
        ('S=/outer; (S=/inner); cd "$S"; git push origin topic', None),
        ("git --namespace=x push origin topic", None),
        ("cd - && git push origin topic", None),
        ("git --git-dir=/x/.git push origin topic", None),
        ("gh pr create --repo owner/other --head topic", None),
        # A repository override stays in force past a later -C (main-qa's
        # fourth pass), and -R counts attached too.
        ("git --git-dir=/actual/.git -C /other push origin topic", None),
        ("gh pr create -Rowner/other --head topic", None),
        ("gh pr create --repo=owner/other --head topic", None),
        ("cd $W && git -C /other push origin topic", "/other"),
    ],
)
@pytest.mark.usefixtures("launched_everywhere")
def test_each_push_is_owned_in_the_repository_it_ran_in(
    command: str, expected: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lists.git, "repo_root", lambda directory: directory)
    owners = lists.branch_owners([("dev", 1, command, "/recorded")])
    assert owners == ({(expected, "topic"): "dev"} if expected else {})


@pytest.mark.usefixtures("launched_everywhere")
def test_a_push_from_a_removed_worktree_maps_through_its_worktree_add(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def repo_root(directory: str) -> str:
        if directory.startswith("/tmp/"):
            raise lists.git.ReviewGitError("not a git repository")
        return directory + "-root"

    monkeypatch.setattr(lists.git, "repo_root", repo_root)
    commands = [
        ("rel", 1, "git worktree add -q -b topic /tmp/wt origin/main", "/repo"),
        ("rel", 2, "cd /tmp/wt && git push origin topic", "/elsewhere"),
        ("rel", 3, "cd /tmp/unknown && git push origin stray", "/repo"),
        # A first push that cannot be placed leaves the branch unowned; a
        # later push from elsewhere does not take it.
        ("dev", 4, "cd $W && git push origin unplaced", "/repo"),
        ("rel", 5, "git push origin unplaced", "/repo"),
    ]
    assert lists.branch_owners(commands) == {("/repo-root", "topic"): "rel"}


def test_pushed_branches_with_a_pr_join_the_session_beside_its_checkout(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(clone, "checkout", "-q", "-b", "duckterm/fff")
    commit(clone, "f.txt", "f\n", "f")
    monkeypatch.setattr(
        lists.github,
        "pulls",
        lambda slug, token: [
            pull(20, "duckterm/fff"),
            pull(21, "fix/from-a-temp-worktree"),
            pull(22, "release-v9", state="merged", merged_at="2026-10-22T11:00:00Z"),
            pull(23, "someone/else"),
        ],
    )
    repo = lists.git.repo_root(str(clone))
    owners = {
        (repo, "fix/from-a-temp-worktree"): "s7",
        (repo, "release-v9"): "s7",
        (repo, "pushed/no-pr"): "s7",
        (repo, "someone/else"): "other-session",
        ("/another/repo", "duckterm/fff"): "s7",
    }
    rows = lists.build([session("s7", clone)], owners=owners)["rows"]
    assert sorted(r["pr"]["number"] for r in rows) == [20, 21, 22]
    assert {r["session"]["key"] for r in rows} == {"s7"}
    merged = next(r for r in rows if r["branch"] == "release-v9")
    assert merged["status"] == "merged"


def test_push_commands_come_from_real_tool_calls_in_the_window(tmp_path: Path) -> None:
    history = HistoryStore(tmp_path / "db.sqlite")

    def bash(
        key: str, ts: int, command: str, event_type: str = "PreToolUse", **extra: object
    ) -> None:
        history.record(
            {
                "_id": f"{key}-{ts}",
                "_ts": ts,
                "event_type": event_type,
                "session_key": key,
                "cwd": "/w",
                "tool_name": "Bash",
                "tool_input": {"command": command},
                **extra,
            }
        )

    bash("rel", 100, "git push origin release-v1")
    bash("dev", 200, "git push -u origin feat/new")
    bash("dev", 300, "pytest -q")
    bash("dev", 400, "git push origin feat/after", event_type="PostToolUse")
    bash("old", 50, "git push origin feat/too-old")
    # main-qa: a test event, or any event from a test session, cannot take a branch.
    bash("probe", 500, "git push origin feat/new", test=True)
    history.record(
        {
            "_id": "qa-start",
            "_ts": 550,
            "event_type": "SessionStart",
            "session_key": "qa",
            "test": True,
        }
    )
    bash("qa", 600, "git push origin fix/owned")
    commands = history.push_commands(100)
    assert [(key, ts, directory) for key, ts, _, directory in commands] == [
        ("rel", 100, "/w"),
        ("dev", 200, "/w"),
    ]


def test_folder_members_leave_out_test_sessions(tmp_path: Path) -> None:
    history = HistoryStore(tmp_path / "folder.sqlite")
    for key, test in (("real", False), ("synthetic", True)):
        history.record(
            {"_id": key, "_ts": 100, "event_type": "SessionStart", "session_key": key, "test": test}
        )
        history.set_meta(key, group="team")
    assert [row["session_key"] for row in lists.folder_members(history, "team")] == ["real"]


def review_author(sessions: list[dict], owners: dict, repo: Path, branch: str) -> str | None:
    """Server._review_author against these sessions and first-push owners,
    with real git for every checkout."""
    import asyncio

    from duckterm.server import Server

    class History:
        def sessions(self) -> list[dict]:
            return sessions

    class Subject:
        history = History()
        _branch_owners_cache = (float("inf"), owners)
        _branch_owners = Server._branch_owners

    root = lists.git.repo_root(str(repo))
    found = asyncio.run(Server._review_author(Subject(), root, branch))  # type: ignore[arg-type]
    return found["key"] if found else None


def test_review_author_is_the_first_pusher_even_after_it_ended(git_repo: Path) -> None:
    run(git_repo, "checkout", "-q", "-b", "topic")
    sessions = [
        {"session_key": "pusher", "cwd": "/gone", "ended_at": 1},
        {"session_key": "sitter", "cwd": str(git_repo), "branch": "topic"},
    ]
    owners = {(lists.git.repo_root(str(git_repo)), "topic"): "pusher"}
    assert review_author(sessions, owners, git_repo, "topic") == "pusher"
    assert review_author(sessions, {}, git_repo, "topic") == "sitter"
    sessions[1]["ended_at"] = 2
    assert review_author(sessions, {}, git_repo, "topic") is None


def test_review_author_follows_the_checkout_as_it_changes(
    git_repo: Path, tmp_path: Path, launch: Any
) -> None:
    """No answer outlives the checkout: switching branches moves the author
    at once, and a checkout made after a miss is found on the next look."""
    run(git_repo, "checkout", "-q", "-b", "topic")
    sessions = [{"session_key": "s", "cwd": str(git_repo), "branch": "topic"}]
    assert review_author(sessions, {}, git_repo, "topic") == "s"
    run(git_repo, "checkout", "-q", "-b", "other")
    assert review_author(sessions, {}, git_repo, "topic") is None
    assert review_author(sessions, {}, git_repo, "other") == "s"
    # A detached checkout is on no branch, whatever branch was recorded.
    sessions[0]["branch"] = "other"
    run(git_repo, "checkout", "-q", "--detach", "HEAD")
    assert review_author(sessions, {}, git_repo, "other") is None

    later = launch(tmp_path / "later")
    sessions = [{"session_key": "late", "cwd": str(later)}]
    assert review_author(sessions, {}, git_repo, "main") is None
    later.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(later)], check=True)
    assert review_author(sessions, {}, later, "main") == "late"


def test_review_author_must_be_in_the_reviewed_repository(git_repo: Path, tmp_path: Path) -> None:
    run(git_repo, "checkout", "-q", "-b", "topic")
    elsewhere = tmp_path / "elsewhere"
    subprocess.run(["git", "init", "-q", "-b", "topic", str(elsewhere)], check=True)
    sessions = [{"session_key": "b", "cwd": str(elsewhere), "branch": "topic"}]
    assert review_author(sessions, {}, git_repo, "topic") is None
    sessions.append({"session_key": "a", "cwd": str(git_repo), "branch": "main"})
    assert review_author(sessions, {}, git_repo, "topic") == "a"


@pytest.mark.parametrize("mode", ["detached", "rebase"])
def test_a_detached_session_keeps_the_pr_it_pushed(
    clone: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Off any branch (mid-rebase too), a session claims no checkout branch
    but still lists the PR it pushed, and drops nothing it didn't push."""
    run(clone, "checkout", "-q", "-b", "topic")
    tip = commit(clone, "README.md", "topic change\n", "topic work")
    run(clone, "push", "-q", "-u", "origin", "topic")
    monkeypatch.setattr(lists.github, "pulls", lambda *a: [pull(7, "topic", head_sha=tip)])
    rows = [session("s", clone)]
    owners = lists.branch_owners([("s", 1, "git push origin topic", str(clone))])
    assert [r["branch"] for r in lists.build(rows, owners=owners)["rows"]] == ["topic"]
    if mode == "detached":
        run(clone, "checkout", "-q", "--detach", "HEAD")
    else:
        run(clone, "checkout", "-q", "main")
        commit(clone, "README.md", "main change\n", "conflicting main work")
        run(clone, "checkout", "-q", "topic")
        rebase = subprocess.run(["git", "-C", str(clone), "rebase", "main"], capture_output=True)
        assert rebase.returncode == 1
    assert run(clone, "branch", "--show-current") == ""
    built = lists.build(rows, owners=owners, refresh=True)
    assert [(r["branch"], r["pr"]["number"]) for r in built["rows"]] == [("topic", 7)]
    assert lists.build(rows, owners={}, refresh=True)["rows"] == []


def test_a_local_folder_origin_is_named_unsupported_not_unreachable(
    clone: Path, monkeypatch: pytest.MonkeyPatch, launch: Any
) -> None:
    monkeypatch.setattr(lists.git, "_REMOTE_PROTOCOLS", ("https", "ssh"))
    monkeypatch.setattr(lists.git, "github_slug", lambda repo: None)
    run(clone, "checkout", "-q", "-b", "duckterm/fff")
    result = lists.build([session("s7", clone)])
    assert "https or ssh URL" in result["repos"][0]["error"]
    run(clone, "remote", "set-url", "origin", "https://example.invalid/r.git")
    lists._cache.clear()
    other = launch(clone.parent / "other")
    subprocess.run(["git", "clone", "-q", str(clone), str(other)], check=True)
    run(other, "remote", "set-url", "origin", "https://example.invalid/r.git")
    assert lists.build([session("s8", other)])["repos"][0]["error"] == "The remote is unreachable"


def fake_reads(monkeypatch: pytest.MonkeyPatch, seconds: float) -> list[float]:
    """Replace the slow git and GitHub read with one that takes `seconds`, lists
    one more pull request each time (#1, then #1 and #2, ...) and records when
    it ran; returns those times."""
    reads: list[float] = []

    def read(repo: str) -> dict[str, Any]:
        started = time.time()
        time.sleep(seconds)
        n = len(reads) + 1
        pulls = [
            {"number": i, "head": "feature", "head_sha": "", "base": "main"}
            for i in range(1, n + 1)
        ]
        entry = {"started": started, "at": time.time(), "missing": set(), "error": None}
        entry |= {"slug": None, "default": "main", "heads": None, "pulls": pulls}
        entry["read"] = n
        reads.append(entry["at"])
        with lists._lock:
            lists._cache[repo] = entry
        return entry

    monkeypatch.setattr(lists, "_read_repo_state", read)
    clear_cache()
    return reads


def clear_cache() -> None:
    lists._cache.clear()
    lists._wanted.clear()
    lists.missing_pulls.clear()


def test_a_review_pages_parallel_requests_share_one_read(monkeypatch: pytest.MonkeyPatch) -> None:
    reads = fake_reads(monkeypatch, 0.2)
    with ThreadPoolExecutor(4) as pool:
        states = list(pool.map(lambda _: lists._repo_state("/r", [], refresh=False), range(4)))
    assert len(reads) == 1
    assert {s["read"] for s in states} == {1}


def test_an_old_copy_is_served_at_once_and_refreshed_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = fake_reads(monkeypatch, 0.2)
    lists._repo_state("/r", [], refresh=False)
    lists._cache["/r"]["at"] -= lists.CACHE_SECONDS + 1
    started = time.time()
    state = lists._repo_state("/r", [], refresh=False)
    assert time.time() - started < 0.1 and state["read"] == 1
    deadline = time.time() + 5
    while len(reads) < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert lists._repo_state("/r", [], refresh=False)["read"] == 2
    # The owner's Refresh waits for a new read.
    assert lists._repo_state("/r", [], refresh=True)["read"] == 3


def test_a_pull_request_opened_after_the_copy_was_read_still_opens(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(git_repo, "checkout", "-q", "-b", "feature")
    commit(git_repo, "new.txt", "new\n", "feature")
    reads = fake_reads(monkeypatch, 0)
    lists._repo_state(str(git_repo), [], refresh=False)  # lists only #1
    target = workspace.resolve(str(git_repo), "2")
    assert target.pr is not None and target.pr["number"] == 2
    assert len(reads) == 2


def wait_for(condition: Any) -> None:
    deadline = time.time() + 5
    while not condition() and time.time() < deadline:
        time.sleep(0.02)


def test_a_copy_past_the_ceiling_is_read_again_before_it_is_served(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = fake_reads(monkeypatch, 0)
    lists._repo_state("/r", [], refresh=False)
    lists._cache["/r"]["at"] -= lists.STALE_SECONDS + 1
    assert lists._repo_state("/r", [], refresh=False)["read"] == 2
    assert len(reads) == 2


def test_a_refresh_waits_for_a_read_that_starts_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    reads = fake_reads(monkeypatch, 0.3)
    with ThreadPoolExecutor(1) as pool:
        cold = pool.submit(lists._repo_state, "/r", [], refresh=False)
        wait_for(lambda: lists._repo_lock("/r").locked())
        # The cold read began before the owner pressed Refresh, so it can't answer it.
        assert lists._repo_state("/r", [], refresh=True)["read"] == 2
        assert cold.result()["read"] == 1
    assert len(reads) == 2


@pytest.fixture
def origin(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The real reader over stubbed git and GitHub, a clock the test moves, and
    background refreshes that run inline (shaped after main-qa-2's probes on #566)."""
    o = SimpleNamespace(
        clock=[1000.0],
        fetched=[],
        heads={"main": "1", "first": "2", "second": "3"},
        pulls=[{"number": 7, "head": "first"}],
        github=None,
        token=("token", None),
    )
    monkeypatch.setattr(lists.time, "time", lambda: o.clock[0])
    monkeypatch.setattr(lists.git, "github_slug", lambda repo: "qa/repo")
    monkeypatch.setattr(lists.git, "default_branch", lambda repo: "main")
    monkeypatch.setattr(lists.git, "remote_heads", lambda repo: o.heads)
    monkeypatch.setattr(lists.git, "fetch", lambda repo, wanted: o.fetched.append(wanted))
    monkeypatch.setattr(lists.github, "token", lambda: o.token)

    def pulls(slug: str, token: str) -> list[dict[str, Any]]:
        if o.github:
            raise o.github
        return list(o.pulls)

    monkeypatch.setattr(lists.github, "pulls", pulls)

    class Inline:
        def __init__(self, target: Any, args: tuple[Any, ...], **_: Any) -> None:
            self.run = lambda: target(*args)

        def start(self) -> None:
            self.run()

    monkeypatch.setattr(lists.threading, "Thread", Inline)
    clear_cache()
    yield o
    clear_cache()


def test_a_branch_asked_for_on_a_cache_hit_is_fetched_by_later_reads(origin: Any) -> None:
    lists._repo_state("/r", ["first"], refresh=False)
    lists._repo_state("/r", ["second", "gone"], refresh=False)  # a hit: no read
    origin.clock[0] += 1
    # A review asks for no branches; the PR list's are still fetched.
    lists._repo_state("/r", [], refresh=True)
    assert origin.fetched == [["main", "first"], ["main", "first", "second"]]


def test_a_default_branch_origin_no_longer_has_is_not_fetched(
    origin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # After a master -> main rename origin/HEAD can still say master; naming it
    # would make git refuse the whole fetch (security on #566).
    origin.heads = {"main": "1", "first": "2"}
    monkeypatch.setattr(lists.git, "default_branch", lambda repo: "master")
    lists._repo_state("/r", ["first"], refresh=False)
    assert origin.fetched == [["first"]]


@pytest.mark.parametrize("age", [lists.CACHE_SECONDS + 1, lists.STALE_SECONDS + 1])
def test_a_github_failure_keeps_the_last_pulls_and_says_so(origin: Any, age: float) -> None:
    lists._repo_state("/r", [], refresh=False)
    origin.github = lists.github.GitHubError("GitHub is down")
    origin.clock[0] += age
    lists._repo_state("/r", [], refresh=False)
    state = lists._cache["/r"]
    assert state["pulls"] == [{"number": 7, "head": "first"}]
    assert state["error"] == "GitHub is down"
    # Git facts still refresh: a repository without a GitHub token always has
    # an error, and its heads must not freeze at the first read.
    assert len(origin.fetched) == 2 and state["at"] == origin.clock[0]


@pytest.mark.parametrize(
    ("slug", "error"), [("qa/repo", None), (None, "The remote is unreachable")]
)
def test_an_unreachable_origin_keeps_the_last_heads_and_says_they_are_old(
    origin: Any, monkeypatch: pytest.MonkeyPatch, slug: str | None, error: str | None
) -> None:
    # Security on #566 at b16d99b0: after one good read, a non-GitHub origin
    # that went offline showed its old heads as current with no error.
    monkeypatch.setattr(lists.git, "github_slug", lambda repo: slug)
    monkeypatch.setattr(lists.git, "origin_unsupported", lambda repo: False)
    lists._repo_state("/r", [], refresh=False)
    monkeypatch.setattr(lists.git, "remote_heads", lambda repo: None)
    origin.clock[0] += lists.STALE_SECONDS + 1
    state = lists._repo_state("/r", [], refresh=False)
    assert state["heads"] == origin.heads
    assert state["error"] == error
    assert (
        state["fetch_error"] == "The remote is unreachable, so these heads are from the last read"
    )


def test_callers_queued_behind_a_failing_read_take_its_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_reads(monkeypatch, 0)
    lists._repo_state("/r", [], refresh=False)
    lists._cache["/r"]["at"] -= lists.STALE_SECONDS + 1
    tries: list[float] = []

    def failing(repo: str) -> dict[str, Any]:
        tries.append(time.time())
        time.sleep(0.3)
        raise OSError("origin hung up")

    monkeypatch.setattr(lists, "_read_repo_state", failing)
    with ThreadPoolExecutor(3) as pool:
        states = list(pool.map(lambda _: lists._repo_state("/r", [], refresh=False), range(3)))
    assert len(tries) == 1
    assert all(s["error"] == "Couldn't refresh from origin: origin hung up" for s in states)


def test_a_read_that_throws_keeps_the_copy_names_the_error_and_waits_to_retry(
    origin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    lists._repo_state("/r", [], refresh=False)
    tries: list[float] = []

    def offline(repo: str) -> list[str]:
        tries.append(origin.clock[0])
        raise RuntimeError("git crashed")

    monkeypatch.setattr(lists.git, "default_branch", offline)
    origin.clock[0] += lists.STALE_SECONDS + 1  # past the ceiling, so the read is synchronous
    state = lists._repo_state("/r", [], refresh=False)
    assert state["pulls"] == [{"number": 7, "head": "first"}]
    assert state["error"] == "Couldn't refresh from origin: git crashed"
    origin.clock[0] += lists.CACHE_SECONDS - 1
    lists._repo_state("/r", [], refresh=False)
    assert len(tries) == 1
    origin.clock[0] += 1
    lists._repo_state("/r", [], refresh=False)
    assert len(tries) == 2


def test_a_recovered_read_clears_the_failure(origin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    lists._repo_state("/r", [], refresh=False)
    monkeypatch.setattr(lists.git, "remote_heads", lambda repo: (_ for _ in ()).throw(OSError("x")))
    origin.clock[0] += lists.STALE_SECONDS + 1
    lists._repo_state("/r", [], refresh=False)
    monkeypatch.setattr(lists.git, "remote_heads", lambda repo: origin.heads)
    origin.pulls.append({"number": 8, "head": "second"})
    origin.clock[0] += lists.CACHE_SECONDS
    state = lists._repo_state("/r", [], refresh=False)
    assert len(state["pulls"]) == 2 and state["error"] is None and "failed_at" not in state


def test_a_cold_read_that_throws_is_not_cached(
    origin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lists.git, "remote_heads", lambda repo: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        lists._repo_state("/r", [], refresh=False)
    assert "/r" not in lists._cache


def test_unknown_pull_request_numbers_re_read_once_each_per_repository(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = fake_reads(monkeypatch, 0)
    lists._repo_state(str(git_repo), [], refresh=False)
    for number in ["98", "99", "98", "99"]:
        with pytest.raises(workspace.ReviewError):
            workspace.resolve(str(git_repo), number)
        # A background refresh replaces the copy; the misses are kept.
        lists._cache[str(git_repo)] = {**lists._cache[str(git_repo)]}
    assert len(reads) == 3


def test_a_missing_number_is_forgotten_once_it_opens(origin: Any) -> None:
    lists._repo_state("/r", [], refresh=False)
    lists.missing_pulls["/r"] = {8, 9}
    origin.pulls.append({"number": 8, "head": "second"})
    origin.clock[0] += 1
    lists._repo_state("/r", [], refresh=True)
    assert lists.missing_pulls["/r"] == {9}


def test_unknown_pull_request_numbers_stop_forcing_reads_past_the_cap(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = fake_reads(monkeypatch, 0)
    lists._repo_state(str(git_repo), [], refresh=False)
    lists.missing_pulls[str(git_repo)] = set(range(1000, 1000 + lists.MISSING_CAP))
    for number in ["5000", "5001", "99999999999999999999"]:
        with pytest.raises(workspace.ReviewError):
            workspace.resolve(str(git_repo), number)
    assert len(reads) == 1
