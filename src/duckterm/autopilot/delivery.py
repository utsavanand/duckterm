"""After a run's flow ships and its pull request is open: wait for CI, send a
failure back to a fix step, decide from the merge policy whether a person
approves, and merge. This runs on the DuckTerm server, which holds the GitHub
token; sandboxes never do.

The merge policy is the kit's scripts/policy.py, run here rather than in a
sandbox because its inputs include the autopilot's path rules, which live in
DuckTerm. Every merge asks the owner unless auto-approve is on, and even
then only a low-risk one merges alone (owner, 2026-11-30).
"""

import fnmatch
import json
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

from duckterm.autopilot import catalog, github_push

CI_TIMEOUT = 60 * 60
CI_POLL = 30
# A repository with no CI reports nothing at all; workflows can take this long
# to register their first check run.
NO_CI_GRACE = 3 * 60
FIX_CI_MAX = 3


def wait_ci(
    repo: str,
    head: str,
    token: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
    stop: Callable[[], bool] = lambda: False,
    seen: Callable[[list[dict[str, str]]], None] | None = None,
) -> tuple[str, str]:
    """("pass" | "fail" | "timeout" | "none" | "stopped", log) for CI on
    `head`. `stop` is asked before each look; a cancelled run stops waiting.
    `seen` gets the checks at each look (github_push.checks)."""
    started = now()
    while True:
        if stop():
            return "stopped", ""
        result, log = github_push.checks(repo, head, token, seen)
        if result in ("pass", "fail"):
            return result, log
        waited = now() - started
        if result == "none" and waited >= NO_CI_GRACE:
            return "none", ""
        if waited >= CI_TIMEOUT:
            return "timeout", ""
        sleep(CI_POLL)


def path_hits(files: list[str], patterns: list[str]) -> list[dict[str, str]]:
    """Each changed file one of the autopilot's path rules names."""
    return [
        {"field": "path", "path": f}
        for f in files
        if any(fnmatch.fnmatchcase(f, pattern) for pattern in patterns)
    ]


# Auto-merge is for low-risk changes only, and what is low risk is decided
# here on the final diff, never by a model alone (owner, 2026-11-28). A file
# whose name or folder matches one of these is never low risk.
RISKY_NAMES = {
    "security": ("*auth*", "*secret*", "*credential*", "*token*", "*password*",
                 "*permission*", "*.pem", "*.key"),
    "schema": ("*.sql", "*schema*", "*migration*"),
    "release": ("*updater*", "*release*"),
    "dependencies": ("package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                     "requirements*.txt", "pyproject.toml", "poetry.lock", "uv.lock", "Pipfile*",
                     "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "Gemfile*", "*.gradle*",
                     "pom.xml", "setup.py", "Package.swift", "Package.resolved", "*.csproj",
                     "composer.json", "composer.lock", "bun.lockb", "bun.lock", ".gitmodules"),
    "CI or test config": ("conftest.py", "Makefile", "*.mk", "tox.ini", "noxfile.py",
                          "pytest.ini", "setup.cfg", "jest.config*", "vitest.config*",
                          "playwright.config*", ".gitlab-ci.yml", "Dockerfile*",
                          ".pre-commit-config.yaml", ".travis.yml", "Jenkinsfile",
                          "azure-pipelines.yml"),
}  # fmt: skip
RISKY_DIRS = {
    "security": ("auth", "security"),
    "schema": ("migrations", "migrate"),
    "CI or test config": (".github", ".circleci", ".buildkite"),
}
LOW_RISK_FILES = 5
LOW_RISK_LINES = 200


def risky_area(path: str) -> str | None:
    """The area that makes a changed file never low risk, or None."""
    parts = path.lower().split("/")
    for area, names in RISKY_NAMES.items():
        if any(fnmatch.fnmatchcase(parts[-1], n.lower()) for n in names):
            return area
    for area, dirs in RISKY_DIRS.items():
        if any(d in parts[:-1] for d in dirs):
            return area
    return None


def _routine(c: dict[str, Any] | None) -> bool:
    if not isinstance(c, dict):
        return False
    security = c.get("security") or {}
    return (
        security.get("level") == "none"
        and not security.get("areas")
        and c.get("data") == "none"
        and c.get("ai") == "deterministic"
        and (c.get("regression") or {}).get("level") == "none"
        and c.get("size") in ("small", "medium")
        and c.get("user_visible") is False
    )


def not_low_risk(
    files: list[dict[str, Any]],
    ci: str,
    ci_all_success: bool,
    ci_fixes: int,
    spec_class: dict[str, Any] | None,
    diff_class: dict[str, Any] | None,
    test_command: str,
) -> list[str]:
    """Why a merge is not low risk, read from the final diff, CI and the
    autopilot's settings on the host; empty when it is. `files` are the
    diff's {path, added, removed, submodule}. The owner's path rules are the
    merge policy's, which names each match."""
    reasons = []
    for f in files:
        # a submodule bump pulls in another repository's code unreviewed
        area = "dependencies" if f.get("submodule") else risky_area(str(f["path"]))
        if area:
            reasons.append(f"changes {area}: {f['path']}")
    lines = sum(int(f.get("added") or 0) + int(f.get("removed") or 0) for f in files)
    if len(files) > LOW_RISK_FILES or lines > LOW_RISK_LINES or any(f.get("binary") for f in files):
        reasons.append(
            f"larger than {LOW_RISK_FILES} files and {LOW_RISK_LINES} lines ({len(files)} files, "
            f"{lines} lines)"
        )
    if ci != "pass" or not ci_all_success:
        reasons.append("CI did not run" if ci == "none" else "not every CI check succeeded")
    if ci_fixes:
        reasons.append("a CI fix changed the code after the review")
    if not test_command:
        reasons.append("tests did not run (no test command)")
    if not (_routine(spec_class) and _routine(diff_class)):
        reasons.append("the spec or the review did not classify it as routine")
    return list(dict.fromkeys(reasons))


def merge_policy(
    spec_class: dict[str, Any] | None,
    diff_class: dict[str, Any] | None,
    hits: list[dict[str, str]],
    spec_gated: bool,
) -> list[str]:
    """Why a person must approve this merge; empty when the policy would merge
    alone. Unreadable output from the script counts as a reason."""
    script = catalog.KITS / "autopilot" / "scripts" / "policy.py"
    body = {
        "spec_class": spec_class,
        "diff_class": diff_class,
        "path_hits": hits,
        "spec_gated": spec_gated,
    }
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(script), "merge"],
            input=json.dumps(body),
            capture_output=True,
            text=True,
            timeout=60,
        )
        reasons = json.loads(done.stdout.splitlines()[-1])["outputs"]["reasons"]
    except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
        return ["the merge policy could not be read"]
    return [str(r) for r in reasons]


def merge_gate(
    reasons: list[str], mode: str, head: str, pr: dict[str, Any]
) -> dict[str, Any] | None:
    """The approval a merge waits for, or None when it merges alone."""
    if not reasons and mode == "on":
        return None
    return {
        "step": "merge-gate",
        "question": f"Merge pull request #{pr['number']}?",
        "choices": ["approve", "reject"],
        "why": "; ".join(reasons) if reasons else "auto-approve is off",
        "head": head,
        "asked_at": int(time.time() * 1000),
        "shown": "",
    }
