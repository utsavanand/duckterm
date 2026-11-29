"""Running memory: one call per chunk updates procedures, facts and open work."""

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_maintained_progress import append
from test_memory import memory_rig, transcript
from test_memory_spans import provider

from duckterm import (
    editions,
    memory_commands,
    memory_continuity,
    memory_reconcile,
    memory_running,
    memory_spans,
)

__all__ = ["memory_rig"]


def item(identity, text, refs=("s:v:1",), kind="environment"):
    return {"id": identity, "kind": kind, "text": text, "refs": list(refs), "since": "old"}


def test_changes_update_in_place_retire_with_reason_and_reject_invalid_ones():
    items = [item("a", "Deploy with git push"), item("b", "Lock after activity", kind="decision")]
    ids = {"i1": "a", "i2": "b"}
    refs = {"#0": "s:v:9", "#1": None}
    reply = {
        "update": [
            {
                "id": "i1",
                "text": "Deploy: node scripts/deploy.mjs after pushing",
                "refs": ["#0", "#1"],
            },
            {"id": "i9", "text": "unknown id"},
        ],
        "retire": [{"id": "i2", "reason": "Lock removed in 1abac49", "refs": ["#0"]}],
        "add": [
            {"kind": "constraint", "text": "Commit and deploy before reporting", "refs": ["#0"]},
            {"kind": "not_a_kind", "text": "rejected"},
            {"kind": "constraint", "text": "x" * 400},
        ],
    }
    kept, closed, rejected = memory_running.apply(reply, items, ids, refs, "leaf-2")
    assert [k["text"] for k in kept] == [
        "Deploy: node scripts/deploy.mjs after pushing",
        "Commit and deploy before reporting",
    ]
    # Updated items keep their id and earlier evidence; commands are not citable records.
    assert kept[0]["id"] == "a" and kept[0]["refs"] == ["s:v:1", "s:v:9"]
    assert kept[0]["since"] == "leaf-2" and kept[1]["refs"] == ["s:v:9"]
    assert closed == [
        {**items[1], "op": "retired", "by": "leaf-2", "reason": "Lock removed in 1abac49"}
    ]
    assert rejected == 3


def test_an_item_cannot_be_both_updated_and_retired():
    items = [item("a", "Old")]
    reply = {"update": [{"id": "i1", "text": "New"}], "retire": [{"id": "i1", "reason": "gone"}]}
    kept, closed, rejected = memory_running.apply(reply, items, {"i1": "a"}, {}, "leaf")
    assert [k["text"] for k in kept] == ["New"] and closed == [] and rejected == 1


def test_commands_come_from_claude_and_codex_with_secrets_removed(tmp_path):
    claude = tmp_path / "claude.jsonl"

    def bash(identity, command):
        return {"type": "tool_use", "id": identity, "name": "Bash", "input": {"command": command}}

    lines = [
        {"timestamp": "2026-11-01T10:00:00Z", "message": {"content": [
            bash("t1", "node scripts/deploy.mjs"),
            bash("t2", "cat README.md"),
            bash("t3", "API_TOKEN=abc123 npm test"),
        ]}},
        {"timestamp": "2026-11-01T10:00:05Z", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t1"},
            {"type": "tool_result", "tool_use_id": "t2"},
            {"type": "tool_result", "tool_use_id": "t3", "is_error": True},
        ]}},
    ]  # fmt: skip
    claude.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    runs = list(memory_commands.runs(claude, "claude-code"))
    assert [(c, ok) for c, _, ok in runs] == [
        ("node scripts/deploy.mjs", True),
        ("cat README.md", True),
        ("API_TOKEN=abc123 npm test", False),
    ]
    codex = tmp_path / "codex.jsonl"
    call = (
        'text(await tools.exec_command({cmd:"npm run build -- --webpack",max_output_tokens:100}));'
    )
    lines = [
        {"timestamp": "2026-11-01T10:00:00Z", "type": "response_item",
         "payload": {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": call}},
        {"timestamp": "2026-11-01T10:00:09Z", "type": "response_item",
         "payload": {"type": "custom_tool_call_output", "call_id": "c1",
                     "output": [{"type": "input_text", "text": '{"exit_code":0}'}]}},
    ]  # fmt: skip
    codex.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    assert [(c, ok) for c, _, ok in memory_commands.runs(codex, "codex")] == [
        ("npm run build -- --webpack", True)
    ]
    start = int(datetime(2026, 11, 1, 10, tzinfo=UTC).timestamp() * 1000)
    rows = [{"source": "s", "at": start}, {"source": "s", "at": start + 60_000}]
    sources = [{"id": "s", "runtime": "claude-code", "native_id": "n", "path": str(claude)}]
    found = memory_commands.in_window("agent", sources, rows)
    assert [c["text"] for c in found] == [
        "node scripts/deploy.mjs",
        "API_TOKEN=<redacted> npm test",
    ]


@pytest.mark.parametrize(
    "command,kept",
    [
        ("node scripts/deploy.mjs", True),
        ("git push origin main", True),
        ("git status --short", False),
        ("python3 - <<'PY'\nprint(1)\nPY", False),
        ("for i in 1 2; do curl x; done", False),
        ("sqlite3 ~/.duckterm/db.sqlite '.tables'", False),
        ("TEST_DATABASE_URL=postgres://x npm test", True),
    ],
)
def test_reads_edits_loops_and_duckterm_state_are_not_procedures(command, kept):
    assert memory_commands.routine_kind(command) is kept


def test_checkpoint_with_running_memory_writes_episodic_spans_then_updates_memory(
    memory_rig, monkeypatch
):
    server, _, _, tmp = memory_rig
    path = transcript(tmp, "agent-claude", "Deploy with the script, never by hand.")
    append(path, "Understood.")
    calls, _ = provider(monkeypatch)
    span_reply = __import__("duckterm.server", fromlist=["summarize"]).summarize
    running_prompts = []

    def generate(prompt, **kwargs):
        if "RUNNING MEMORY UPDATE:" in prompt:
            running_prompts.append(prompt)
            assert kwargs.get("schema") == memory_running.REPLY_SCHEMA
            change = {"kind": "constraint", "text": "Deploy with the script.", "refs": ["#0"]}
            return SimpleNamespace(text=json.dumps({"update": [], "retire": [], "add": [change]}))
        return span_reply(prompt, **kwargs)

    monkeypatch.setattr("duckterm.server.summarize", generate)
    server.edition = editions.EditionConfig(
        server.edition.name, server.edition.features | {"running_memory"}
    )

    async def run():
        result = await server.progress_coordinator.refresh_result("agent")
        assert result.state == "updated"
        captured = await server.progress_coordinator.capture("agent")
        captured = await memory_continuity.capture(server, "agent", captured)
        scope = captured["source"]["scope_hash"]
        first = memory_spans.original_rows(captured)[0]
        return memory_reconcile.latest(server.digests, "agent", scope), first

    saved, first = asyncio.run(run())
    assert any("items is always an empty list" in c for c in calls)
    assert len(running_prompts) == 1
    payload = json.loads(running_prompts[0].split("RUNNING MEMORY UPDATE:\n", 1)[1])
    assert payload["running_memory"] == []
    assert payload["records"][0]["text"] == "Deploy with the script, never by hand."
    assert saved["writer"] == "running_memory"
    assert [i["text"] for i in saved["items"]] == ["Deploy with the script."]
    assert saved["items"][0]["refs"] == [memory_spans.full_ref(first)]
