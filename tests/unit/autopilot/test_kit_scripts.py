"""The autopilot kit's tests and verdict scripts, run as the flow runs them:
JSON on stdin, one JSON line out."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).parents[3] / "src/duckterm/autopilot/kits/autopilot/scripts"


def _script(name: str, inputs: dict[str, Any], cwd: Path) -> dict[str, Any]:
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / name)],
        input=json.dumps(inputs),
        capture_output=True,
        text=True,
        check=True,
        cwd=cwd,
    )
    return dict(json.loads(out.stdout.splitlines()[-1]))


@pytest.mark.parametrize(("code", "choice"), [(0, "pass"), (3, "fail")])
def test_tests_pass_or_fail_on_the_commands_exit_code(
    tmp_path: Path, code: int, choice: str
) -> None:
    (tmp_path / "t.py").write_text(f"print('ran the suite'); raise SystemExit({code})\n")
    command = f"{sys.executable} t.py"
    done = _script("tests.py", {"settings": json.dumps({"test_command": command})}, tmp_path)
    assert done["choice"] == choice
    assert done["reason"] == f"`{command}` exited {code}"
    assert "ran the suite" in done["outputs"]["log"]


def test_tests_never_go_through_a_shell(tmp_path: Path) -> None:
    command = f"{sys.executable} -c pass; touch {tmp_path / 'pwned'}"
    _script("tests.py", {"settings": json.dumps({"test_command": command})}, tmp_path)
    assert not (tmp_path / "pwned").exists()


def test_no_test_command_skips_and_says_so(tmp_path: Path) -> None:
    done = _script("tests.py", {"settings": "{}"}, tmp_path)
    assert (done["choice"], done["reason"]) == ("skipped", "skipped: no test command set")


@pytest.mark.parametrize(
    ("verdicts", "choice"),
    [
        ({"qa": "pass", "security": "approve"}, "ship"),
        ({"qa": "fail", "security": "approve"}, "revise"),
        ({"qa": "pass", "security": "revise"}, "revise"),
        ({"qa": "pass", "security": "reject"}, "stop"),
        ({"qa": None, "security": "approve"}, "revise"),
        ({}, "revise"),
    ],
)
def test_the_verdict_ships_only_when_every_reviewer_passed(
    tmp_path: Path, verdicts: dict[str, Any], choice: str
) -> None:
    assert _script("verdict.py", verdicts, tmp_path)["choice"] == choice


# Commands that can run a program or write a file through some argument, so a
# prefix rule like `find *` approves that too.
ESCAPES = (
    "find", "awk", "sed", "rg", "tree", "file", "rm", "chmod", "npx", "npm", "pytest",
    "go", "cargo", "python", "sh", "bash -c", "git diff", "git log", "git show",
    "git branch", "git remote", "git config",
)  # fmt: skip


def test_the_kit_allows_without_asking_only_commands_safe_with_any_arguments() -> None:
    import tomllib

    manifest = tomllib.loads((SCRIPTS.parent / "metaharness.toml").read_text())
    [permission] = [c for c in manifest["components"] if c["kind"] == "permission"]
    allowed = [
        r["match"] for r in permission["rules"] if r["tool"] == "shell" and r["decision"] == "allow"
    ]
    assert allowed, "the read-only commands are still allowed"
    unsafe = [m for m in allowed if any(m == e or m.startswith(e + " ") for e in ESCAPES)]
    assert unsafe == []
    # the deny rules stay
    assert any(r["decision"] == "deny" for r in permission["rules"])
