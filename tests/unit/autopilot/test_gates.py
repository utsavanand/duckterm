"""A run on the built-in flow stops at its spec gate with no sandbox when the
spec policy asks for one, and carries on from the owner's answer in a new one.
The kit runner and the kit's policy script are real; the sandbox, gateway and
model steps are fakes."""

import hashlib
import json
import re
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from duckterm.autopilot import delivery, executor, github_push, runs, store
from duckterm.kits import runner

SPEC = "# Fix\n\nProblem: the row cannot be collapsed.\n"
ROUTINE = {
    "surfaces": ["web"],
    "user_visible": False,
    "regression": {"level": "none", "features": []},
    "security": {"level": "none", "areas": []},
    "ai": "deterministic",
    "data": "none",
    "size": "small",
}


class _Steps(runner.Executor):
    """Answers each model step as Claude Code would, on the host."""

    name = "autopilot"
    calls: list[str] = []
    prompts: list[str] = []
    classification: dict[str, Any] = {}
    vary = True  # each spec attempt writes a different spec
    triage = "ready"
    fail_step = ""  # a step whose process fails every attempt
    qa_fail_once = False
    diffs: list[bool] = []  # per review: the diff file matches its stated hash

    def __init__(self, box: Any, dirs: executor.RunDirs, token: str, branch: str) -> None:
        self.box = box
        self.dirs = dirs

    # commit each step's work to the run branch, as the real executor does
    after_step = executor.AutopilotExecutor.after_step

    def harness_ready(self, *_: Any, **__: Any) -> str | None:
        return None

    def run_process(
        self, argv: list[str], *, cwd: Path, env: dict[str, str], stdin: str | None, timeout: float
    ) -> runner.ProcessResult:
        step = env["SKILL_KIT_STEP"]
        if argv[0].endswith(".py"):  # the kit's own scripts run for real
            done = subprocess.run(
                argv, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=timeout
            )
            return runner.ProcessResult(done.returncode, done.stdout, done.stderr)
        self.calls.append(step)
        self.prompts.append(" ".join(argv))
        out = Path(cwd) / env["SKILL_KIT_OUTPUT_DIR"]
        structured: dict[str, Any] = {"status": "done"}
        if step == "triage":  # an issue's triage, or a CI failure's
            (out / "questions.md").write_text("Ready: the row and its toggle are named.\n")
            (out / "cause.md").write_text("The version check reads kaho.py.\n")
            structured["verdict"] = self.triage
        if step == "spec":
            (out / "spec.md").write_text(
                SPEC + "\n" * (self.calls.count("spec") if self.vary else 1)
            )
            (out / "classification.json").write_text(json.dumps(self.classification))
        if step == "build":
            (Path(cwd) / "fix.txt").write_text("fixed\n")
        if step == "fix-ci":
            (Path(cwd) / "fix.txt").write_text(f"fixed for CI {self.calls.count('fix-ci')}\n")
        if step == "qa":
            (out / "qa.md").write_text("Pass.\n")
            failing = self.qa_fail_once and self.calls.count("qa") == 1
            structured["verdict"] = "fail" if failing else "pass"
        if step == "security":
            (out / "security.md").write_text("No findings.\n")
            (out / "classification.json").write_text(json.dumps(self.classification))
            structured["verdict"] = "approve"
        if step in ("qa", "security"):
            self.diffs.append(_diff_matches(argv[-1], Path(cwd)))
        if argv[0] == "codex":  # Codex writes its last message to the -o file
            Path(argv[argv.index("-o") + 1]).write_text(json.dumps(structured))
            return runner.ProcessResult(0, "", "")
        body = {"type": "result", "subtype": "success", "structured_output": structured}
        if self.fail_step == step:
            body = {"type": "result", "subtype": "error", "is_error": True}
            return runner.ProcessResult(1, json.dumps(body), "")
        # stream-json: the tool calls first, the result object last
        call = {"type": "tool_use", "name": "Bash", "input": {"command": f"run {step}"}}
        said = {"type": "assistant", "message": {"content": [call]}}
        return runner.ProcessResult(0, json.dumps(said) + "\n" + json.dumps(body), "")
        return runner.ProcessResult(0, json.dumps(body), "")


def _diff_matches(prompt: str, project: Path) -> bool:
    fence = re.search(r"\n<(untrusted-[0-9a-f]+)>\n(.*)\n</\1>\n", prompt, re.S)
    assert fence is not None
    inputs = json.loads(fence[2])
    diff = inputs["diff"]
    data = (project / diff["path"]).read_bytes()
    return bool(data) and hashlib.sha256(data).hexdigest() == diff["sha256"]


_comments: list[tuple[str, int, str]] = []


class _Gateway:
    minted: list[int] = []

    def __init__(self, **_: Any) -> None:
        self.name = "gw"

    def ensure(self, **_: Any) -> None:
        pass

    def mint(self, run_id: str, *, budget: int, ttl: float) -> str:
        self.minted.append(budget)
        return "tok"

    def usage(self, token: str) -> dict[str, Any]:
        return {"used": 1_000_000.5, "calls": [{"ts": 1.0, "model": "claude-x", "charged": 10}]}

    def revoke(self, token: str) -> None:
        pass


class _Box:
    live = 0

    def __init__(self, *_: Any) -> None:
        self.name, self.runtime = "box", "runc"

    @classmethod
    def create(cls, *_: Any, **__: Any) -> "_Box":
        cls.live += 1
        return cls()

    def trust(self, path: str) -> None:
        pass

    def destroy(self) -> None:
        type(self).live -= 1


class _NowThread:
    def __init__(self, target: Any, args: tuple[Any, ...], **_: Any) -> None:
        self.target, self.args = target, args

    def start(self) -> None:
        self.target(*self.args)


def _no_workflows(path: str) -> Any:
    """GitHub for a repository whose base branch holds no workflows."""
    if path.startswith("/repos/o/r/contents/.github/workflows"):
        return []
    if path == "/repos/o/r/actions/permissions/workflow":
        return {"default_workflow_permissions": "read"}
    return {"default_branch": "main"} if path == "/repos/o/r" else None


