"""Which shell commands Oracle may approve under a delegation.

Every shape is listed here: the program, its subcommand, each flag and each
kind of argument. Anything else stays with the owner. The first version matched
commands with two regular expressions, and review found a dozen ways through
them (a refspec to main, `-f`, `--mirror`, `--fix`, `--junitxml=~/.zshrc`,
`gh pr create -F ~/.ssh/id_rsa`). A list of what is allowed can only be too
narrow; a pattern for what a command "looks like" was too wide.

Three kinds, each given separately by the owner:
- "commands": reads that run nothing from the repository.
- "checks": tests, linters and git commands that run the repository's own code
  or configuration (conftest.py, package.json scripts, diff drivers, fsmonitor).
  Approving one is letting the agent run code it may have just written.
- "pushes": the session's own branch to origin, or a new pull request. Oracle
  never approves these as commands: DuckTerm does them itself (see `push`).

The shape is half of it. The agent runs the approved command itself, in a
repository whose .git it can write, so git does what that repository's config,
refs and hooks say: review pushed to main with `git push origin feat` three
ways (remote.origin.push, a branch that is a symbolic ref to main, a pushurl)
and ran a program from `git log` (log.showSignature with gpg.program). `judge`
therefore also reads the repository as git will see it and approves nothing
where anything but ordinary settings are found.

Reading first still left a push to the agent: it could change a setting between
the read and the push, set GIT_CONFIG_* in its own environment, or edit the
owner's global config, which it can write as the same user. So a push is not
approved at all. `push` sends the commit from a repository DuckTerm makes for
it, with no config but its own, and the agent's command is refused with a note
saying what was pushed.
"""

from __future__ import annotations

import contextlib
import os
import pwd
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Callable, Collection, Mapping
from pathlib import Path

from duckterm.review import git as review_git

Check = Callable[[str], bool]

# The agent's shell interprets the command, so nothing a shell acts on:
# outside quotes, inside double quotes, and across lines inside single ones.
_SHELL = re.compile(r"[;&|<>`$\n\r\\(){}*?!~#\[\]]")
_IN_DOUBLE_QUOTES = re.compile(r"[`$\\!\n\r]")
_PIECES = re.compile(r"\"([^\"]*)\"|'([^']*)'|([^\"']+)")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
_NUMBER = re.compile(r"[0-9]{1,6}")
_WORDS = re.compile(r"[A-Za-z0-9_ ,.:/()#-]{1,200}")
_DEFAULT_BRANCHES = {
    "main",
    "master",
    "trunk",
    "develop",
    "production",
    "prod",
    "release",
    "gh-pages",
    "staging",
    "stable",
    "next",
    "HEAD",
}
# What a repository's own config may hold where Oracle approves a command:
# what `git init`, `clone`, `checkout -b` and `gh` write. Any other key in it
# (a push refspec, a pushurl, url rewriting, a hooks path, a pager, a signature
# program, an alias, a filter, an include) leaves the command with the owner.
# The owner's global and system config is theirs and is not judged.
_REPO_SETTINGS = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase"
    r"|precomposeunicode|symlinks|autocrlf)"
    r"|remote\.[A-Za-z0-9._-]+\.(url|fetch)"
    r"|branch\..+\.(remote|merge|gh-merge-base|vscode-merge-base)"
    r"|user\.(name|email)"
)
# Where a push may go. A folder on this machine is one the agent can write:
# review moved main there through a symbolic ref in the bare repository.
# Tests add file.
_PUSH_PROTOCOLS = ("https", "ssh")
_SCP_URL = re.compile(r"(?:[^@/:\s]+@)?[A-Za-z0-9][A-Za-z0-9.-]*:(?!:)")
_PROGRAM_FOLDERS = ("/usr/bin", "/opt/homebrew/bin", "/usr/local/bin")
NOT_LISTED = "Not a command Oracle can approve."
NOT_LAUNCHED = "Oracle approves commands only in a repository DuckTerm launched the agent in."


def _ref(arg: str) -> bool:
    """A branch, tag or commit name: no refspec, no option, no path tricks."""
    return bool(_REF.fullmatch(arg)) and ".." not in arg and not arg.startswith("refs/")


def _range(arg: str) -> bool:
    return all(_ref(part) for part in re.split(r"\.{2,3}", arg, maxsplit=1))


def _path(arg: str) -> bool:
    """A path inside the repository: relative, never upward, never an option."""
    return (
        bool(re.fullmatch(r"[A-Za-z0-9_.][A-Za-z0-9_./:\[\]-]*", arg))
        and not arg.startswith(("/", "-"))
        and ".." not in arg
    )


