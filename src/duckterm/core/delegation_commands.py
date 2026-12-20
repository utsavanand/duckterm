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
- "pushes": the session's own branch to origin, or a new pull request.
"""

from __future__ import annotations

import re
import shlex
import unicodedata
from collections.abc import Callable

Check = Callable[[str], bool]

# The agent's shell interprets the command, so nothing a shell acts on:
# outside quotes, inside double quotes, and across lines inside single ones.
_SHELL = re.compile(r"[;&|<>`$\n\r\\(){}*?!~#\[\]]")
_IN_DOUBLE_QUOTES = re.compile(r"[`$\\!\n\r]")
_PIECES = re.compile(r"\"([^\"]*)\"|'([^']*)'|([^\"']+)")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
_NUMBER = re.compile(r"[0-9]{1,6}")
_WORDS = re.compile(r"[A-Za-z0-9_ ,.:/()#-]{1,200}")
_DEFAULT_BRANCHES = {"main", "master", "trunk", "develop", "production", "prod", "release", "HEAD"}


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
    if argv[:1] and argv[0] in _PYTHON and argv[1:2] == ["-m"]:
        argv = argv[2:]
    elif argv[:1] and argv[0].startswith(".venv/bin/"):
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


def _push(argv: list[str], branch: str) -> bool:
    """The session's own branch to origin, or a pull request for it. `branch`
    is what DuckTerm last saw checked out there; without it nothing is pushed."""
    on_own_branch = (
        _ref(branch) and branch not in _DEFAULT_BRANCHES and not branch.startswith("release")
    )
    match argv:
        case ["git", "push", "origin", pushed] | [
            "git",
            "push",
            "-u" | "--set-upstream",
            "origin",
            pushed,
        ]:
            return on_own_branch and pushed == branch
        case ["gh", "pr", "create", *rest]:
            flags: dict[str, Check | None] = {
                "--fill": None,
                "--draft": None,
                "-d": None,
                "--title": _words,
                "-t": _words,
                "--body": _words,
                "-b": _words,
                "--base": _ref,
                "-B": _ref,
                "--head": lambda a: a == branch,
                "-H": lambda a: a == branch,
            }
            return on_own_branch and _args(rest, flags, None)
    return False


def classify(command: str, branch: str = "") -> str | None:
    """ "commands", "checks" or "pushes" for a command Oracle may approve when
    the owner gave that kind; None for everything else."""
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
    if _read(argv):
        return "commands"
    if _check(argv):
        return "checks"
    if _push(argv, branch):
        return "pushes"
    return None