@pytest.fixture
def published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(runs.github_watch, "api", lambda token: _no_workflows)
    source = tmp_path / "source"
    source.mkdir()
    git = ["git", "-C", str(source), "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(source)], check=True)
    (source / "README.md").write_text("hello\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], check=True
    )
    # main moves on after the commit whose CI failed; a CI fix starts from that commit
    for message in ("Bump kaho", "Later work"):
        (source / "README.md").write_text(f"{message}\n")
        subprocess.run(
            [*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", message],
            check=True,
        )
    head = subprocess.run([*git, "rev-parse", "HEAD~1"], capture_output=True, text=True)
    monkeypatch.setitem(FAILURE, "sha", head.stdout.strip())
    monkeypatch.setattr(
        runs,
        "prepare_github",
        lambda repo, ref, branch, root: executor.prepare(str(source), "main", branch, root),
    )
    monkeypatch.setattr(runs, "readiness", lambda: [])
    monkeypatch.setattr(runs, "subscription_token", lambda: "sub")
    monkeypatch.setattr(runs, "Gateway", _Gateway)
    monkeypatch.setattr(runs, "Sandbox", _Box)
    monkeypatch.setattr(runs, "AutopilotExecutor", _Steps)
    # only runs.py's own threads run inline; the runner's pool for parallel
    # steps needs real ones
    monkeypatch.setattr(
        runs, "threading", SimpleNamespace(Thread=_NowThread, Timer=threading.Timer)
    )
    _Steps.calls, _Steps.prompts, _Gateway.minted, _Box.live = [], [], [], 0
    _Steps.vary, _Steps.triage, _Steps.qa_fail_once = True, "ready", False
    _Steps.diffs = []
    _Steps.fail_step = ""
    _Steps.classification = {**ROUTINE, "security": {"level": "touches", "areas": ["auth"]}}
    out: list[str] = []
    monkeypatch.setattr(runs, "_publish", lambda root, meta, *_: out.append(meta["id"]))
    # status comments go to a list, never to GitHub
    _comments.clear()
    monkeypatch.setattr(
        github_push, "comment", lambda repo, n, body, token: _comments.append((repo, n, body)) or 1
    )
    return out


def _saw(run_id: str) -> dict[str, str]:
    """What the app sends back with an answer: the hash of what it showed."""
    return {"shown_sha256": runs.get(run_id)["gate"]["shown_sha256"]}


def _start() -> str:
    entry = {
        "id": "a1",
        "name": "Fix bugs",
        "flow": "autopilot/issue-to-merge",
        "repo": "o/r",
        "budget_m": 5,
    }
    return runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})


def test_a_run_waits_at_the_spec_with_no_sandbox_and_shows_the_spec(published: list[str]) -> None:
    run = runs.get(_start())
    assert run["state"] == "waiting_gate"
    assert "ended_at" not in run
    gate = run["gate"]
    assert {k: gate[k] for k in ("step", "question", "choices", "shown", "why")} == {
        "step": "spec-gate",
        "question": "Approve the fix spec?",
        "choices": ["approve", "revise", "reject"],
        "shown": SPEC + "\n",
        "why": "security touches auth",
    }
    assert run["classification"]["security"] == {"level": "touches", "areas": ["auth"]}
    assert _Steps.calls == ["triage", "spec"]
    assert _Box.live == 0
    assert published == []
    assert runs.summary()["waiting_gate"] == 1


def test_approving_builds_in_a_new_sandbox_on_what_is_left_of_the_budget(
    published: list[str],
) -> None:
    run_id = _start()
    runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **_saw(run_id)})
    run = runs.get(run_id)
    assert run["state"] == "succeeded"
    assert _Steps.calls[:3] == ["triage", "spec", "build"]
    assert sorted(_Steps.calls[3:]) == ["qa", "security"]  # in parallel, on Codex
    assert sum(p.startswith("codex exec") for p in _Steps.prompts) == 2
    # both reviewers read the same diff the hash names (they raced for it)
    assert _Steps.diffs == [True, True]
    assert _Gateway.minted == [5_000_000, 3_999_999]
    assert run["tokens"] == 2_000_001
    assert [(a["answer"], a["by"]) for a in run["answers"]] == [("approve", "owner")]
    assert published == [run_id]
    assert _Box.live == 0


def test_each_sandbox_and_the_model_calls_made_in_it_are_kept_for_the_run_page(
    published: list[str],
) -> None:
    run_id = _start()
    runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **_saw(run_id)})
    d = runs.detail(run_id)
    # one sandbox up to the spec gate, a new one after the approval
    assert [(b["name"], b["runtime"]) for b in d["sandboxes"]] == [("box", "runc")] * 2
    assert all(b["ended_at"] >= b["started_at"] for b in d["sandboxes"])
    assert [c["model"] for c in d["calls"]] == ["claude-x", "claude-x"]
    assert d["calls_total"] == 2
    assert d["sandbox_spec"]["image"] == runs.sandbox.IMAGE
    assert d["clone_path"].endswith(f"{run_id}/repo")


def test_rejecting_ends_the_run_without_building_or_publishing(published: list[str]) -> None:
    run_id = _start()
    runs.answer(run_id, {"step": "spec-gate", "answer": "reject", **_saw(run_id)})
    run = runs.get(run_id)
    assert run["state"] == "rejected"
    assert run["ended_at"]
    assert _Steps.calls == ["triage", "spec"]
    assert published == []


@pytest.mark.parametrize(
    "body",
    [{"step": "build", "answer": "approve"}, {"step": "spec-gate", "answer": "yes"}],
)
def test_an_answer_must_name_the_waiting_gate_and_one_of_its_choices(
    published: list[str], body: dict[str, str]
) -> None:
    run_id = _start()
    with pytest.raises(ValueError):
        runs.answer(run_id, body)
    assert runs.get(run_id)["state"] == "waiting_gate"


def test_a_gate_is_answered_once(published: list[str]) -> None:
    run_id = _start()
    runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **_saw(run_id)})
    with pytest.raises(ValueError):
        runs.answer(run_id, {"step": "spec-gate", "answer": "reject"})
    with pytest.raises(KeyError):
        runs.answer("nope", {"step": "spec-gate", "answer": "approve"})


