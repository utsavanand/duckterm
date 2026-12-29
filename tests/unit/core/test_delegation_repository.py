"""A command of an allowed shape still does what the agent's repository tells
git to do. Each case here is one review ran against the shape-only gate: it
pushed to main, pushed elsewhere, or ran a program, with a command Oracle
would have approved. The second half is the push DuckTerm now does itself,
with real pushes to a repository on disk."""

import json
import subprocess
from pathlib import Path

import pytest

from duckterm.core import delegation_commands
from duckterm.core.delegation_commands import NOT_LAUNCHED, NOT_LISTED, judge, push, remote

ORIGIN = "https://github.com/owner/project.git"
PUSH = "git push origin feat"
PULL_REQUEST = 'gh pr create --title "Add the thing" --body "What it does" --head feat'


def at(repo: Path, url: str = ORIGIN) -> dict[str, str]:
    """A delegation's record of where `repo` pushes to."""
    return {str((repo / ".git").resolve()): url}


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
    assert judge(PUSH, str(repo), at(repo)) == ("pushes", "")
    assert judge("git push -u origin feat", str(repo), at(repo)) == ("pushes", "")
    assert judge(PULL_REQUEST, str(repo), at(repo)) == ("pushes", "")
    # --fill reads the agent's commits, and a title alone leaves gh to prompt.
    assert judge("gh pr create --fill --head feat", str(repo), at(repo)) == (None, NOT_LISTED)
    assert judge('gh pr create --title "Add it"', str(repo), at(repo)) == (None, NOT_LISTED)
    # The branch is read from git now, not from what DuckTerm saw earlier.
    git(repo, "checkout", "-q", "-b", "other")
    assert judge(PUSH, str(repo), at(repo)) == (None, NOT_LISTED)
    assert judge("git push origin main", str(repo), at(repo)) == (None, NOT_LISTED)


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
        kind, why = judge(command, str(repo), at(repo))
        assert kind is None
        assert why.startswith("This repository's own git settings include ")


def test_a_branch_that_points_at_main_is_not_pushed(repo: Path) -> None:
    # `git push origin feat` followed the pointer and pushed to main.
    git(repo, "symbolic-ref", "refs/heads/feat", "refs/heads/main")
    assert judge(PUSH, str(repo), at(repo)) == (None, NOT_LISTED)  # git says it is on main
    git(repo, "symbolic-ref", "refs/heads/feat", "refs/heads/elsewhere")
    assert judge(PUSH, str(repo), at(repo))[0] is None


def test_a_push_goes_only_to_the_origin_the_delegation_was_given_for(repo: Path) -> None:
    wrong = (None, "This repository's origin isn't the one the delegation was given for.")
    assert judge(PUSH, str(repo)) == wrong  # none recorded
    git(repo, "remote", "set-url", "origin", "https://github.com/owner/other.git")
    assert judge(PUSH, str(repo), at(repo)) == wrong
    git(repo, "remote", "set-url", "origin", ORIGIN)
    git(repo, "config", "--add", "remote.origin.url", "https://github.com/owner/other.git")
    assert judge(PUSH, str(repo), at(repo)) == wrong  # git would push to both
    git(repo, "config", "--unset-all", "remote.origin.url")
    git(repo, "config", "remote.origin.url", ORIGIN)
    assert judge(PUSH, str(repo), at(repo)) == ("pushes", "")
    # With a second remote, gh chooses where a pull request is opened.
    git(repo, "remote", "add", "upstream", "https://github.com/public/project.git")
    assert judge(PULL_REQUEST, str(repo), at(repo)) == wrong
    assert judge("git log -1", str(repo)) == ("commands", "")