def _plain(command: str) -> bool:
    """Whether the shell would pass the command's words through untouched."""
    covered = 0
    for piece in _PIECES.finditer(command):
        double, single, bare = piece.groups()
        covered += len(piece.group(0))
        if (
            (double is not None and _IN_DOUBLE_QUOTES.search(double))
            or (single is not None and ("\n" in single or "\r" in single))
            or (bare is not None and _SHELL.search(bare))
        ):
            return False
    return covered == len(command)  # an unmatched quote is in no piece


def _args(argv: list[str], flags: dict[str, Check | None], positional: Check | None) -> bool:
    """Whether every argument is a listed flag (with a value of the listed kind
    when it takes one) or a positional of the allowed kind. `flags` maps a flag
    to None (no value) or a check for its value; "--flag=value" is accepted
    for long flags that take one."""
    i = 0
    while i < len(argv):
        arg = argv[i]
        name, _, attached = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        if name in flags:
            check = flags[name]
            if check is None:
                if attached:
                    return False
            elif attached:
                if not check(attached):
                    return False
            else:
                i += 1
                if i >= len(argv) or not check(argv[i]):
                    return False
        elif arg.startswith("-") or positional is None or not positional(arg):
            return False
        i += 1
    return True


def _words(arg: str) -> bool:
    return bool(_WORDS.fullmatch(arg))


def _number(arg: str) -> bool:
    return bool(_NUMBER.fullmatch(arg))


_GH_READ_FLAGS: dict[str, Check | None] = {
    "--json": _words,
    "--state": _words,
    "--limit": _number,
    "-L": _number,
    "--author": _words,
    "--label": _words,
    "--base": _ref,
    "--head": _ref,
    "--comments": None,
    "-c": None,
    "--name-only": None,
    "--required": None,
    "--log": None,
    "--log-failed": None,
    "--job": _number,
}
_PYTEST_FLAGS: dict[str, Check | None] = {
    "-q": None,
    "-x": None,
    "-v": None,
    "-vv": None,
    "-s": None,
    "--lf": None,
    "--ff": None,
    "-k": lambda a: bool(re.fullmatch(r"[A-Za-z0-9_ ()]{1,200}", a)),
    "-m": lambda a: bool(re.fullmatch(r"[A-Za-z0-9_ ()]{1,200}", a)),
    "--maxfail": _number,
    "--tb": lambda a: a in {"short", "long", "line", "no", "auto"},
}
_PYTHON = {"python", "python3", ".venv/bin/python", ".venv/bin/python3"}
_PYTHON_TOOLS = {"pytest", "ruff", "mypy", "black"}


def _read(argv: list[str]) -> bool:
    match argv:
        case ["git", "log", *rest]:
            rest = [a for a in rest if not re.fullmatch(r"-[0-9]{1,4}", a)]
            return _args(
                rest,
                {"--oneline": None, "--no-decorate": None, "--decorate": None, "-n": _number},
                _range,
            )
        case ["git", "rev-parse", *rest]:
            return _args(
                rest,
                dict.fromkeys(["--short", "--abbrev-ref", "--show-toplevel", "--verify"]),
                _ref,
            )
        case ["git", "branch", *rest]:
            return _args(rest, dict.fromkeys(["--show-current", "-a", "-r", "--list"]), None)
        case ["git", "remote", "-v"]:
            return True
        case ["gh", "pr" | "issue" | "run", "view" | "list" | "checks" | "status" | "diff", *rest]:
            return _args(rest, _GH_READ_FLAGS, lambda a: _number(a) or _ref(a))
    return False


def _check(argv: list[str]) -> bool:
    # Only the Python tools have these spellings: `python -m git` imports a
    # git.py from the repository, and .venv/bin/git is whatever was put there.
    if argv[0] in _PYTHON and argv[1:2] == ["-m"] and argv[2:3] and argv[2] in _PYTHON_TOOLS:
        argv = argv[2:]
    elif argv[0].removeprefix(".venv/bin/") in _PYTHON_TOOLS:
        argv = [argv[0].removeprefix(".venv/bin/"), *argv[1:]]
    match argv:
        case ["git", "status", *rest]:
            return _args(
                rest, dict.fromkeys(["-s", "--short", "-b", "--branch", "--porcelain"]), None
            )
        case ["git", "diff" | "show", *rest]:
            at = rest.index("--") if "--" in rest else len(rest)
            flags = dict.fromkeys(
                ["--stat", "--name-only", "--name-status", "--cached", "--staged"]
            )
            return _args(rest[:at], flags, _range) and all(_path(p) for p in rest[at + 1 :])
        case ["pytest", *rest]:
            return _args(rest, _PYTEST_FLAGS, _path)
        case ["ruff", "check", *rest] | ["mypy", *rest] | ["black", "--check", *rest]:
            return _args(rest, {}, _path)
        case ["npm", "test"] | ["npm", "run", "test" | "lint" | "typecheck"]:
            return True
        case ["npm", "test", "--", *rest] | [
            "npm",
            "run",
            "test" | "lint" | "typecheck",
            "--",
            *rest,
        ]:
            return _args(rest, {}, _path)
        case ["npx", "vitest", "run", *rest] | ["npx", "eslint", *rest]:
            return _args(rest, {}, _path)
        case ["npx", "tsc", "--noEmit", *rest]:
            return _args(rest, {"-p": _path, "--project": _path}, None)
    return False