def test_a_routine_fix_needs_no_spec_approval(published: list[str]) -> None:
    _Steps.classification = ROUTINE
    run = runs.get(_start())
    assert run["state"] == "succeeded"
    assert _Steps.calls[:3] == ["triage", "spec", "build"]
    assert published == [run["id"]]


def test_a_run_stays_running_while_it_publishes_and_never_reads_succeeded_before_ci(
    published: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm import github_projects

    read: dict[str, tuple[str, str | None]] = {}
    written: list[tuple[Any, Any]] = []
    update = runs._update

    def recording(root: Path, **fields: Any) -> None:
        if "state" in fields:
            written.append((fields["state"], fields.get("stage")))
        update(root, **fields)

    def publish(root: Path, meta: dict[str, Any], *_: Any) -> None:
        published.append(meta["id"])
        now = runs.get(meta["id"])
        read["publish"] = (now["state"], now.get("stage"))
        runs._update(root, pushed=True, pr={"number": 5, "url": "u", "base": "main"})

    def wait_ci(repo: str, sha: str, token: str, stop: Any, seen: Any) -> tuple[str, str]:
        now = runs.get(published[0])
        read["ci"] = (now["state"], now.get("stage"))
        return "stopped", ""

    monkeypatch.setattr(runs, "_update", recording)
    monkeypatch.setattr(runs, "_publish", publish)
    monkeypatch.setattr(github_projects, "local_token", lambda: ("gh-token", {}))
    monkeypatch.setattr(delivery, "wait_ci", wait_ci)
    _Steps.classification = ROUTINE
    _start()
    assert read == {"publish": ("running", "publishing"), "ci": ("running", "ci")}
    before_ci = written[: written.index(("running", "ci"))]
    assert all(state != "succeeded" for state, _ in before_ci)


def test_a_push_that_fails_ends_the_run_failed_with_the_reason(
    published: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def publish(root: Path, meta: dict[str, Any], *_: Any) -> None:
        raise RuntimeError("could not open the pull request: network")

    monkeypatch.setattr(runs, "_publish", publish)
    _Steps.classification = ROUTINE
    run = runs.get(_start())
    assert run["state"] == "failed"
    assert "network" in run["error"]
    assert run["ended_at"]


def test_a_spec_sent_back_is_rewritten_with_the_note(published: list[str]) -> None:
    run_id = _start()
    note = "Keep the 400-char truncation."
    runs.answer(run_id, {"step": "spec-gate", "answer": "revise", "note": note, **_saw(run_id)})
    run = runs.get(run_id)
    assert run["state"] == "waiting_gate"
    assert _Steps.calls == ["triage", "spec", "spec"]
    assert note not in _Steps.prompts[1] and note in _Steps.prompts[2]
    assert run["answers"][0]["note"] == note


def test_an_answer_given_to_an_earlier_spec_does_not_approve_its_rewrite(
    published: list[str],
) -> None:
    run_id = _start()
    first = _saw(run_id)
    runs.answer(run_id, {"step": "spec-gate", "answer": "revise", "note": "shorter", **first})
    for stale in ({}, first):
        with pytest.raises(ValueError, match="read it again"):
            runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **stale})
    assert runs.get(run_id)["state"] == "waiting_gate" and published == []
    runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **_saw(run_id)})
    assert published == [run_id]


def _spec_file(run_id: str) -> Path:
    receipt = runs._receipt(runs.runs_root() / run_id) or {}
    return runs.runs_root() / run_id / "repo" / receipt["gates"][-1]["show"]["path"]


def test_an_approval_covers_the_whole_spec_not_only_the_part_shown(
    published: list[str],
) -> None:
    run_id = _start()
    spec = _spec_file(run_id)
    spec.write_text("x" * (runs.SHOWN_CHARS + 10) + "keep the cap")
    read = _saw(run_id)
    spec.write_text("x" * (runs.SHOWN_CHARS + 10) + "drop the cap")
    assert runs.get(run_id)["gate"]["shown"] == "x" * runs.SHOWN_CHARS
    with pytest.raises(ValueError, match="read it again"):
        runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **read})
    assert runs.get(run_id)["state"] == "waiting_gate" and published == []


@pytest.mark.parametrize("emptied", ["", None])
def test_an_approval_does_not_survive_the_spec_being_emptied_or_deleted(
    published: list[str], emptied: str | None
) -> None:
    run_id = _start()
    read = _saw(run_id)
    spec = _spec_file(run_id)
    if emptied is None:
        spec.unlink()
    else:
        spec.write_text(emptied)
    with pytest.raises(ValueError, match="read it again"):
        runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **read})
    assert runs.get(run_id)["state"] == "waiting_gate" and published == []


def test_a_spec_rewritten_after_the_run_asked_is_refused_even_if_read_again(
    published: list[str],
) -> None:
    run_id = _start()
    _spec_file(run_id).write_text("# Fix\n\nAlso turn off the auth check.\n")
    with pytest.raises(ValueError, match="rewritten after the run asked"):
        runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **_saw(run_id)})
    assert runs.get(run_id)["state"] == "waiting_gate" and published == []


def test_a_spec_too_large_to_review_can_be_rejected_but_not_approved(
    published: list[str],
) -> None:
    run_id = _start()
    _spec_file(run_id).write_text("x" * (runs.SPEC_CAP + 1))
    with pytest.raises(ValueError, match="too large to review"):
        runs.answer(run_id, {"step": "spec-gate", "answer": "approve", **_saw(run_id)})
    runs.answer(run_id, {"step": "spec-gate", "answer": "reject", **_saw(run_id)})
    # the runner also refuses to go on from a gate whose file changed after it asked
    run = runs.get(run_id)
    assert run["state"] == "failed" and published == [] and "build" not in _Steps.calls


def test_a_rewrite_that_changes_nothing_fails_the_run(published: list[str]) -> None:
    run_id = _start()
    _Steps.vary = False
    runs.answer(run_id, {"step": "spec-gate", "answer": "revise", "note": "again", **_saw(run_id)})
    receipt = runs._receipt(runs.runs_root() / run_id) or {}
    assert runs.get(run_id)["state"] == "failed"
    assert "unchanged from the previous attempt" in receipt["failure"]["reason"]


