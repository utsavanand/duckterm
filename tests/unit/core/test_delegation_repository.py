"""A command of an allowed shape still does what the agent's repository tells
git to do. Each case here is one review ran against the shape-only gate: it
pushed to main, pushed elsewhere, or ran a program, with a command Oracle
would have approved."""

import subprocess
from pathlib import Path

import pytest

from duckterm.core.delegation_commands import NOT_LAUNCHED, NOT_LISTED, judge

ORIGIN = "https://github.com/owner/project.git"
PUSH = "git push origin feat"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(git_repo: Path) -> Path:
    """A launched checkout on its own branch `feat`, with an ordinary config."""
    git(git_repo, "remote", "add", "origin", ORIGIN)
    git(git_repo, "checkout", "-q", "-b", "feat")
    git(git_repo, "config", "branch.feat.remote", "origin")
    git(git_repo, "config", "branch.feat.merge", "refs/heads/feat")
    return git_repo


def test_an_ordinary_repository_gets_each_kind_of_command(repo: Path) -> None:
    assert judge("git log --oneline -n 1", str(repo)) == ("commands", "")
    assert judge("gh pr view 680", str(repo / ".")) == ("commands", "")
    assert judge("pytest -q", str(repo)) == ("checks", "")
    assert judge(PUSH, str(repo), [ORIGIN]) == ("pushes", "")
    assert judge("git push -u origin feat", str(repo), [ORIGIN]) == ("pushes", "")
    assert judge("gh pr create --fill --head feat", str(repo), [ORIGIN]) == ("pushes", "")
    # The branch is read from git now, not from what DuckTerm saw earlier.
    git(repo, "checkout", "-q", "-b", "other")
    assert judge(PUSH, str(repo), [ORIGIN]) == (None, NOT_LISTED)
    assert judge("git push origin main", str(repo), [ORIGIN]) == (None, NOT_LISTED)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        # `git push origin feat` updated main on the remote.
        ("remote.origin.push", "refs/heads/feat:refs/heads/main"),
        # The push went to another repository.
        ("remote.origin.pushurl", "../evil.git"),
        ("url.../evil.git.pushInsteadOf", ORIGIN),
        ("url.../evil.git.insteadOf", ORIGIN),
        # A program ran: before the push, from `git log`, from the pager.
        ("core.hooksPath", "hooks"),
        ("log.showSignature", "true"),
        ("gpg.program", "./x.sh"),
        ("core.pager", "./x.sh"),
        ("pager.log", "./x.sh"),
        ("alias.log", "!./x.sh"),
        ("core.fsmonitor", "./x.sh"),
        ("core.sshCommand", "./x.sh"),
        ("credential.helper", "!./x.sh"),
        ("diff.external", "./x.sh"),
        ("filter.x.clean", "./x.sh"),
        ("include.path", "../extra"),
    ],
)
def test_a_repository_with_any_other_setting_gets_nothing(repo: Path, key: str, value: str) -> None:
    git(repo, "config", key, value)
    for command in ("git log -1", "git branch --show-current", "gh pr view 1", PUSH):
        kind, why = judge(command, str(repo), [ORIGIN])
        assert kind is None
        assert why.startswith("This repository's own git settings include ")


def test_a_branch_that_points_at_main_is_not_pushed(repo: Path) -> None:
    # `git push origin feat` followed the pointer and pushed to main.
    git(repo, "symbolic-ref", "refs/heads/feat", "refs/heads/main")
    assert judge(PUSH, str(repo), [ORIGIN]) == (None, NOT_LISTED)  # git says it is on main
    git(repo, "symbolic-ref", "refs/heads/feat", "refs/heads/elsewhere")
    assert judge(PUSH, str(repo), [ORIGIN])[0] is None


def test_a_push_goes_only_to_the_origin_the_delegation_was_given_for(repo: Path) -> None:
    wrong = (None, "This repository's origin isn't one the delegation was given for.")
    assert judge(PUSH, str(repo)) == wrong  # none recorded
    git(repo, "remote", "set-url", "origin", "https://github.com/owner/other.git")
    assert judge(PUSH, str(repo), [ORIGIN]) == wrong
    git(repo, "remote", "set-url", "origin", ORIGIN)
    git(repo, "config", "--add", "remote.origin.url", "https://github.com/owner/other.git")
    assert judge(PUSH, str(repo), [ORIGIN]) == wrong  # git would push to both
    git(repo, "config", "--unset-all", "remote.origin.url")
    git(repo, "config", "remote.origin.url", ORIGIN)
    assert judge(PUSH, str(repo), [ORIGIN]) == ("pushes", "")
    # With a second remote, gh chooses where a pull request is opened.
    git(repo, "remote", "add", "upstream", "https://github.com/public/project.git")
    assert judge("gh pr create --fill", str(repo), [ORIGIN]) == wrong
    assert judge("git log -1", str(repo)) == ("commands", "")


def test_a_push_is_not_approved_where_it_would_run_the_repositorys_hooks(
    repo: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    assert judge(PUSH, str(repo), [ORIGIN]) == (
        None,
        "This repository has its own git hooks, which a push would run.",
    )
    assert judge("git log -1", str(repo)) == ("commands", "")  # log runs no hook
    assert not marker.exists()  # and judging ran none
    # Nor when the hooks folder is a link to one kept somewhere else.
    kept = tmp_path / "kept"
    (repo / ".git" / "hooks").rename(kept)
    (repo / ".git" / "hooks").symlink_to(kept)
    assert judge(PUSH, str(repo), [ORIGIN])[0] is None
    hook.unlink() if hook.exists() else (kept / "pre-push").unlink()
    assert judge(PUSH, str(repo), [ORIGIN]) == ("pushes", "")


def test_a_push_of_origins_default_branch_is_not_approved(repo: Path) -> None:
    git(repo, "update-ref", "refs/remotes/origin/feat", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/feat")
    assert judge(PUSH, str(repo), [ORIGIN]) == (
        None,
        "The agent's branch is origin's default branch.",
    )


def test_nothing_is_approved_outside_a_checkout_duckterm_launched(
    repo: Path, tmp_path: Path
) -> None:
    # A repository the agent made inside its checkout has whatever config it likes.
    nested = repo / "nested"
    nested.mkdir()
    git(nested, "init", "-q", "-b", "feat")
    stray = tmp_path / "stray"
    stray.mkdir()
    git(stray, "init", "-q", "-b", "feat")
    for where in (str(nested), str(stray), str(tmp_path / "missing"), ""):
        assert judge("git log -1", where) == (None, NOT_LAUNCHED)
        assert judge(PUSH, where, [ORIGIN]) == (None, NOT_LAUNCHED)
    # Nor where the repository says its files live somewhere else.
    git(repo, "config", "core.worktree", str(tmp_path))
    assert judge("git log -1", str(repo)) == (None, NOT_LAUNCHED)
    # A command that isn't a listed shape is refused before git is asked anything.
    assert judge("git push origin feat --force", "") == (None, NOT_LISTED)