def _push(argv: list[str], branch: str | None) -> bool:
    """The agent's own branch to origin, or a pull request for it. `branch` is
    the one checked out where the command runs; "" (unknown) pushes nothing,
    and None asks only whether the command has a push's shape."""
    own = branch is None or (
        _ref(branch)
        and branch not in _DEFAULT_BRANCHES
        and not branch.startswith(("release", "hotfix"))
    )
    match argv:
        case ["git", "push", "origin", pushed] | [
            "git",
            "push",
            "-u" | "--set-upstream",
            "origin",
            pushed,
        ]:
            return own and (branch is None or pushed == branch)
        case ["gh", "pr", "create", *rest]:
            # No --fill: DuckTerm opens the pull request from outside the
            # repository (see push), where there are no commits to fill from.
            flags: dict[str, Check | None] = {
                "--draft": None,
                "-d": None,
                "--title": _words,
                "-t": _words,
                "--body": _words,
                "-b": _words,
                "--base": _ref,
                "-B": _ref,
                "--head": lambda a: branch is None or a == branch,
                "-H": lambda a: branch is None or a == branch,
            }
            said = _pull_request(rest)
            return own and _args(rest, flags, None) and bool(said["title"] and said["body"])
    return False


def _pull_request(rest: list[str]) -> dict[str, str]:
    """What a `gh pr create` whose arguments passed _args asks for."""
    names = {"-t": "title", "-b": "body", "-B": "base", "-H": "head", "-d": "draft"}
    said = {"title": "", "body": "", "base": "", "head": "", "draft": ""}
    words = iter(rest)
    for word in words:
        flag, _, attached = word.partition("=") if word.startswith("--") else (word, "", "")
        name = names.get(flag, flag.removeprefix("--"))
        if name == "draft":
            said["draft"] = "yes"
        elif name in said:
            said[name] = attached or next(words, "")
    return said


def remote(url: str) -> bool:
    """Whether an origin address is one a push may go to: https or ssh, never
    a folder on this machine and never one that reads as an option."""
    if url.startswith("-"):
        return False
    if "://" in url:
        return url.split("://", 1)[0] in _PUSH_PROTOCOLS
    if _SCP_URL.match(url):
        return "ssh" in _PUSH_PROTOCOLS
    return url.startswith("/") and "file" in _PUSH_PROTOCOLS


def _argv(command: str) -> list[str] | None:
    """The command's words, or None when a shell would do more than pass them on."""
    command = command.strip()
    # Lookalike or invisible characters are not a command anyone typed.
    if unicodedata.normalize("NFKC", command) != command or not command.isascii():
        return None
    if not _plain(command):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv or any(not a or not a.isprintable() for a in argv):
        return None
    return argv


def classify(command: str, branch: str | None = "") -> str | None:
    """ "commands", "checks" or "pushes" for a command of a listed shape; None
    for everything else. The shape alone: `judge` decides what is approved.
    With `branch` None a push of any branch counts as a push."""
    argv = _argv(command)
    if argv is None:
        return None
    if _read(argv):
        return "commands"
    if _check(argv):
        return "checks"
    if _push(argv, branch):
        return "pushes"
    return None


def _ask(cwd: str, *args: str) -> str | None:
    try:
        return review_git.run(cwd, *args).strip()
    except review_git.ReviewGitError:
        return None


def _within(path: Path, folders: Collection[Path]) -> bool:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return True
    return any(resolved.is_relative_to(f) for f in folders)