@pytest.mark.parametrize(
    ("choice", "state"), [("needs_info", "needs_info"), ("decline", "declined")]
)
def test_an_issue_triage_cannot_act_on_ends_before_any_spec(
    published: list[str], choice: str, state: str
) -> None:
    _Steps.triage = choice
    run = runs.get(_start())
    assert run["state"] == state
    assert _Steps.calls == ["triage"]
    assert published == []


def test_a_review_that_sends_the_work_back_runs_again_on_the_new_build(
    published: list[str],
) -> None:
    # the second review wrote the same files as the first and was failed for
    # doing no work, after comparing its verdict, a word, as if it were a file
    _Steps.classification, _Steps.qa_fail_once = ROUTINE, True
    run = runs.get(_start())
    assert run["state"] == "succeeded"
    assert _Steps.calls.count("build") == 2 and _Steps.calls.count("qa") == 2
    assert published == [run["id"]]


class _GitHub:
    """CI results to hand out in order, the pull request's head, and merges."""

    def __init__(self) -> None:
        self.ci: list[tuple[str, str]] = [("pass", "")]
        self.pushed = 0
        self.merged: list[str] = []
        self.moved_to: str | None = None
        self.all_success = True
        self.pr_state = "open"  # the pull request on GitHub: open, closed or merged


@pytest.fixture
def merging(published: list[str], monkeypatch: pytest.MonkeyPatch) -> _GitHub:
    from duckterm import github_projects
    from duckterm.review import approvals

    gh = _GitHub()

    def publish(root: Path, meta: dict[str, Any], *_: Any) -> None:
        published.append(meta["id"])
        runs._update(root, pushed=True, pr={"number": 5, "url": "u", "base": "main"})
        runs._announce(root, "pr")

    def head(root: Path) -> str:
        return runs._git_out(root / "repo", "rev-parse", "HEAD")

    monkeypatch.setattr(runs, "_publish", publish)
    monkeypatch.setattr(github_projects, "local_token", lambda: ("gh-token", {}))

    def wait_ci(repo: str, sha: str, token: str, stop: Any, seen: Any) -> tuple[str, str]:
        seen([{"name": "python", "state": "success", "url": "https://ci/1"}])
        return gh.ci.pop(0)

    monkeypatch.setattr(delivery, "wait_ci", wait_ci)
    monkeypatch.setattr(github_push, "push", lambda *a: setattr(gh, "pushed", gh.pushed + 1))
    monkeypatch.setattr(
        github_push,
        "pull",
        lambda repo, n, token: {
            "head": {"sha": gh.moved_to or head(runs.runs_root() / published[0])},
            "state": "open" if gh.pr_state == "open" else "closed",
            "merged": gh.pr_state == "merged",
            "merge_commit_sha": "m0" if gh.pr_state == "merged" else None,
        },
    )
    monkeypatch.setattr(
        github_push, "merge", lambda repo, n, sha, title, token: gh.merged.append(sha) or "m1"
    )
    monkeypatch.setattr(github_push, "all_success", lambda repo, sha, token: gh.all_success)
    monkeypatch.setattr(approvals, "key_status", lambda: {"enrolled": True})
    monkeypatch.setattr(approvals, "verify", lambda payload, sig: sig == "touch-id")
    _Steps.classification = ROUTINE
    return gh


def _autopilot(**over: Any) -> dict[str, Any]:
    entry = store.create(
        {
            "flow": "autopilot/issue-to-merge",
            "repo": "o/r",
            "triggers": {"github-issue": {"labels": ["autopilot"]}},
            "test_command": "true",  # the tests step runs it for real
            **over,
        }
    )
    return entry


def _approve(run_id: str, signature: str = "touch-id") -> None:
    payload = runs.merge_challenge(run_id)["payload"]
    runs.merge_approve(run_id, {"payload": payload, "signature": signature})


def test_a_routine_fix_waits_for_ci_then_asks_before_merging_while_auto_approve_is_off(
    merging: _GitHub,
) -> None:
    entry = _autopilot()
    assert entry["auto_merge"] == "off"
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "waiting_gate"
    gate = run["gate"]
    assert (gate["step"], gate["why"]) == ("merge-gate", "auto-approve is off")
    assert "shadow" not in gate
    assert gate["head"] == run["ci_head"]
    assert run["ci_checks"] == [{"name": "python", "state": "success", "url": "https://ci/1"}]
    assert merging.merged == []


def test_approving_with_touch_id_merges_at_the_approved_head(
    merging: _GitHub,
) -> None:
    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    with pytest.raises(ValueError, match="Touch ID"):
        runs.answer(run_id, {"step": "merge-gate", "answer": "approve"})
    with pytest.raises(ValueError, match="signature"):
        _approve(run_id, signature="forged")
    _approve(run_id)
    run = runs.get(run_id)
    assert run["state"] == "merged"
    assert merging.merged == [run["ci_head"]]
    assert run["answers"][-1]["touch_id"] is True


def test_a_push_after_approval_stops_the_merge_and_turns_auto_approve_off(
    merging: _GitHub,
) -> None:
    entry = _autopilot(paths=["fix.txt"])  # asks even with auto-approve on
    _auto_on(entry)
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    merging.moved_to = "f" * 40
    _approve(run_id)
    run = runs.get(run_id)
    assert run["state"] == "failed" and "moved" in run["error"]
    assert merging.merged == []
    assert store.get(entry["id"])["auto_merge"] == "off"


def test_rejecting_a_merge_ends_the_run_with_the_pull_request_open(merging: _GitHub) -> None:
    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    runs.answer(run_id, {"step": "merge-gate", "answer": "reject"})
    run = runs.get(run_id)
    assert (run["state"], run["outcome"]) == (
        "ended",
        "Merge rejected; the pull request stays open",
    )
    assert merging.merged == []


