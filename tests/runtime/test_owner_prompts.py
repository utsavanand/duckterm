"""Questions an agent puts to the owner through its own tool become Oracle
"choice" notes, for every harness that declares one (B16, 2026-10-01). The
payloads are real: Codex 0.155.1 from the owner's database, Copilot CLI
1.0.62 from a probe with a logging hook."""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from tests.runtime.test_oracle import CODEX_EMPTY
from tests.runtime.test_session_api import dispatch

from duckterm.core.relay import choices_from
from duckterm.mobile import push
from duckterm.persistence.history import HistoryStore
from duckterm.runtimes.codex import CodexRuntime
from duckterm.server import Server

CODEX_ASK = {
    "questions": [
        {
            "title": "May I push fix/message-transcript-cache and fix/fork-child-identity to the "
            "public utsavanand/duckterm repository and open PRs? Both gates are green.",
            "options": ["Yes, publish both branches and open PRs", "No, keep both local"],
        }
    ]
}
COPILOT_RAW = {
    "sessionId": "4b2dc93a-3efa-45f7-8c65-dc0bbd7793c4",
    "timestamp": 1790846696910,
    "cwd": "/tmp/cp",
    "toolName": "ask_user",
    "toolArgs": {
        "message": "Pick a colour",
        "requestedSchema": {
            "properties": {
                "colour": {
                    "type": "string",
                    "title": "Colour",
                    "oneOf": [{"const": "Red", "title": "Red"}, {"const": "Blue", "title": "Blue"}],
                    "default": "Red",
                }
            }
        },
    },
}
# Codex 0.155.1 with a question queued, captured live (the timer after
# "1 question" comes and goes); the input box below is empty.
CODEX_QUEUED = (
    "• Queued follow-up inputs\n"
    "\x1b[2m  ? \x1b[0;1m\x1b[38;5;6m1 question\x1b[0m\n"
    "\x1b[2m    shift + ← to answer\x1b[0m\n" + CODEX_EMPTY
)


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    history = HistoryStore(tmp_path / "db.sqlite")
    for key, runtime in [("ui", "codex"), ("cp", "copilot"), ("cc", "claude-code")]:
        history.record(
            {
                "_id": key,
                "_ts": 1,
                "event_type": "SessionStart",
                "session_key": key,
                "test": True,
                "runtime": runtime,
            }
        )
        history.set_meta(key, name=key, group="Duckterm")
    yield Server(history=history)
    history.close()


def choices(server, key):
    notes = dispatch(server, "GET", "/relay", {"x-duckterm-token": server.token})[1]["notes"]
    return [(n["status"], n["questions"]) for n in notes if n["session_key"] == key]


def event(key, event_type, **extra):
    return {"event_type": event_type, "session_key": key, **extra}


def test_codex_question_is_a_note_until_a_prompt_is_submitted(server) -> None:
    ask = {"tool_name": "request_user_input_async", "tool_input": CODEX_ASK}
    server.bus.publish(event("ui", "PreToolUse", **ask))
    # The tool returns at once and the agent carries on; the question stays.
    server.bus.publish(event("ui", "PostToolUse", **ask))
    server.bus.publish(event("ui", "PreToolUse", tool_name="Bash"))
    server.bus.publish(event("ui", "Stop"))
    question = CODEX_ASK["questions"][0]
    assert choices(server, "ui") == [
        ("open", [{"question": question["title"], "options": question["options"]}])
    ]
    assert dispatch(server, "GET", "/relay/count", {"x-duckterm-token": server.token})[1] == {
        "open": 1
    }  # Needs you

    answer = f"> {question['title']}\n\nYes, publish both branches and open PRs"
    server.bus.publish(event("ui", "UserPromptSubmit", prompt=answer))
    assert [status for status, _ in choices(server, "ui")] == ["handled"]


def session_row(server, key):
    rows = dispatch(server, "GET", "/sessions", {"x-duckterm-token": server.token})[1]
    return next(s for s in rows["sessions"] if s["session_key"] == key)