def judge(
    command: str, cwd: str, origins: Mapping[str, str] | None = None
) -> tuple[str | None, str]:
    """(kind, "") for a command Oracle may approve in the folder it will run in,
    or (None, why). Reads the repository with review's git, which runs none of
    its programs and only in a checkout DuckTerm launched, so a nested or
    planted repository is refused. `origins` is each repository's origin
    address as recorded when the owner gave the delegation, by its common git
    folder: one repository's origin is not another's to push to. Runs git:
    call it off the event loop, and as late as possible, since the agent can
    change the repository after."""
    argv = _argv(command)
    if argv is None:
        return None, NOT_LISTED
    kind = "commands" if _read(argv) else "checks" if _check(argv) else None
    pushing = kind is None and _push(argv, None)
    if kind is None and not pushing:
        return None, NOT_LISTED
    if not cwd:
        return None, NOT_LAUNCHED
    try:
        pinned = review_git.scope(cwd)
        listed = review_git.run(cwd, "config", "--show-scope", "--show-origin", "-z", "--list")
    except review_git.ReviewGitError:
        return None, NOT_LAUNCHED
    top, common = Path(pinned["GIT_WORK_TREE"]), Path(pinned["GIT_COMMON_DIR"])
    fields = listed.split("\0")
    urls: list[str] = []
    hooks, owners_hooks = common / "hooks", False
    for scope, origin, entry in zip(fields[::3], fields[1::3], fields[2::3], strict=False):
        key, _, value = entry.partition("\n")
        if scope == "command":  # review's own overrides
            continue
        if scope in ("local", "worktree"):
            if not _REPO_SETTINGS.fullmatch(key):
                shown = "".join(c for c in key[:60] if c.isprintable())
                return None, f"This repository's own git settings include {shown}."
        elif _within(Path(origin.removeprefix("file:")), (top, common)):
            # The owner's config includes a file the agent can write.
            return None, "The git settings here include a file inside the repository."
        elif key == "core.hookspath":
            # The owner's own hooks folder, unless it is one inside the repository.
            hooks = top / Path(value).expanduser()
            owners_hooks = not _within(hooks, (top, common))
        if key.startswith("remote.") and key.endswith(".url"):
            urls.append(value if key == "remote.origin.url" else "")
    if not pushing:
        return kind, ""
    # git follows a branch that is a pointer to another one and pushes there,
    # so the branch is the one HEAD ends at, which symbolic-ref follows to.
    head = _ask(cwd, "symbolic-ref", "-q", "HEAD") or ""
    branch = head.removeprefix("refs/heads/") if head.startswith("refs/heads/") else ""
    if not _push(argv, branch) or _ask(cwd, "symbolic-ref", "-q", head) is not None:
        return None, NOT_LISTED
    if _ask(cwd, "symbolic-ref", "-q", "refs/remotes/origin/HEAD") == (
        f"refs/remotes/origin/{branch}"
    ):
        return None, "The agent's branch is origin's default branch."
    # Two addresses for origin means a push goes to both, and with a second
    # remote gh chooses which repository a pull request is opened against.
    if len(urls) != 1 or urls[0] != (origins or {}).get(str(common)):
        return None, "This repository's origin isn't the one the delegation was given for."
    if not remote(urls[0]):
        return None, "Oracle pushes only to an https or ssh origin."
    try:
        hooked = not owners_hooks and any(not f.name.endswith(".sample") for f in hooks.iterdir())
    except OSError:
        hooked = False
    if hooked:
        return None, "This repository has its own git hooks, which a push would run."
    return "pushes", ""


def _program(name: str) -> str | None:
    """git or gh from a fixed folder, never from a PATH an agent may have set
    (the server can have been restarted from an agent's shell)."""
    return next(
        (
            f"{folder}/{name}"
            for folder in _PROGRAM_FOLDERS
            if os.access(f"{folder}/{name}", os.X_OK)
        ),
        None,
    )


def _own_env() -> dict[str, str]:
    """An environment with nothing of the agent's, the owner's git config or
    the system's in it. HOME stays the owner's: gh and ssh keep their sign-ins
    there."""
    env = {
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": pwd.getpwuid(os.getuid()).pw_dir,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GH_PROMPT_DISABLED": "1",
    }
    if os.environ.get("SSH_AUTH_SOCK"):
        env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    return env