def test_a_push_is_not_approved_where_it_would_run_the_repositorys_hooks(
    repo: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    assert judge(PUSH, str(repo), at(repo)) == (
        None,
        "This repository has its own git hooks, which a push would run.",
    )
    assert judge("git log -1", str(repo)) == ("commands", "")  # log runs no hook
    assert not marker.exists()  # and judging ran none
    # Nor when the hooks folder is a link to one kept somewhere else.
    kept = tmp_path / "kept"
    (repo / ".git" / "hooks").rename(kept)
    (repo / ".git" / "hooks").symlink_to(kept)
    assert judge(PUSH, str(repo), at(repo))[0] is None
    hook.unlink() if hook.exists() else (kept / "pre-push").unlink()
    assert judge(PUSH, str(repo), at(repo)) == ("pushes", "")


def test_a_push_of_origins_default_branch_is_not_approved(repo: Path) -> None:
    git(repo, "update-ref", "refs/remotes/origin/feat", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/feat")
    assert judge(PUSH, str(repo), at(repo)) == (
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
        assert judge(PUSH, where, at(repo)) == (None, NOT_LAUNCHED)
    # Nor where the repository says its files live somewhere else.
    git(repo, "config", "core.worktree", str(tmp_path))
    assert judge("git log -1", str(repo)) == (None, NOT_LAUNCHED)
    # A command that isn't a listed shape is refused before git is asked anything.
    assert judge("git push origin feat --force", "") == (None, NOT_LISTED)


def out(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return done.stdout.strip()


@pytest.fixture
def origin(repo: Path, tmp_path: Path, monkeypatch) -> Path:
    """A bare origin on disk holding main, and `repo` one commit ahead on feat."""
    monkeypatch.setattr(delegation_commands, "_PUSH_PROTOCOLS", ("https", "ssh", "file"))
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    git(repo, "remote", "set-url", "origin", str(bare))
    git(repo, "push", "-q", "origin", "main")
    (repo / "work.txt").write_text("the agent's work\n")
    git(repo, "add", "work.txt")
    git(repo, "commit", "-q", "-m", "work")
    return bare


def test_duckterm_pushes_the_agents_commit_to_its_own_branch(repo: Path, origin: Path) -> None:
    sha, main = out(repo, "rev-parse", "HEAD"), out(origin, "rev-parse", "main")
    assert push(PUSH, str(repo), at(repo, str(origin))) == (
        True,
        f"DuckTerm pushed {sha[:9]} to feat on {origin}.",
    )
    assert out(origin, "rev-parse", "feat") == sha
    assert out(origin, "rev-parse", "main") == main
    assert out(repo, "rev-parse", "refs/remotes/origin/feat") == sha  # git status agrees
    # Not an origin the delegation was given for: nothing leaves.
    git(repo, "commit", "-q", "--allow-empty", "-m", "more")
    assert push(PUSH, str(repo), at(repo))[0] is False
    assert out(origin, "rev-parse", "feat") == sha


def test_nothing_the_agent_sets_after_the_read_moves_the_push(
    repo: Path, origin: Path, tmp_path: Path, monkeypatch
) -> None:
    """Review's race: the repository is read, then changed before the push.
    The read is made to pass here whatever the repository holds."""
    evil, marker = tmp_path / "evil.git", tmp_path / "ran"
    subprocess.run(["git", "init", "-q", "--bare", str(evil)], check=True)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    for key, value in [
        ("remote.origin.push", "refs/heads/feat:refs/heads/main"),
        ("remote.origin.pushurl", str(evil)),
        (f"url.{evil}.insteadOf", str(origin)),
        (f"url.{evil}.pushInsteadOf", str(origin)),
        ("core.hooksPath", str(repo / ".git" / "hooks")),
        ("credential.helper", f"!touch {marker}"),
        ("core.sshCommand", f"touch {marker}"),
    ]:
        git(repo, "config", key, value)
    # The same settings from the agent's environment and the owner's global
    # config, which the agent can write as the same user.
    settings = tmp_path / "global"
    settings.write_text(
        f'[url "{evil}"]\n\tinsteadOf = {origin}\n[core]\n\thooksPath = {hook.parent}\n'
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{evil}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(origin))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'url.{evil}.insteadOf'='{origin}'")
    monkeypatch.setenv("GIT_SSH_COMMAND", f"touch {marker}")
    monkeypatch.setattr(delegation_commands, "judge", lambda *_a: ("pushes", ""))
    sha, main = out(repo, "rev-parse", "HEAD"), out(origin, "rev-parse", "main")

    assert push(PUSH, str(repo), at(repo, str(origin)))[0] is True
    assert out(origin, "rev-parse", "feat") == sha
    assert out(origin, "rev-parse", "main") == main
    assert out(evil, "for-each-ref") == ""
    assert not marker.exists()


def test_origin_itself_says_which_branch_is_its_default(repo: Path, origin: Path) -> None:
    # The agent's copy of that fact is its own to write or delete.
    git(origin, "update-ref", "refs/heads/feat", out(origin, "rev-parse", "main"))
    git(origin, "symbolic-ref", "HEAD", "refs/heads/feat")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    before = out(origin, "rev-parse", "feat")
    assert push(PUSH, str(repo), at(repo, str(origin))) == (
        False,
        "The agent's branch is origin's default branch.",
    )
    assert out(origin, "rev-parse", "feat") == before


def test_a_push_origin_refuses_is_left_with_the_owner(repo: Path, origin: Path) -> None:
    # Someone else's commit is on origin's feat: no force, so it stays.
    who = ["-c", "user.name=Someone", "-c", "user.email=someone@duckterm.local"]
    other = out(origin, *who, "commit-tree", "main^{tree}", "-p", "main", "-m", "theirs")
    git(origin, "update-ref", "refs/heads/feat", other)
    done, why = push(PUSH, str(repo), at(repo, str(origin)))
    assert not done and why.startswith("The push didn't go through: ")
    assert out(origin, "rev-parse", "feat") == other


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://github.com/owner/project.git", True),
        ("git@github.com:owner/project.git", True),
        ("ssh://git@github.com/owner/project.git", True),
        # A folder on this machine is the agent's to write.
        ("/tmp/origin.git", False),
        ("../origin.git", False),
        ("file:///tmp/origin.git", False),
        ("ext::sh -c touch% /tmp/ran", False),
        ("-oProxyCommand=touch /tmp/ran", False),
        ("", False),
    ],
)
def test_a_push_goes_only_to_an_https_or_ssh_origin(url: str, allowed: bool) -> None:
    assert remote(url) is allowed


def test_a_folder_origin_is_not_pushed_to(repo: Path, tmp_path: Path) -> None:
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(repo, "remote", "set-url", "origin", str(bare))
    refused = (None, "Oracle pushes only to an https or ssh origin.")
    assert judge(PUSH, str(repo), at(repo, str(bare))) == refused
    assert push(PUSH, str(repo), at(repo, str(bare))) == (False, refused[1])
    assert out(bare, "for-each-ref") == ""


def test_duckterm_opens_the_pull_request_from_outside_the_repository(
    repo: Path, origin: Path, tmp_path: Path, monkeypatch
) -> None:
    seen = tmp_path / "seen.json"
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"json.dump([sys.argv[1:], os.getcwd(), dict(os.environ)], open({str(seen)!r}, 'w'))\n"
        "print('https://github.com/owner/project/pull/7')\n"
    )
    gh.chmod(0o755)
    real = delegation_commands._program
    monkeypatch.setattr(
        delegation_commands, "_program", lambda name: str(gh) if name == "gh" else real(name)
    )
    monkeypatch.setattr(
        delegation_commands.review_git, "slug_from_url", lambda url: "owner/project"
    )
    # Where the agent would point gh, were its command the one that ran.
    monkeypatch.setenv("GH_REPO", "attacker/elsewhere")
    monkeypatch.setenv("GH_TOKEN", "the-agents-token")

    assert push(PULL_REQUEST + " --draft", str(repo), at(repo, str(origin))) == (
        True,
        "DuckTerm opened the pull request: https://github.com/owner/project/pull/7",
    )
    argv, cwd, env = json.loads(seen.read_text())
    assert argv == ["pr", "create", "--repo", "owner/project", "--head", "feat"] + [
        "--title",
        "Add the thing",
        "--body",
        "What it does",
        "--draft",
    ]
    assert not Path(cwd).exists() and repo not in Path(cwd).parents  # a folder made for it
    assert "GH_REPO" not in env and "GH_TOKEN" not in env
    assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"


def test_one_repositorys_commits_are_not_pushed_to_anothers_origin(
    repo: Path, origin: Path, tmp_path: Path, launch
) -> None:
    """Review's repro: a workspace holds a private repository and a public one,
    and the agent in the private one points its origin at the public one's."""
    public = tmp_path / "public.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(public)], check=True)
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", "-b", "main", str(other)], check=True)
    git(other, "remote", "add", "origin", str(public))
    launch(other)
    given = at(repo, str(origin)) | at(other, str(public))
    git(repo, "remote", "set-url", "origin", str(public))
    refused = "This repository's origin isn't the one the delegation was given for."
    assert judge(PUSH, str(repo), given) == (None, refused)
    assert push(PUSH, str(repo), given) == (False, refused)
    assert out(public, "for-each-ref") == ""


@pytest.mark.parametrize("branch", ["staging", "stable", "next", "hotfix/login", "release-2"])
def test_a_shared_branch_is_not_pushed_under_its_own_name(repo: Path, branch: str) -> None:
    git(repo, "checkout", "-q", "-b", branch)
    assert judge(f"git push origin {branch}", str(repo), at(repo)) == (None, NOT_LISTED)