def test_codex_working_past_its_question_is_not_waiting_until_its_turn_ends(server) -> None:
    # On the owner's Mac each tool call after a queued Codex question flipped
    # the agent busy -> waiting, and the Mac app alerted every time.
    ask = {"tool_name": "request_user_input_async", "tool_input": CODEX_ASK}
    server.bus.publish(event("ui", "PreToolUse", **ask))
    server.bus.publish(event("ui", "PostToolUse", **ask))
    server.bus.publish(event("ui", "PreToolUse", tool_name="Bash"))
    row = session_row(server, "ui")
    assert row["state"] == "busy"
    assert "waiting_for" not in row

    server.bus.publish(event("ui", "Stop"))
    row = session_row(server, "ui")
    assert row["state"] == "waiting"
    assert row["waiting_for"] == {
        "label": "Question",
        "reason": "May I push fix/message-transcript-cache and fix/fork-child-identity to "
        "the public…",
    }


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        (
            {
                "kind": "choice",
                "questions": [
                    {
                        "question": "Provisioning a GCE VM starts a monthly bill. Which size? "
                        "(Both include a static IP.)",
                        "options": ["e2-medium", "e2-small"],
                    }
                ],
            },
            {"label": "Question", "reason": "Which size?"},
        ),
        (
            {"kind": "question", "question": "Decide the five open items. Two block release."},
            {"label": "Question", "reason": "Decide the five open items."},
        ),
        (
            {"kind": "question", "question": "Shall I shrink the existing 24.8 MB?"},
            {"label": "Question", "reason": "Shall I shrink the existing 24.8 MB?"},
        ),
        (
            {
                "kind": "question",
                "question": "Use token ghp_abcdefghijklmnopqrstuvwxyz0123456789 for the push?",
            },
            {"label": "Question", "reason": "Use token <redacted> for the push?"},
        ),
        (
            {"kind": "approval", "tool": "Bash", "detail": "git push origin main"},
            {"label": "Approve", "reason": "Run git push origin main"},
        ),
    ],
)
def test_a_desktop_alert_says_what_is_asked(note, expected) -> None:
    assert push.waiting_for(note) == expected


def test_an_alert_names_the_approval_an_agent_is_stuck_on_over_a_newer_question(server) -> None:
    note = {"session_key": "cc", "name": "cc", "folder": "Duckterm", "runtime": "codex"}
    server.relay.add(
        {**note, "kind": "approval", "created_at": 1000, "tool": "Bash", "detail": "npm test"}
    )
    server.relay.add(
        {
            **note,
            "kind": "question",
            "urgency": "blocked",
            "created_at": 2000,
            "question": "Which branch?",
            "options": [],
        }
    )
    assert push.waiting_for(server._alerting_note("cc")) == {
        "label": "Approve",
        "reason": "Run npm test",
    }


def test_a_question_note_closes_when_the_agent_carries_on(server) -> None:
    note = server.relay.add(
        {
            "session_key": "cc",
            "name": "cc",
            "folder": "Duckterm",
            "runtime": "claude-code",
            "kind": "question",
            "urgency": "blocked",
            "created_at": 1000,
            "question": "Shall I send it to the architect?",
            "options": [],
        }
    )
    server.bus.publish(event("cc", "Stop"))
    # A sub-agent still running is not the agent carrying on.
    server.bus.publish(event("cc", "PreToolUse", tool_name="Bash", agent_id="child"))
    assert note["status"] == "open"
    server.bus.publish(event("cc", "PreToolUse", tool_name="Bash"))
    assert (note["status"], note["moved_on"]) == ("handled", True)
    assert session_row(server, "cc")["state"] == "busy"


def test_copilot_question_from_the_hook_payload_closes_when_answered(server) -> None:
    server.bus.publish(
        event("cp", "PreToolUse", tool_name="ask_user", tool_input=COPILOT_RAW["toolArgs"])
    )
    assert choices(server, "cp") == [
        ("open", [{"question": "Pick a colour", "options": ["Red", "Blue"]}])
    ]
    server.bus.publish(event("cp", "PostToolUse", tool_name="ask_user"))  # Copilot waits
    assert [status for status, _ in choices(server, "cp")] == ["handled"]


def test_a_tool_another_harness_uses_to_ask_is_not_a_question_here(server) -> None:
    server.bus.publish(
        event("cc", "PreToolUse", tool_name="request_user_input_async", tool_input=CODEX_ASK)
    )
    assert choices(server, "cc") == []


