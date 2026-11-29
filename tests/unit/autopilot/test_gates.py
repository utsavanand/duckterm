"""A run on the built-in flow stops at its spec gate with no sandbox when the
spec policy asks for one, and carries on from the owner's answer in a new one.
The kit runner and the kit's policy script are real; the sandbox, gateway and
model steps are fakes."""

import hashlib
import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from duckterm.autopilot import executor, runs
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
    qa_fail_once = False
    diffs: list[bool] = []  # per review: the diff file matches its stated hash

    def __init__(self, box: Any, dirs: executor.RunDirs, token: str, branch: str) -> None:
        self.box = box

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
        if step == "triage":
            (out / "questions.md").write_text("Ready: the row and its toggle are named.\n")
            structured["verdict"] = self.triage
        if step == "spec":
            (out / "spec.md").write_text(
                SPEC + "\n" * (self.calls.count("spec") if self.vary else 1)
            )
            (out / "classification.json").write_text(json.dumps(self.classification))
        if step == "build":
            (Path(cwd) / "fix.txt").write_text("fixed\n")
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
        return runner.ProcessResult(0, json.dumps(body), "")


def _diff_matches(prompt: str, project: Path) -> bool:
    inputs = json.loads(prompt.split("root):\n", 1)[1].split("\nWrite each file", 1)[0])
    diff = inputs["diff"]
    data = (project / diff["path"]).read_bytes()
    return bool(data) and hashlib.sha256(data).hexdigest() == diff["sha256"]


class _Gateway:
    minted: list[int] = []

    def __init__(self, **_: Any) -> None:
        self.name = "gw"

    def ensure(self, **_: Any) -> None:
        pass

    def mint(self, run_id: str, *, budget: int, ttl: float) -> str:
        self.minted.append(budget)
        return "tok"

    def usage(self, token: str) -> dict[str, float]:
        return {"used": 1_000_000.5}

    def revoke(self, token: str) -> None:
        pass


class _Box:
    live = 0

    def __init__(self) -> None:
        self.name = "box"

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


@pytest.fixture
def published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    source = tmp_path / "source"
    source.mkdir()
    git = ["git", "-C", str(source), "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(source)], check=True)
    (source / "README.md").write_text("hello\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [*git, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], check=True
    )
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
    _Steps.classification = {**ROUTINE, "security": {"level": "touches", "areas": ["auth"]}}
    out: list[str] = []
    monkeypatch.setattr(runs, "_publish", lambda root, meta, *_: out.append(meta["id"]))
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
