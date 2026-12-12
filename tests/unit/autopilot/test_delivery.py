"""What happens after a run's pull request is open: reading CI, waiting for
it, and the merge policy and gate. GitHub is faked; the policy script is real."""

from typing import Any

import pytest

from duckterm.autopilot import delivery, github_push

ROUTINE: dict[str, Any] = {
    "surfaces": ["web"],
    "user_visible": False,
    "regression": {"level": "none", "features": []},
    "security": {"level": "none", "areas": []},
    "ai": "deterministic",
    "data": "none",
    "size": "small",
}


def _github(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> None:
    def api(token: str, method: str, path: str, body: Any = None) -> Any:
        for prefix, value in answers.items():
            if path.startswith(prefix):
                return value
        raise AssertionError(path)

    monkeypatch.setattr(github_push, "_api", api)


@pytest.mark.parametrize(
    ("runs", "statuses", "state", "want"),
    [
        ([], [], "pending", "none"),
        ([{"status": "completed", "conclusion": "success"}], [], "pending", "pass"),
        ([{"status": "in_progress", "conclusion": None}], [], "pending", "pending"),
        ([], [{"state": "pending", "context": "ci"}], "pending", "pending"),
        ([], [{"state": "success", "context": "ci"}], "success", "pass"),
        ([], [{"state": "error", "context": "ci", "description": "x"}], "failure", "fail"),
    ],
)
def test_ci_on_a_commit_is_read_from_check_runs_and_statuses(
    monkeypatch: pytest.MonkeyPatch,
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    state: str,
    want: str,
) -> None:
    _github(
        monkeypatch,
        {
            "/repos/o/r/commits/abc/check-runs": {"check_runs": runs},
            "/repos/o/r/commits/abc/status": {"state": state, "statuses": statuses},
        },
    )
    assert github_push.checks("o/r", "abc", "t")[0] == want


def test_a_failed_check_logs_its_summary_and_annotations(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = {
        "id": 9,
        "name": "tests",
        "status": "completed",
        "conclusion": "failure",
        "output": {"title": "1 failed", "summary": "test_row failed", "annotations_count": 1},
    }
    _github(
        monkeypatch,
        {
            "/repos/o/r/commits/abc/check-runs": {"check_runs": [failed]},
            "/repos/o/r/commits/abc/status": {"state": "pending", "statuses": []},
            "/repos/o/r/check-runs/9/annotations": [
                {"path": "row.py", "start_line": 3, "message": "assert 1 == 2"}
            ],
        },
    )
    result, log = github_push.checks("o/r", "abc", "t")
    assert result == "fail"
    assert "## tests: failure" in log and "test_row failed" in log
    assert "row.py:3: assert 1 == 2" in log


def test_each_check_is_listed_with_its_state_and_link(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [
        {"name": "python", "status": "completed", "conclusion": "success", "html_url": "u1"},
        {"name": "web", "status": "in_progress", "conclusion": None, "html_url": "u2"},
    ]
    statuses = [{"context": "vercel", "state": "pending", "target_url": "u3"}]
    _github(
        monkeypatch,
        {
            "/repos/o/r/commits/abc/check-runs": {"check_runs": runs},
            "/repos/o/r/commits/abc/status": {"state": "pending", "statuses": statuses},
        },
    )
    listed: list[list[dict[str, str]]] = []
    assert github_push.checks("o/r", "abc", "t", listed.append)[0] == "pending"
    assert listed == [
        [
            {"name": "python", "state": "success", "url": "u1"},
            {"name": "web", "state": "in_progress", "url": "u2"},
            {"name": "vercel", "state": "pending", "url": "u3"},
        ]
    ]


@pytest.mark.parametrize(
    ("seen", "want"),
    [
        (["pending", "pending", "pass"], "pass"),
        (["none"] * 20, "none"),
        (["pending"] * 200, "timeout"),
    ],
)
def test_waiting_for_ci_ends_on_a_result_on_no_ci_or_on_the_timeout(
    monkeypatch: pytest.MonkeyPatch, seen: list[str], want: str
) -> None:
    results = iter(seen)
    monkeypatch.setattr(github_push, "checks", lambda repo, sha, token, seen: (next(results), ""))
    slept: list[float] = []
    result = delivery.wait_ci("o/r", "abc", "t", sleep=slept.append, now=lambda: sum(slept))
    assert result[0] == want


def test_a_job_log_is_cut_to_what_led_to_its_first_error() -> None:
    log = "\n".join(
        [f"2026-11-22T08:14:{i:02}.0Z setup line {i}" for i in range(200)]
        + ["2026-11-22T08:15:00.0Z version mismatch: kaho.py says 2.4.7"]
        + ["2026-11-22T08:15:01.0Z ##[error]Process completed with exit code 1."]
        + [f"2026-11-22T08:15:02.0Z cleanup {i}" for i in range(300)]
    )
    cut = github_push.around_first_error(log)
    assert "version mismatch: kaho.py says 2.4.7\n##[error]Process completed" in cut
    assert "08:14:" not in cut and "cleanup 299" not in cut and "setup line 0\n" not in cut


def test_path_rules_name_each_changed_file_they_match() -> None:
    hits = delivery.path_hits(
        ["src/auth/login.py", "README.md", ".github/workflows/ci.yml"],
        ["src/auth/*", ".github/*", "*.github/workflows/*", "db/*"],
    )
    # a file two rules name is listed once
    assert hits == [
        {"field": "path", "path": "src/auth/login.py"},
        {"field": "path", "path": ".github/workflows/ci.yml"},
    ]


@pytest.mark.parametrize(
    ("spec", "diff", "hits", "gated", "reasons"),
    [
        (ROUTINE, ROUTINE, [], False, []),
        (ROUTINE, ROUTINE, [], True, ["the spec gate was required"]),
        (
            {**ROUTINE, "regression": {"level": "contained", "features": ["inbox"]}},
            ROUTINE,
            [],
            False,
            ["could break inbox"],
        ),
        ({**ROUTINE, "user_visible": True}, ROUTINE, [], False, ["user visible"]),
        (
            ROUTINE,
            {**ROUTINE, "security": {"level": "touches", "areas": ["sandbox"]}},
            [],
            False,
            ["the review rated it higher than the spec: security"],
        ),
        (
            ROUTINE,
            ROUTINE,
            [{"field": "data", "path": "db/schema.sql"}],
            False,
            ["path rule (data): db/schema.sql"],
        ),
        (ROUTINE, None, [], False, ["the security review gave no readable classification"]),
        # a field that is not an object, or surfaces that are not a list, ask
        # instead of crashing the script
        (
            ROUTINE,
            {**ROUTINE, "security": "touches", "regression": "unknown"},
            [],
            False,
            ["the review rated it higher than the spec: regression, security"],
        ),
        (
            {**ROUTINE, "regression": ["contained"]},
            {**ROUTINE, "surfaces": [{"name": "web"}]},
            [],
            False,
            ["the review rated it higher than the spec: surfaces"],
        ),
        (
            ROUTINE,
            {**ROUTINE, "surfaces": "web"},
            [],
            False,
            ["the review rated it higher than the spec: surfaces"],
        ),
    ],
)
def test_the_merge_policy_asks_for_each_risk_and_never_from_the_issue(
    spec: Any, diff: Any, hits: list[dict[str, str]], gated: bool, reasons: list[str]
) -> None:
    assert delivery.merge_policy(spec, diff, hits, gated) == reasons


@pytest.mark.parametrize(
    ("reasons", "mode", "gate"),
    [
        ([], "on", None),
        ([], "off", {"why": "auto-approve is off"}),
        (["user visible", "path rule: a.sql"], "on", {"why": "user visible; path rule: a.sql"}),
    ],
)
def test_a_merge_asks_unless_auto_merge_is_on_and_nothing_needs_a_person(
    reasons: list[str], mode: str, gate: dict[str, Any] | None
) -> None:
    found = delivery.merge_gate(reasons, mode, "abc", {"number": 5})
    if gate is None:
        assert found is None
    else:
        assert found is not None
        assert {k: found[k] for k in gate} == gate
        assert (found["step"], found["head"], found["question"]) == (
            "merge-gate",
            "abc",
            "Merge pull request #5?",
        )


OK_RUN = {"status": "completed", "conclusion": "success"}
NOT_ROUTINE = "the spec or the review did not classify it as routine"


@pytest.mark.parametrize(
    ("runs", "total", "statuses", "state", "want"),
    [
        ([OK_RUN], 1, [], "pending", True),
        ([OK_RUN], 1, [{"state": "success"}], "success", True),
        ([], 0, [], "pending", False),  # no CI at all
        ([OK_RUN, {**OK_RUN, "conclusion": "neutral"}], 2, [], "pending", False),
        ([OK_RUN, {**OK_RUN, "conclusion": "skipped"}], 2, [], "pending", False),
        ([OK_RUN, {**OK_RUN, "conclusion": "stale"}], 2, [], "pending", False),
        ([OK_RUN] * 100, 130, [], "pending", False),  # more than one page went unread
        ([OK_RUN], 1, [{"state": "pending"}], "pending", False),
    ],
)
def test_low_risk_ci_means_every_check_succeeded(
    monkeypatch: pytest.MonkeyPatch,
    runs: list[dict[str, Any]],
    total: int,
    statuses: list[dict[str, Any]],
    state: str,
    want: bool,
) -> None:
    _github(
        monkeypatch,
        {
            "/repos/o/r/commits/abc/check-runs": {"check_runs": runs, "total_count": total},
            "/repos/o/r/commits/abc/status": {"statuses": statuses, "state": state},
        },
    )
    assert github_push.all_success("o/r", "abc", "tok") is want


def _file(path: str, added: int = 3, removed: int = 1) -> dict[str, Any]:
    return {"path": path, "added": added, "removed": removed, "binary": False}


def _not_low(**over: Any) -> list[str]:
    args: dict[str, Any] = {
        "files": [_file("web/src/Inbox.tsx")],
        "ci": "pass",
        "ci_all_success": True,
        "ci_fixes": 0,
        "spec_class": ROUTINE,
        "diff_class": ROUTINE,
        "test_command": "pytest -q",
        **over,
    }
    return delivery.not_low_risk(**args)


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        (
            {"files": [_file("src/app/auth_session.py")]},
            "changes security: src/app/auth_session.py",
        ),
        ({"files": [_file("src/auth/login.py")]}, "changes security: src/auth/login.py"),
        ({"files": [_file("db/migrations/0042.py")]}, "changes schema: db/migrations/0042.py"),
        ({"files": [_file("src/updater.swift")]}, "changes release: src/updater.swift"),
        (
            {"files": [_file("web/package-lock.json")]},
            "changes dependencies: web/package-lock.json",
        ),
        ({"files": [_file("pyproject.toml")]}, "changes dependencies: pyproject.toml"),
        ({"files": [_file("setup.py")]}, "changes dependencies: setup.py"),
        ({"files": [_file("mac/Package.swift")]}, "changes dependencies: mac/Package.swift"),
        ({"files": [_file("app/App.csproj")]}, "changes dependencies: app/App.csproj"),
        ({"files": [_file("composer.json")]}, "changes dependencies: composer.json"),
        ({"files": [_file("bun.lockb")]}, "changes dependencies: bun.lockb"),
        (
            {"files": [_file(".pre-commit-config.yaml")]},
            "changes CI or test config: .pre-commit-config.yaml",
        ),
        ({"files": [_file(".travis.yml")]}, "changes CI or test config: .travis.yml"),
        ({"files": [_file("Jenkinsfile")]}, "changes CI or test config: Jenkinsfile"),
        (
            {"files": [_file("azure-pipelines.yml")]},
            "changes CI or test config: azure-pipelines.yml",
        ),
        (
            {"files": [_file(".github/workflows/ci.yml")]},
            "changes CI or test config: .github/workflows/ci.yml",
        ),
        ({"files": [_file("tests/conftest.py")]}, "changes CI or test config: tests/conftest.py"),
        ({"files": [_file("Makefile")]}, "changes CI or test config: Makefile"),
        (
            {"files": [_file(f"web/src/f{i}.ts") for i in range(6)]},
            "larger than 5 files and 200 lines (6 files, 24 lines)",
        ),
        (
            {"files": [_file("web/src/a.ts", 150, 60)]},
            "larger than 5 files and 200 lines (1 files, 210 lines)",
        ),
        ({"ci": "none", "ci_all_success": False}, "CI did not run"),
        ({"ci_all_success": False}, "not every CI check succeeded"),
        ({"ci_fixes": 1}, "a CI fix changed the code after the review"),
        ({"test_command": ""}, "tests did not run (no test command)"),
        ({"files": [_file(".gitmodules")]}, "changes dependencies: .gitmodules"),
        (
            {"files": [{**_file("vendor/lib", 1, 1), "submodule": True}]},
            "changes dependencies: vendor/lib",
        ),
        ({"spec_class": None}, NOT_ROUTINE),
        ({"diff_class": {**ROUTINE, "user_visible": True}}, NOT_ROUTINE),
        ({"diff_class": {**ROUTINE, "regression": {"level": "contained"}}}, NOT_ROUTINE),
        ({"spec_class": {**ROUTINE, "size": "unknown"}}, NOT_ROUTINE),
    ],
)
def test_each_thing_that_is_not_low_risk_keeps_the_merge_with_you(
    over: dict[str, Any], reason: str
) -> None:
    assert _not_low(**over) == [reason]


def test_a_small_routine_change_with_green_ci_is_low_risk() -> None:
    assert _not_low() == []
