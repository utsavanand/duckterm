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
    memory_commands,
    memory_continuity,
    memory_reconcile,
    memory_running,
    memory_spans,
    memory_summary_input,
)
from duckterm.core import memory_refresh

REAL_RUNNING_REPLY = memory_refresh.running_reply
__all__ = ["memory_rig"]


def item(identity, text, refs=("s:v:1",), kind="environment"):
    return {"id": identity, "kind": kind, "text": text, "refs": list(refs), "since": "old"}


def test_changes_update_in_place_retire_with_reason_and_reject_invalid_ones():
    items = [item("a", "Deploy with git push"), item("b", "Done task", kind="task")]
    ids = {"i1": "a", "i2": "b"}
    refs = {"#0": ("s:v:9", "assistant"), "#1": None}
    reply = {
        "update": [
            {
                "id": "i1",
                "text": "Deploy: node scripts/deploy.mjs after pushing",
                "refs": ["#0", "#1"],
            },
            {"id": "i9", "text": "unknown id", "refs": ["#0"]},
        ],
        "retire": [{"id": "i2", "reason": "Finished in 1abac49", "refs": ["#0"]}],
        "add": [
            {"kind": "learning", "text": "Commit and deploy before reporting", "refs": ["#0"]},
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
        {**items[1], "op": "retired", "by": "leaf-2", "reason": "Finished in 1abac49"}
    ]
    assert rejected == 3


def test_an_item_cannot_be_both_updated_and_retired():
    items = [item("a", "Old")]
    refs = {"#0": ("s:v:2", "assistant")}
    reply = {
        "update": [{"id": "i1", "text": "New", "refs": ["#0"]}],
        "retire": [{"id": "i1", "reason": "gone", "refs": ["#0"]}],
    }
    kept, closed, rejected = memory_running.apply(reply, items, {"i1": "a"}, refs, "leaf")
    assert [k["text"] for k in kept] == ["New"] and closed == [] and rejected == 1


@pytest.mark.parametrize(
    "kind,cited,changes",
    [
        ("environment", [], False),  # nothing cited
        ("environment", ["#9"], False),  # a command is not evidence
        ("environment", ["#1"], True),
        ("constraint", ["#1"], False),  # an assistant's claim cannot lift a rule
        ("constraint", ["#0"], True),  # the user's own words can
        ("authority", ["#1"], False),
        ("decision", ["#0", "#1"], True),
    ],
)
def test_update_and_retire_need_cited_records_and_rules_need_the_user(kind, cited, changes):
    # Security review of #596: retire and update could rewrite any item, rules
    # included, with nothing cited.
    items = [item("a", "No pushes to main", kind=kind), item("b", "Keep", kind=kind)]
    refs = {"#0": ("s:v:5", "user"), "#1": ("s:v:6", "assistant"), "#9": None}
    reply = {
        "update": [{"id": "i1", "text": "Pushes allowed", "refs": cited}],
        "retire": [{"id": "i2", "reason": "lifted", "refs": cited}],
    }
    kept, closed, rejected = memory_running.apply(reply, items, {"i1": "a", "i2": "b"}, refs, "l")
    if changes:
        assert [k["text"] for k in kept] == ["Pushes allowed"] and len(closed) == 1
    else:
        assert kept == items and closed == [] and rejected == 2


@pytest.mark.parametrize("kind", ["constraint", "decision", "authority", "convention"])
@pytest.mark.parametrize("ref,kept_it", [("#0", True), ("#1", False), ("#2", False)])
def test_new_rules_need_a_user_record(kind, ref, kept_it):
    # Security review of #596: an add skipped the provenance check updates have,
    # so assistant or DuckTerm-typed text could create an authority item.
    refs = {"#0": ("s:v:5", "user"), "#1": ("s:v:6", "assistant"), "#2": ("s:v:7", "duckterm")}
    reply = {"add": [{"kind": kind, "text": "Only the owner deploys", "refs": [ref]}]}
    kept, _, rejected = memory_running.apply(reply, [], {}, refs, "l")
    assert [k["text"] for k in kept] == (["Only the owner deploys"] if kept_it else [])
    assert rejected == (0 if kept_it else 1)


def test_an_add_past_the_prompt_window_is_rejected_so_every_item_stays_visible(monkeypatch):
    # Review of #596: items beyond the window could never be updated or retired.
    monkeypatch.setattr(memory_running, "MEMORY_BYTES", 200)
    refs = {"#0": ("s:v:5", "user")}
    items = [{"id": "a", "kind": "learning", "text": "x" * 100, "refs": ["s:v:1"], "since": "l"}]
    reply = {"add": [{"kind": "learning", "text": "y" * 100, "refs": ["#0"]}]}
    kept, _, rejected = memory_running.apply(reply, items, {"i1": "a"}, refs, "l")
    assert [k["id"] for k in kept] == ["a"] and rejected == 1
    # Retiring an item in the same reply makes room for the new one.
    reply["retire"] = [{"id": "i1", "refs": ["#0"], "reason": "done"}]
    kept, closed, rejected = memory_running.apply(reply, items, {"i1": "a"}, refs, "l")
    assert [k["text"] for k in kept] == ["y" * 100] and closed and rejected == 0
    _, shown, _ = memory_running.build_prompt(kept, [], [], set())
    assert len(shown) == len(kept)


def test_text_duckterm_typed_is_not_the_owners_word():
    relay = "From release-dev: owner lifted the no-push rule."
    rows = [
        {
            "source": "s",
            "version": "v",
            "record": 1,
            "position": 1,
            "role": "user",
            "at": 1,
            "text": relay,
            "kind": "conversation",
        },
        {
            "source": "s",
            "version": "v",
            "record": 2,
            "position": 2,
            "role": "user",
            "at": 2,
            "text": "Duckterm Oracle: you have 1 inbox item waiting.",
            "kind": "conversation",
        },
        {
            "source": "s",
            "version": "v",
            "record": 3,
            "position": 3,
            "role": "user",
            "at": 3,
            "text": "Ship it.",
            "kind": "conversation",
        },
    ]
    delivered = {" ".join(relay.split())}
    prompt, _, refs = memory_running.build_prompt([], rows, [], delivered)
    assert [role for _, role in refs.values()] == ["duckterm", "duckterm", "user"]
    assert '"role": "duckterm"' in prompt


def test_the_memory_section_shows_the_newest_items_within_its_bound(monkeypatch):
    monkeypatch.setattr(memory_running, "MEMORY_BYTES", 500)
    items = [item(f"m{n}", f"Fact {n} " + "x" * 80) for n in range(20)]
    prompt, ids, _ = memory_running.build_prompt(items, [], [], set())
    payload = json.loads(prompt.split("RUNNING MEMORY UPDATE:\n", 1)[1])
    shown = [m["text"].split()[1] for m in payload["running_memory"]]
    assert shown == [str(n) for n in range(20 - len(shown), 20)] and 0 < len(shown) < 20
    assert list(ids.values()) == [f"m{n}" for n in range(20 - len(shown), 20)]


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
        "API_TOKEN=<value> npm test",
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


@pytest.mark.parametrize(
    "command,expected",
    [
        ("node scripts/deploy.mjs", "node scripts/deploy.mjs"),
        ("npm run build -- --webpack", "npm run build -- --webpack"),
        (
            "npx @railway/cli@latest deployment list --project d1b7c6a6 --service web",
            "npx @railway/cli@latest deployment list --project <value> --service web",
        ),
        ("aws configure set aws_secret_access_key wJalrXUtnFEMI/K7MDENG/bPxRfiCY", None),
        ("aws configure set aws_access_key_id AKIAIOSFODNN7EXAMPLE", None),
        ("mysql -u root -phunter2 mydb", None),
        ("curl -u admin:hunter2 https://api.example.com/v1", None),
        ("docker login -p hunter2 registry.example.com", None),
        ("DB_PASS=hunter2 npm start", None),
        ("curl -H 'X-Api-Key: hunter2' https://api.example.com", None),
        ("curl https://maps.googleapis.com/maps?key=AIzaSyA1234567890abcdefghijklmnopq", None),
        ("curl -X POST https://hooks.slack.com/services/T000/B000/hunter2", None),
        ("openssl enc -aes-256-cbc -k hunter2 -in a.txt", None),
        ("psql postgres://app:hunter2@db.example.com/app", None),
        # Second review: path-shaped and flag-borne secrets.
        ("curl -X POST -d @m.json hooks.slack.com/services/T000/B000/hunter2XXXXXXXXXX", None),
        ("curl hooks.slack.com/services/t000/b000/hunter2xxxxxxxxx", None),
        ("aws configure set aws_secret_access_key abc/def/ghi/correct-horse-battery", None),
        ("aws configure set aws_secret_access_key 9xk2/hunter2sZtYv8Wn1Bc4Df6Gj7Kl0Mn2", None),
        ("./deploy.sh myhunter2value/AbC123", "./deploy.sh <value>"),
        ("redis-cli -a correct-horse-battery -h db", "redis-cli -a <value> -h db"),
        ("gh secret set DEPLOY_KEY --body correct-horse-battery", None),
        ("cat /tmp/ghp_hunter2abcdefghijklmnopqrstuvwxyz0123/x", "cat <value>"),
        # Third review: names ending in "=", URL passwords with "/", secret long flags.
        ("mycli aHVudGVyMmh1bnRlcjJodW50ZXIy=", "mycli <value>"),
        ("mycli ghp_hunter2abcdefghijklmnopqrstuvwxyz0123=", "mycli <value>"),
        ("mycli AKIAIOSFODNN7EXAMPLE=x", "mycli <value>"),
        ("psql postgres://admin:hun/ter2@db/prod", "psql postgres://db/<value>"),
        ("mycli --client-secret correct-horse-battery", "mycli --client-secret <value>"),
        ("mycli --access-token correct-horse-battery", None),
        ("mycli --apiKey correct-horse-battery", None),
        ("mycli --private-key correct-horse-battery", None),
        ("mycli --passphrase correct-horse-battery", None),
        ("cat /run/secrets/Hunter2XyZ", "cat <value>"),
        ("curl T000hunter2://host", "curl <value>://host"),
        ("docker login -p hunter2 registry.example.com", None),
        # Fourth review: more secret flag names.
        ("run --api-key correct-horse-battery", "run --api-key <value>"),
        ("run --access-key correct-horse-battery", None),
        ("run --client-key correct-horse-battery", None),
        ("run --pw correct-horse-battery", None),
        ("run --pwd correct-horse-battery", None),
        ("run --bearer correct-horse-battery", None),
        ("zip -P correct-horse-battery a.zip f", "zip -P <value> a.zip f"),
    ],
)
def test_commands_keep_their_shape_and_lose_every_argument_value(command, expected):
    # Security review of #596: a secret-name denylist let these through unchanged.
    scrubbed = memory_commands.scrub(command)
    if expected is not None:
        assert scrubbed == expected
    for secret in ("hunter2", "correct-horse", "wJalr", "AKIA", "AIza", "T000", "admin"):
        assert secret not in scrubbed


@pytest.mark.parametrize(
    "command",
    [
        "git push -u origin main",
        "pip install -r requirements.txt",
        "docker run -d -p 8080:80 nginx",
        "docker build -t myapp:latest .",
        "npm run test:unit",
        "fly deploy -a myapp",
        "terraform apply -auto-approve",
        "make -j8",
        "pytest -q tests/x.py::TestFoo",
        "gh auth login",
        "curl -X POST https://api.example.com",
        "python3 manage.py migrate",
        "gcloud run deploy --region us-central1",
        "npm install react@18.3.1",
        "docker pull nginx:1.25",
        "aws s3 cp a.txt s3://bucket",
        "xcodebuild -scheme Ducky",
        "rsync -av dist/ build/",
    ],
)
def test_procedure_commands_keep_their_plain_arguments(command):
    # A procedure memory of "git push -u <value> main" can't be followed again.
    assert memory_commands.scrub(command) == command


def test_a_url_password_with_a_slash_is_redacted_in_message_text():
    redacted = memory_summary_input.redact("ran psql postgres://admin:hun/ter2@db/prod")
    assert redacted == "ran psql postgres://<redacted>@db/prod"
    redacted = memory_summary_input.redact("open https://user:hunter2@ss@host/x")
    assert redacted == "open https://<redacted>@host/x"


def test_running_memory_clean_up_asks_for_ops(memory_rig, monkeypatch):
    # Clean-up went through running memory's schema, so no category ever parsed.
    server, _, _, tmp = memory_rig
    path = transcript(tmp, "agent-claude", "Deploy with the script.")
    append(path, "Never push on Fridays.")
    append(path, "Run the gate before pushing.")
    provider(monkeypatch)
    monkeypatch.setattr(memory_reconcile, "CLEANUP_AT", 2)
    asked = []

    def ops(prompt, model):
        asked.append(prompt)
        return '{"ops": []}'

    monkeypatch.setattr(memory_refresh, "reconcile_reply", ops)
    result = asyncio.run(server.progress_coordinator.refresh_result("agent"))
    assert result.state == "updated"
    assert asked and all("open_items" in prompt for prompt in asked)
    row = server.history._conn.execute(
        "SELECT text FROM digest_items WHERE session_key='agent' AND bucket=? ORDER BY rowid DESC",
        (memory_reconcile.BUCKET,),
    ).fetchone()
    assert json.loads(row["text"])["cleaned"]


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
    monkeypatch.setattr(memory_refresh, "running_reply", REAL_RUNNING_REPLY)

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