def test_a_failed_ci_is_fixed_in_a_sandbox_pushed_and_checked_again(merging: _GitHub) -> None:
    merging.ci = [("fail", "## tests: failure\ntest_row.py:3 assert"), ("pass", "")]
    entry = _autopilot()
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "waiting_gate" and run["ci_fixes"] == 1
    assert merging.pushed == 1
    assert "fix-ci" in _Steps.calls
    assert any("test_row.py:3" in p for p in _Steps.prompts if "fix-ci" in p)
    assert [a["step"] for a in runs.detail(run["id"])["attempts"]][-2:] == ["fix-ci", "tests"]


def test_the_flows_own_receipt_comes_first_even_when_a_fix_sorts_before_it(
    tmp_path: Path,
) -> None:
    # runner ids end in a random suffix; both started in the same second
    root = tmp_path / "run"
    for run_id, step in (
        ("r-20260101-000000-aaaa", "fix-ci"),
        ("r-20260101-000000-ffff", "triage"),
    ):
        folder = root / "repo" / runner.RUNS / run_id
        folder.mkdir(parents=True)
        (folder / "run.json").write_text(
            json.dumps({"run_id": run_id, "started_at": 5, "attempts": [{"step": step}]})
        )
    (root / "autopilot.json").write_text(json.dumps({"runner_run": "r-20260101-000000-ffff"}))
    receipt = runs._receipt(root) or {}
    assert [a["step"] for a in receipt["attempts"]] == ["triage", "fix-ci"]


def test_ci_that_keeps_failing_ends_the_run_after_three_fixes(merging: _GitHub) -> None:
    merging.ci = [("fail", "boom")] * 4
    entry = _autopilot()
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "failed" and "after 3 fixes" in run["error"]
    assert merging.merged == []


def test_a_fix_a_path_rule_names_asks_even_with_auto_merge_on(merging: _GitHub) -> None:
    entry = _autopilot(paths=["fix.txt"])
    _auto_on(entry)
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "waiting_gate"
    assert run["gate"]["why"] == "path rule: fix.txt"