@pytest.mark.parametrize(
    ("tool_input", "expected"),
    [
        (CODEX_ASK, [(CODEX_ASK["questions"][0]["title"], CODEX_ASK["questions"][0]["options"])]),
        (
            {"questions": [{"title": "Which session did you stop?"}]},
            [("Which session did you stop?", [])],
        ),
        (COPILOT_RAW["toolArgs"], [("Pick a colour", ["Red", "Blue"])]),
        (json.dumps(COPILOT_RAW["toolArgs"]), [("Pick a colour", ["Red", "Blue"])]),
        (
            {
                "message": "Ship?",
                "requestedSchema": {"properties": {"go": {"enum": ["yes", "no"]}}},
            },
            [("Ship?", ["yes", "no"])],
        ),
        (
            {
                "questions": [
                    {"question": "Merge?", "options": [{"label": "Yes"}, {"label": "Hold"}]}
                ]
            },
            [("Merge?", ["Yes", "Hold"])],
        ),
        (None, []),
    ],
)
def test_choices_from_each_harness_shape(tool_input, expected) -> None:
    assert choices_from(tool_input) == expected


def test_a_queued_codex_question_keeps_oracle_from_typing() -> None:
    """Anything submitted while it's queued discards it (checked on Codex
    0.155.1), so Oracle's reminder must wait like it does for a draft."""
    codex = CodexRuntime()
    assert codex.prompt_is_empty(CODEX_EMPTY)
    assert not codex.prompt_is_empty(CODEX_QUEUED)
    assert not codex.prompt_is_empty(CODEX_QUEUED.replace("1 question", "1 question · 7s"))


def test_the_hook_forwards_copilots_tool_args(tmp_path) -> None:
    if not shutil.which("jq"):
        pytest.skip("jq unavailable")
    binary = tmp_path / "bin"
    binary.mkdir()
    capture = tmp_path / "payload"
    curl = binary / "curl"
    curl.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['CAPTURE']).write_text(sys.argv[sys.argv.index('-d') + 1])\n"
    )
    curl.chmod(0o700)
    script = Path(__file__).parents[2] / "src/duckterm/hooks/duckterm-hook.sh"
    subprocess.run(
        ["bash", str(script), "PreToolUse", "copilot"],
        input=json.dumps(COPILOT_RAW),
        text=True,
        capture_output=True,
        check=True,
        env={
            **os.environ,
            "PATH": str(binary) + os.pathsep + os.environ["PATH"],
            "DUCKTERM_INTERNAL": "",
            "DUCKTERM_HOME": str(tmp_path),
            "DUCKTERM_URL": "http://127.0.0.1:49111",
            "CAPTURE": str(capture),
        },
    )
    deadline = time.time() + 5  # the event post runs in the background
    while not capture.exists() and time.time() < deadline:
        time.sleep(0.05)
    payload = json.loads(capture.read_text())
    assert (payload["tool_name"], payload["tool_input"]) == ("ask_user", COPILOT_RAW["toolArgs"])


def ask_codex(server, title, options):
    tool_input = {"questions": [{"title": title, "options": options}]}
    server.bus.publish(
        event("ui", "PreToolUse", tool_name="request_user_input_async", tool_input=tool_input)
    )


def open_questions(server, key="ui"):
    return [q["question"] for status, qs in choices(server, key) if status == "open" for q in qs]


def test_queued_codex_questions_each_get_a_note_and_close_one_by_one(server) -> None:
    """main-qa, PR #185: a second question asked before the first was answered
    was dropped. Codex 0.155.1 queues both ("? 2 questions") and submits each
    answer on its own, leaving the rest queued."""
    ask_codex(server, "Pick a colour", ["Red", "Blue"])
    ask_codex(server, "Pick a size", ["Small", "Large"])
    ask_codex(server, "Pick a colour", ["Red", "Blue"])  # a repeat adds nothing
    assert open_questions(server) == ["Pick a colour", "Pick a size"]

    server.bus.publish(event("ui", "UserPromptSubmit", prompt="> Pick a colour\n\nRed"))
    assert open_questions(server) == ["Pick a size"]
    assert dispatch(server, "GET", "/relay/count", {"x-duckterm-token": server.token})[1] == {
        "open": 1
    }


def test_any_other_prompt_discards_every_queued_codex_question(server) -> None:
    ask_codex(server, "Pick a colour", ["Red", "Blue"])
    ask_codex(server, "Pick a size", ["Small", "Large"])
    server.bus.publish(event("ui", "UserPromptSubmit", prompt="Never mind, ship it"))
    assert open_questions(server) == []