def _own_git(scratch: str, objects: Path | None, *args: str) -> subprocess.CompletedProcess[str]:
    """git in a repository DuckTerm made, reading the agent's commits through
    an alternate. The only config is what is set here."""
    git, gh = _program("git"), _program("gh")
    if git is None:
        raise OSError("git isn't installed where DuckTerm looks for it")
    # With no global config there is no credential helper, so the two that
    # hold a GitHub sign-in on a Mac are named here.
    helpers = ([f"!{gh} auth git-credential"] if gh else []) + (
        ["osxkeychain"] if sys.platform == "darwin" else []
    )
    pairs = [
        ("core.hooksPath", os.devnull),
        ("push.default", "nothing"),
        ("gc.auto", "0"),
        *(("credential.helper", helper) for helper in helpers),
    ]
    env = _own_env() | {"GIT_DIR": scratch, "GIT_ALLOW_PROTOCOL": ":".join(_PUSH_PROTOCOLS)}
    if objects is not None:
        env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects)
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for i, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return subprocess.run(
        [git, *args], cwd=scratch, env=env, capture_output=True, text=True, timeout=120
    )


def _said(result: subprocess.CompletedProcess[str]) -> str:
    lines = (result.stderr or result.stdout).strip().splitlines()
    return "".join(c for c in (lines[-1] if lines else "no output")[:200] if c.isprintable())


def push(command: str, cwd: str, origins: Mapping[str, str] | None = None) -> tuple[bool, str]:
    """Do the push or open the pull request a command asks for, as DuckTerm,
    and say what was done; or (False, why) with nothing done. The agent's
    command is never run: what goes is the commit its branch is at, to that
    branch on the origin recorded when the delegation was given, through a
    repository made here that has none of the agent's settings or hooks.
    Reaches the network: call it off the event loop."""
    kind, why = judge(command, cwd, origins)
    argv = _argv(command)
    if kind != "pushes" or argv is None:
        return False, why or NOT_LISTED
    head = _ask(cwd, "symbolic-ref", "-q", "HEAD") or ""
    branch = head.removeprefix("refs/heads/")
    url = _ask(cwd, "config", "--get", "remote.origin.url") or ""
    try:
        common = review_git.scope(cwd)["GIT_COMMON_DIR"]
    except review_git.ReviewGitError:
        return False, NOT_LAUNCHED
    sha = _ask(cwd, "rev-parse", "--verify", "--end-of-options", f"{head}^{{commit}}") or ""
    # Read again after judge: each is checked here on its own.
    if not (
        _push(argv, branch)
        and url == (origins or {}).get(common)
        and remote(url)
        and re.fullmatch(r"[0-9a-f]{40,64}", sha)
    ):
        return False, NOT_LISTED
    try:
        with tempfile.TemporaryDirectory(prefix="duckterm-push-") as scratch:
            if _own_git(scratch, None, "init", "--quiet", "--bare", scratch).returncode:
                return False, "DuckTerm couldn't make a repository to push from."
            # Origin itself says which branch is its default; the copy in the
            # agent's repository (refs/remotes/origin/HEAD) is the agent's to write.
            asked = _own_git(scratch, None, "ls-remote", "--symref", "--", url, "HEAD")
            default = re.match(r"ref: refs/heads/(\S+)\tHEAD", asked.stdout)
            if asked.returncode or default is None:
                return False, f"Origin didn't say which branch is its default: {_said(asked)}"
            if default.group(1) == branch:
                return False, "The agent's branch is origin's default branch."
            if argv[0] == "gh":
                return _open_pull_request(argv[3:], url, branch, scratch)
            sent = _own_git(
                scratch, Path(common) / "objects", "push", "--", url, f"{sha}:refs/heads/{branch}"
            )
    except (OSError, subprocess.TimeoutExpired, review_git.ReviewGitError) as exc:
        return False, f"The push didn't go through: {exc}"
    if sent.returncode:
        return False, f"The push didn't go through: {_said(sent)}"
    # So the agent's `git status` agrees with origin; nothing depends on it.
    with contextlib.suppress(review_git.ReviewGitError):
        review_git.run(cwd, "update-ref", f"refs/remotes/origin/{branch}", sha)
    return True, f"DuckTerm pushed {sha[:9]} to {branch} on {url}."


def _open_pull_request(rest: list[str], url: str, branch: str, scratch: str) -> tuple[bool, str]:
    gh, slug = _program("gh"), review_git.slug_from_url(url)
    if gh is None or slug is None:
        return False, "Oracle opens pull requests only on GitHub, with gh installed."
    said = _pull_request(rest)
    args = ["--repo", slug, "--head", branch, "--title", said["title"], "--body", said["body"]]
    if said["base"]:
        args += ["--base", said["base"]]
    if said["draft"]:
        args.append("--draft")
    # Run where there is no repository, so gh reads nothing of the agent's.
    made = subprocess.run(
        [gh, "pr", "create", *args],
        cwd=scratch,
        env=_own_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if made.returncode:
        return False, f"The pull request wasn't opened: {_said(made)}"
    return True, f"DuckTerm opened the pull request: {_said(made)}"