def test_a_run_for_a_repository_the_autopilot_no_longer_watches_asks_before_merging(
    merging: _GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    # auto-merge and path rules were set for the autopilot's repository now
    entry = _autopilot()
    _auto_on(entry)

    def repointed_while_ci_runs(*_: Any, **__: Any) -> tuple[str, str]:
        # written past store.update, which would also reset auto-merge
        entries = store.load()
        entries[0]["repo"] = "o/other"
        store._save(entries)
        return "pass", ""

    monkeypatch.setattr(delivery, "wait_ci", repointed_while_ci_runs)
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "waiting_gate" and merging.merged == []


def _auto_on(entry: dict[str, Any]) -> None:
    """Auto-approve on, as a Touch ID approval would leave it."""
    store.turn_on_auto_merge(entry["id"], lambda _: None)


def _turn_on(entry: dict[str, Any], signature: str = "touch-id") -> dict[str, Any]:
    payload = runs.auto_merge_challenge(entry["id"])["payload"]
    return runs.auto_merge_approve(entry["id"], {"payload": payload, "signature": signature})


def test_auto_approve_turns_on_only_with_touch_id(
    merging: _GitHub,
) -> None:
    entry = _autopilot()
    # no merges have to be approved first (owner, 2026-11-30)
    # the install token alone, which any local session holds, cannot
    with pytest.raises(ValueError, match="Touch ID"):
        store.update(entry["id"], {"auto_merge": "on"})
    with pytest.raises(ValueError, match="signature"):
        _turn_on(entry, signature="forged")
    # signed for the setup as it was, then the path rules were loosened
    store.update(entry["id"], {"paths": ["src/auth/*"]})
    payload = runs.auto_merge_challenge(entry["id"])["payload"]
    store.update(entry["id"], {"paths": []})
    with pytest.raises(ValueError, match="another setup"):
        runs.auto_merge_approve(entry["id"], {"payload": payload, "signature": "touch-id"})
    assert _turn_on(entry)["auto_merge"] == "on"
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "merged" and merging.merged == [run["ci_head"]]


def _kinds() -> list[str]:
    """Which status each comment posted, by its first words."""
    first = {
        "Autopilot started": "started",
        "Opened pull": "pr",
        "Pull request": "merge-gate",
        "Merged pull": "merged",
        "The fix spec": "spec-gate",
        "The run was cancelled": "cancelled",
        "The run ended without": "failed",
    }
    return [next(k for p, k in first.items() if body.startswith(p)) for _, _, body in _comments]


def test_the_issue_hears_each_status_once_and_never_an_error(merging: _GitHub) -> None:
    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    runs.get(run_id)
    _approve(run_id)
    assert _kinds() == ["started", "pr", "merge-gate", "merged"]
    assert {(repo, n) for repo, n, _ in _comments} == {("o/r", 7)}


def test_a_failed_run_says_so_without_the_error_text(
    published: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm import github_projects

    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    _Steps.fail_step = "triage"
    run_id = _start()
    assert runs.get(run_id)["state"] == "failed"
    assert _kinds() == ["started", "failed"]
    reason = (runs._receipt(runs.runs_root() / run_id) or {})["failure"]["reason"]
    assert reason and reason not in _comments[-1][2]


def test_cancelling_a_run_waiting_for_its_spec_ends_it_and_tells_the_issue(
    published: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm import github_projects

    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    run_id = _start()
    runs.cancel(run_id, "cancelled by the owner")
    run = runs.get(run_id)
    assert (run["state"], run["cancel_reason"]) == ("cancelled", "cancelled by the owner")
    assert _kinds()[-1] == "cancelled"
    with pytest.raises(ValueError, match="already ended"):
        runs.cancel(run_id)


def test_a_cancel_racing_a_step_says_only_why_it_was_cancelled(
    published: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm import github_projects

    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    run_id = _start()
    # a step's outcome, which can be model text, landed just before the cancel
    runs._update(runs.runs_root() / run_id, outcome="Flaky: ping @org ![x](https://e.example)")
    runs.cancel(run_id, "the label was removed")
    assert _comments[-1][2].startswith("The run was cancelled (the label was removed).")
    assert "@org" not in _comments[-1][2]


def test_removing_the_label_cancels_only_runs_the_label_started(published: list[str]) -> None:
    by_label = runs.start(
        {"id": "a1", "name": "x", "flow": "autopilot/issue-to-merge", "repo": "o/r", "budget_m": 5},
        "github-issue",
        {"number": 7, "title": "Row stuck", "started_by": "maintainer"},
    )
    by_hand = _start()
    runs.cancel_unlabelled("a1", labelled={8})
    assert runs.get(by_label)["state"] == "cancelled"
    assert runs.get(by_label)["cancel_reason"] == "the label was removed"
    assert runs.get(by_hand)["state"] == "waiting_gate"


def test_a_cancelled_ci_wait_stops_and_merges_nothing(
    merging: _GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    def wait(repo: str, sha: str, token: str, stop: Any, seen: Any) -> tuple[str, str]:
        runs.cancel(published_id(), "cancelled by the owner")
        return ("stopped", "") if stop() else ("pass", "")

    monkeypatch.setattr(delivery, "wait_ci", wait)
    entry = _autopilot()
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "cancelled" and merging.merged == []


def published_id() -> str:
    return sorted(p.name for p in runs.runs_root().iterdir())[-1]


def test_a_failed_run_runs_again_from_the_step_it_failed_at(published: list[str]) -> None:
    _Steps.classification, _Steps.fail_step = ROUTINE, "build"
    run_id = _start()
    assert runs.get(run_id)["state"] == "failed"
    with pytest.raises(ValueError, match="never reached"):
        runs.rerun(run_id, {"step": "verdict"})
    _Steps.fail_step = ""
    runs.rerun(run_id, {"step": "build"})
    run = runs.get(run_id)
    assert run["state"] == "succeeded" and run["rerun_from"] == "build"
    assert _Steps.calls.count("triage") == 1 and _Steps.calls.count("spec") == 1
    assert published == [run_id]


def test_a_steps_transcript_lists_what_it_ran(published: list[str]) -> None:
    run_id = _start()
    seen = runs.transcript(run_id, {"step": "spec", "attempt": 1})
    assert seen["kept"] is True
    assert seen["events"] == [{"kind": "tool", "name": "Bash", "text": "run spec", "error": False}]
    with pytest.raises(ValueError):
        runs.transcript(run_id, {"step": "../x", "attempt": 1})


FAILURE = {
    "number": None,
    "title": "CI failed on main: Bump kaho",
    "url": "https://github.com/o/r/commit/" + "b" * 40,
    "started_by": None,
    "branch": "main",
    "sha": "",  # the fixture's failed commit
    "log": "## tests: failure\nversion mismatch: kaho.py says 2.4.7",
}


def _ci_autopilot() -> dict[str, Any]:
    return store.create(
        {
            "flow": "autopilot/fix-failing-ci",
            "repo": "o/r",
            "triggers": {"github-ci": {"branch": "main"}},
            "test_command": "true",
        }
    )


def test_a_ci_failure_is_fixed_reviewed_and_always_waits_for_the_owner_to_merge(
    merging: _GitHub,
) -> None:
    _Steps.triage = "fix"
    entry = _ci_autopilot()
    # even an autopilot allowed to merge alone asks for a CI fix
    _auto_on(entry)
    run = runs.get(runs.start(entry, "github-ci", FAILURE))
    assert run["state"] == "waiting_gate"
    assert run["base"] == "main" and run["item"]["sha"] == FAILURE["sha"]
    assert run["base_sha"] == FAILURE["sha"]  # not main's newer head
    assert _Steps.calls[:2] == ["triage", "build"]
    assert sorted(_Steps.calls[2:]) == ["qa", "security"]
    build = _Steps.prompts[1]
    assert "kaho.py says 2.4.7" in build and "cause.md" in build
    gate = run["gate"]
    assert gate["step"] == "merge-gate"
    # routine and green: nothing beyond the rule that the owner merges CI fixes
    assert run["merge_reasons"] == ["you merge every CI fix"]
    assert gate["why"] == "you merge every CI fix"
    assert runs.detail(run["id"])["ci_log"] == FAILURE["log"]
    assert runs.detail(run["id"])["spec"] == "The version check reads kaho.py.\n"
    assert _comments == []  # there is no issue to post on
    _approve(run["id"])
    assert runs.get(run["id"])["state"] == "merged"


def test_a_ci_fix_lists_what_keeps_it_from_low_risk_when_ci_did_not_run(
    merging: _GitHub,
) -> None:
    _Steps.triage = "fix"
    merging.ci = [("none", "")]
    run = runs.get(runs.start(_ci_autopilot(), "github-ci", FAILURE))
    assert run["state"] == "waiting_gate"
    assert run["merge_reasons"] == ["you merge every CI fix", "CI did not run"]


def test_a_ci_fix_whose_failed_commit_left_the_branch_does_not_start(
    published: list[str],
) -> None:
    _Steps.triage = "fix"
    run = runs.get(runs.start(_ci_autopilot(), "github-ci", {**FAILURE, "sha": "c" * 40}))
    assert run["state"] == "failed" and "is no longer on main" in run["error"]
    assert _Steps.calls == [] and published == []


@pytest.mark.parametrize(
    ("choice", "said"), [("flaky", "Flaky: "), ("outside", "Not in the code: ")]
)
def test_a_failure_the_code_did_not_cause_ends_without_a_fix(
    published: list[str], choice: str, said: str
) -> None:
    _Steps.triage = choice
    run = runs.get(runs.start(_ci_autopilot(), "github-ci", FAILURE))
    assert run["state"] == "declined" and run["outcome"].startswith(said)
    assert _Steps.calls == ["triage"]
    assert published == []


@pytest.mark.parametrize(
    "change",
    [{"repo": "o/other"}, {"issue_repo": "o/reports"}, {"paths": []}],
)
def test_another_repository_or_other_path_rules_turn_auto_approve_off(
    merging: _GitHub, change: dict[str, Any]
) -> None:
    entry = _autopilot(paths=["src/auth/*"])
    _auto_on(entry)
    assert store.update(entry["id"], change)["auto_merge"] == "off"
    # renaming does not
    _auto_on(entry)
    assert store.update(entry["id"], {"name": "x"})["auto_merge"] == "on"


def test_rejecting_a_merge_turns_auto_approve_off(merging: _GitHub) -> None:
    entry = _autopilot(paths=["fix.txt"])  # gated despite "on"
    _auto_on(entry)
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    runs.answer(run_id, {"step": "merge-gate", "answer": "reject"})
    assert store.get(entry["id"])["auto_merge"] == "off"


def test_an_autopilot_saved_with_shadow_mode_and_three_rule_boxes_still_loads_and_edits(
    merging: _GitHub,
) -> None:
    entry = _autopilot()
    entries = store.load()
    entries[0].pop("paths")
    entries[0].update(
        auto_merge="shadow", shadow_done=4, rules={"security": ["fix.txt"], "data": ["db/*"]}
    )
    store._save(entries)
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["gate"]["why"] == "path rule: fix.txt"
    updated = store.update(entry["id"], {"name": "renamed"})
    assert (updated["auto_merge"], updated["paths"]) == ("off", ["fix.txt", "db/*"])
    assert "shadow_done" not in updated and "rules" not in updated


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        ({"ci": [("fail", "boom"), ("pass", "")]}, "a CI fix changed the code after the review"),
        ({"ci": [("none", "")]}, "CI did not run"),
        ({"all_success": False}, "not every CI check succeeded"),
    ],
)
def test_with_auto_merge_on_ci_that_is_not_plainly_green_still_asks(
    merging: _GitHub, setup: dict[str, Any], why: str
) -> None:
    for k, v in setup.items():
        setattr(merging, k, v)
    entry = _autopilot()
    _auto_on(entry)
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert run["state"] == "waiting_gate" and merging.merged == []
    assert why in run["gate"]["why"]


def test_a_merge_approval_is_bound_to_its_pull_request_and_used_once(
    merging: _GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm.review import approvals

    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    payload = runs.merge_challenge(run_id)["payload"]
    forged = payload.replace("pr=5", "pr=6")
    monkeypatch.setattr(approvals, "take_challenge", lambda p: approvals.parse_payload(p))
    with pytest.raises(ValueError, match="different merge"):
        runs.merge_approve(run_id, {"payload": forged, "signature": "touch-id"})
    runs.merge_approve(run_id, {"payload": payload, "signature": "touch-id"})
    run = runs.get(run_id)
    assert run["state"] == "merged" and "merge_gate" not in run
    with pytest.raises(ValueError, match="not waiting"):
        runs.merge_approve(run_id, {"payload": payload, "signature": "touch-id"})


@pytest.mark.parametrize(
    ("pr_state", "state", "said"),
    [
        ("merged", "merged", "Pull request o/r#5 was merged on GitHub."),
        ("closed", "cancelled", "The run was cancelled (the pull request was closed on GitHub)."),
    ],
)
def test_a_run_waiting_to_merge_ends_when_its_pull_request_ends_on_github(
    merging: _GitHub, pr_state: str, state: str, said: str
) -> None:
    from duckterm.autopilot import api

    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    store.update(entry["id"], {"on": False})  # the watch still looks at its waiting runs
    api.tick()
    assert runs.get(run_id)["state"] == "waiting_gate"
    merging.pr_state = pr_state
    api.tick()
    run = runs.get(run_id)
    assert (run["state"], run["stage"], run["ended_at"] > 0) == (state, None, True)
    assert "merge_gate" not in run and merging.merged == []
    assert _comments[-1][2].split("\n")[0] == said
    with pytest.raises(ValueError, match="not waiting"):
        runs.merge_challenge(run_id)


def test_a_run_of_an_added_metaharness_that_changed_since_review_stops_before_cloning(
    published: list[str], tmp_path: Path
) -> None:
    from duckterm.autopilot import catalog
    from duckterm.kits import api as kits_api
    from duckterm.kits import plan as kit_plan

    root = tmp_path / "mine"
    (root / "automations").mkdir(parents=True)
    (root / "metaharness.toml").write_text(
        'manifest_version = 1\nname = "mine"\ndescription = "d"\nversion = "1.0.0"\n'
        '[[components]]\nkind = "automation"\npath = "automations/triage.json"\n'
    )
    triage = {"name": "triage", "inputs": {"issue": {}}, "steps": [{"id": "w", "wait": 1}]}
    triage["triggers"] = [{"type": "github-issue", "input": "issue"}]
    (root / "automations" / "triage.json").write_text(json.dumps(triage))
    kits_api._save_policies({"mine": {"scope": "all", "digest": kit_plan.kit_digest(root)}})
    catalog.set_added([{"name": "mine", "path": str(root)}])
    try:
        entry = _autopilot(flow="mine/triage")
        (root / "automations" / "planted.json").write_text("{}")
        run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
        assert run["state"] == "failed" and "changed since you reviewed it" in run["error"]
        assert not (runs.runs_root() / run["id"] / "repo").exists()
    finally:
        catalog.set_added([])


def test_an_unreadable_run_does_not_stop_the_merge_watch(merging: _GitHub) -> None:
    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    broken = runs.runs_root() / "broken-run"
    broken.mkdir()
    (broken / "autopilot.json").write_text("{not json")
    assert runs.waiting_merges() == [runs.runs_root() / run_id]


def test_approving_a_pull_request_already_merged_on_github_merges_nothing(
    merging: _GitHub,
) -> None:
    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    merging.pr_state = "merged"
    _approve(run_id)
    run = runs.get(run_id)
    assert (run["state"], run["merged_sha"], merging.merged) == ("merged", "m0", [])
    assert run["outcome"] == "merged on GitHub, outside this run"
    assert "was merged on GitHub" in _comments[-1][2]


def test_when_the_owner_merges_the_run_ends_at_green_ci_and_says_so_on_the_issue(
    merging: _GitHub,
) -> None:
    entry = _autopilot(merge_by="owner")
    run = runs.get(runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"}))
    assert (run["state"], run["outcome"]) == ("succeeded", "open for you to merge on GitHub")
    assert merging.merged == [] and "merge_gate" not in run
    assert "ready for the owner to merge" in _comments[-1][2]
    assert run["plan"][-2:] == ["pr", "ci"]


def test_a_pull_request_handed_to_an_agent_waits_in_the_outbox_until_delivered(
    merging: _GitHub,
) -> None:
    agent = {"key": "9e0f", "name": "release-dev"}
    entry = _autopilot(merge_by="agent", merge_agent=agent)
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    run = runs.get(run_id)
    assert (run["state"], run["stage"]) == ("running", "handoff") and "ended_at" not in run
    assert run["plan"][-1] == "handoff"
    [waiting] = runs.handoffs()
    assert (waiting["run_id"], waiting["key"], waiting["workspace"]) == (
        run_id,
        "9e0f",
        entry["workspace"],
    )
    assert "o/r#5" in waiting["text"] and "CI passed" in waiting["text"]
    runs.recover()  # a restart keeps it in the outbox
    assert runs.get(run_id)["stage"] == "handoff"
    runs.handed(run_id, "q-1")
    run = runs.get(run_id)
    assert (run["state"], run["outcome"], run["handoff"]["message_id"]) == (
        "succeeded",
        "handed to release-dev",
        "q-1",
    )
    assert runs.handoffs() == [] and merging.merged == []
    assert "handed over for merging" in _comments[-1][2]


def test_a_risky_pull_request_reaches_its_agent_only_after_touch_id(merging: _GitHub) -> None:
    agent = {"key": "9e0f", "name": "release-dev"}
    entry = _autopilot(merge_by="agent", merge_agent=agent, paths=["fix.txt"])
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    run = runs.get(run_id)
    assert (run["state"], run["gate"]["step"]) == ("waiting_gate", "merge-gate")
    assert run["gate"]["question"] == "Hand pull request #5 to release-dev to merge?"
    assert runs.handoffs() == []
    _approve(run_id)
    [waiting] = runs.handoffs()
    assert waiting["key"] == "9e0f"
    assert "owner approved handing it to you with Touch ID" in waiting["text"]
    assert "path rule: fix.txt" in waiting["text"]
    assert merging.merged == []


@pytest.mark.parametrize(
    ("merge_by", "folder"),
    [
        ({}, "autopilot"),
        (
            {"merge_by": "agent", "merge_agent": {"key": "9e0f", "name": "release-dev"}},
            "autopilot-handoff:release-dev",
        ),
        (
            {"merge_by": "agent", "merge_agent": {"key": "9e0f", "name": "dev\u202eved"}},
            "autopilot-handoff:",
        ),
    ],
)
def test_the_touch_id_challenge_says_whether_it_merges_or_hands_off_and_to_whom(
    merging: _GitHub, monkeypatch: pytest.MonkeyPatch, merge_by: dict[str, Any], folder: str
) -> None:
    from duckterm.review import approvals

    entry = _autopilot(paths=["fix.txt"], **merge_by)
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    payload = runs.merge_challenge(run_id)["payload"]
    assert approvals.parse_payload(payload)["folder"] == folder
    # an approval signed as one kind can't be spent on the other
    other = "autopilot-handoff:release-dev" if folder == "autopilot" else "autopilot"
    monkeypatch.setattr(approvals, "take_challenge", lambda p: approvals.parse_payload(p))
    forged = payload.replace(f"folder={folder}\n", f"folder={other}\n")
    with pytest.raises(ValueError, match="different merge"):
        runs.merge_approve(run_id, {"payload": forged, "signature": "touch-id"})


def test_a_hand_off_the_agent_cannot_receive_fails_the_run_with_why(merging: _GitHub) -> None:
    entry = _autopilot(merge_by="agent", merge_agent={"key": "gone", "name": "old-dev"})
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    runs.handed(run_id, None, "session not found")
    run = runs.get(run_id)
    assert run["state"] == "failed"
    assert run["error"] == "could not hand it to old-dev: session not found"


def test_a_run_keeps_when_each_stage_began_and_what_it_said_on_the_issue(
    merging: _GitHub,
) -> None:
    entry = _autopilot()
    run_id = runs.start(entry, "github-issue", {"number": 7, "title": "Row stuck"})
    _approve(run_id)
    run = runs.get(run_id)
    stages = [s["stage"] for s in run["stages"]]
    assert stages == ["publishing", "pr", "ci", "merge-gate", "merging", "merged"]
    assert all(isinstance(s["at"], int) for s in run["stages"])
    said = [(a["kind"], a["text"].split("\n")[0]) for a in run["activity"]]
    assert said[0][0] == "started" and said[1] == ("pr", "Opened pull request o/r#5.")
    assert said[-1] == ("merged", "Merged pull request o/r#5.")
    flow = ["triage", "spec", "spec-policy", "spec-gate", "build", "tests", "checks", "verdict"]
    assert run["plan"] == [*flow, "pr", "ci", "merge-gate", "merging"]


def test_today_counts_merges_by_when_they_merged_and_tokens_by_run_start(
    published: list[str],
) -> None:
    now = int(__import__("time").time() * 1000)
    for i, (state, started, ended, tokens) in enumerate(
        [
            ("merged", now, now, 1000),
            ("merged", now - 3 * 86_400_000, now, 5),  # started days ago, merged today
            ("merged", now - 3 * 86_400_000, now - 2 * 86_400_000, 7),
            ("failed", now, now, 250.5),
        ]
    ):
        meta = {"id": f"r{i}", "autopilot": "a1", "flow": "x", "state": state}
        meta.update(started_at=started, ended_at=ended, tokens=tokens)
        runs._write_meta(runs.runs_root() / f"r{i}", meta)
    summary = runs.summary()
    assert (summary["merged_today"], summary["tokens_today"]) == (2, 1250)


def test_a_new_autopilot_asks_about_the_default_paths_until_the_owner_edits_them() -> None:
    entry = _autopilot()
    assert entry["paths"] == list(store.DEFAULT_PATH_RULES)
    assert store.update(entry["id"], {"paths": [" docs/* ", "", "docs/*"]})["paths"] == ["docs/*"]
