"""A reviewed summary is durable; only actual broker delivery checkpoints the parent."""

import json
from types import SimpleNamespace

import pytest
from tests.runtime.test_agent_merges import source_memory
from tests.runtime.test_session_api import dispatch, enroll

from duckterm.core.session_api import APIError
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    monkeypatch.setenv("DUCKTERM_ORACLE", "off")
    history = HistoryStore(tmp_path / "history.sqlite")
    for key in ("parent", "child"):
        history.record(
            {
                "_id": key,
                "_ts": 1,
                "session_key": key,
                "event_type": "SessionStart",
                "test": True,
                "runtime": "claude-code",
                "session_id": key + "-native",
                "parent_session_key": "parent" if key == "child" else None,
            }
        )
        history.set_meta(key, name=key, group="work")
        enroll(history, key)
        history.record(
            {
                "_id": key + "-stop",
                "_ts": 2,
                "session_key": key,
                "session_id": key + "-native",
                "event_type": "Stop",
                "hook_event": True,
            }
        )
    history._conn.execute("UPDATE sessions SET launched = 1")
    history._conn.commit()
    server = Server(history=history)
    monkeypatch.setattr(server, "_maybe_refresh_progress", lambda key: None)
    supervisor = SimpleNamespace(running=True, last_owner_input_ms=0, visible_screen=lambda: "❯ ")
    monkeypatch.setattr(server.orchestrator, "get", lambda key: supervisor)

    async def stop(key):
        supervisor.running = False
        return True

    monkeypatch.setattr(server.orchestrator, "stop", stop)
    yield history, server, {"x-duckterm-token": server.token}
    history.close()


def send(rig, unique="one", keep=False, summary="  Summary — 🦆\n\nExact trailing space. \n"):
    _, server, auth = rig
    return dispatch(
        server,
        "POST",
        "/sessions/child/merge",
        auth,
        json.dumps({"summary": summary, "keepOpen": keep, "requestKey": unique}).encode(),
    )


def test_exact_text_idempotency_close_and_late_events(rig):
    h, server, auth = rig
    status, record = send(rig)
    assert status == 200, record
    assert record["checkpoint"] == "pending"
    assert h.checkpoints("parent") == []
    assert h.session("child")["state"] == "merged"
    assert h.session("child")["merged_into"] == "parent"
    assert send(rig)[1] == record
    note = h._conn.execute(
        "SELECT question FROM session_questions WHERE sender = 'owner'"
    ).fetchall()
    assert len(note) == 1 and note[0][0].startswith(record["summary"] + "\n\n")
    assert "SOURCE MEMORY: child" in note[0][0]
    assert send(rig, keep=True)[0] == 409
    for event in ("SessionStart", "PostToolUse", "SessionEnd"):
        h.record({"_id": event, "_ts": 10, "session_key": "child", "event_type": event})
        assert h.session("child")["state"] == "merged"
    assert dispatch(server, "POST", "/sessions/child/resume", auth)[0] == 400
    assert dispatch(server, "POST", "/sessions/child/restart", auth, b"{}")[0] == 409
    assert dispatch(server, "POST", "/snapshots/old/sessions/child/restore", auth)[0] == 409
    assert len(h.fork_merges.list("child", server._can_pin)) == 1
    assert len(h.fork_merges.list("parent", server._can_pin)) == 1


def test_oversized_transcript_returns_413_without_merging(rig, monkeypatch):
    from duckterm.runtimes.transcript_lines import RecordTooLarge

    history, server, _ = rig

    def oversized(*_args):
        yield {"role": "user", "text": "a valid record before the failure"}
        raise RecordTooLarge("oversized message")

    monkeypatch.setattr(server, "_progress_transcript", oversized)
    status, _ = send(rig)
    assert status == 413
    assert history.session("child")["state"] != "merged"
    assert history.checkpoints("parent") == []
    assert history._conn.execute("SELECT COUNT(*) FROM session_questions").fetchone()[0] == 0


def test_delivery_checkpoints_once_and_recovery(rig):
    h, server, _ = rig
    record = send(rig, keep=True)[1]
    mid = h._conn.execute("SELECT message_id FROM fork_merges").fetchone()[0]
    server._delivered("parent", [mid])
    server._delivered("parent", [mid])
    cps = h.checkpoints("parent")
    assert len(cps) == 1 and cps[0]["summary"] == record["summary"]
    assert h.fork_merges.status("child", record["id"], server._can_pin)["checkpoint"] == "created"
    send(rig, unique="two", keep=True, summary="Second merge")
    mid2 = h._conn.execute("SELECT message_id FROM fork_merges WHERE id LIKE '%:two'").fetchone()[0]
    # Crash after durable broker delivery, before the checkpoint callback.
    h.session_api.mark_delivered([mid2])
    h.fork_merges.refresh_checkpoints()
    assert len(h.checkpoints("parent")) == 2
    assert h.session("child")["state"] != "merged"


def test_cancelled_or_undelivered_notes_never_checkpoint(rig):
    h, server, auth = rig
    record = send(rig, keep=True)[1]
    assert h.checkpoints("parent") == []
    dispatch(server, "DELETE", "/broadcasts/" + record["id"], auth)
    status = h.fork_merges.status("child", record["id"], server._can_pin)
    assert status["delivery"] == "cancelled" and status["checkpoint"] == "not created"
    assert h.checkpoints("parent") == []


def test_prepared_retry_survives_broker_crash_without_duplicate(rig, monkeypatch):
    h, server, _ = rig
    original = h.session_api.owner_message

    def fail_after_save(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("crash after enqueue")

    monkeypatch.setattr(h.session_api, "owner_message", fail_after_save)
    assert send(rig)[0] == 500
    assert send(rig, keep=True)[0] == 409
    monkeypatch.setattr(h.session_api, "owner_message", original)
    assert send(rig)[0] == 200
    assert (
        h._conn.execute("SELECT count(*) FROM session_questions WHERE sender = 'owner'").fetchone()[
            0
        ]
        == 1
    )


def test_deleted_parent_and_unsupported_runtime(rig):
    h, server, auth = rig
    h._conn.execute("UPDATE sessions SET runtime = 'generic' WHERE session_key = 'parent'")
    h._conn.commit()
    preview = dispatch(server, "GET", "/sessions/child/merge", auth)[1]
    assert preview["parent"]["priorityDelivery"] is False
    assert send(rig, keep=True)[1]["delivery"] == "inbox only"
    h.delete_session("parent")
    assert h.session("child")["parent_session_key"] is None
    preview = dispatch(server, "GET", "/sessions/child/merge", auth)[1]
    assert not preview["allowed"] and preview["parent"] is None
    assert h.session("child")["merged_into"] == "parent"
    assert h.fork_merges.list("child", server._can_pin)[0]["parentDeleted"] is True


def test_owner_only_and_invalid_requests(rig):
    h, server, _ = rig
    for method, suffix in (("GET", "merge"), ("GET", "merges"), ("POST", "merge")):
        assert dispatch(server, method, "/sessions/child/" + suffix, {}, b"{}")[0] == 401
    for req in (
        {},
        {"summary": "a", "keepOpen": "false", "requestKey": "x"},
        {"summary": "a", "keepOpen": False, "requestKey": "../x"},
    ):
        with pytest.raises(APIError):
            h.fork_merges.prepare("child", req, server._can_pin)
    assert h._conn.execute("SELECT count(*) FROM fork_merges").fetchone()[0] == 0


def test_merge_back_remains_parent_only_when_general_merge_is_available(rig):
    h, server, auth = rig
    code, preview = dispatch(server, "GET", "/sessions/child/merge", auth)
    assert code == 200 and preview["parent"]["key"] == "parent"
    # The parent-only route never accepts an arbitrary destination override.
    code, _ = dispatch(
        server,
        "POST",
        "/sessions/child/merge",
        auth,
        json.dumps(
            {"target": "other", "summary": "Reviewed", "keepOpen": True, "requestKey": "x"}
        ).encode(),
    )
    assert code == 400
    assert h._conn.execute("SELECT count(*) FROM fork_merges").fetchone()[0] == 0
    assert h._conn.execute("SELECT count(*) FROM session_questions").fetchone()[0] == 0
    code, _ = dispatch(server, "GET", "/sessions/parent/merge", auth)
    assert code == 404


def test_stop_failure_retries_same_note_and_blocks_resume(rig, monkeypatch):
    h, server, auth = rig

    async def fail(key):
        raise OSError("stop failed")

    monkeypatch.setattr(server.orchestrator, "stop", fail)
    assert send(rig)[0] == 500
    assert dispatch(server, "POST", "/sessions/child/resume", auth)[0] == 400
    assert dispatch(server, "POST", "/sessions/child/restart", auth, b"{}")[0] == 409

    async def stop(key):
        return True

    monkeypatch.setattr(server.orchestrator, "stop", stop)
    assert send(rig)[0] == 200
    assert h.session("child")["state"] == "merged"


def test_pointer_overhead_is_validated_before_saving_merge_intent(rig):
    h, _, _ = rig
    assert send(rig, summary="x" * 16384)[0] == 413
    assert h._conn.execute("SELECT count(*) FROM fork_merges").fetchone()[0] == 0
    assert h._conn.execute("SELECT count(*) FROM session_questions").fetchone()[0] == 0


def test_fork_close_waits_for_a_real_turn_end(rig):
    h, _, _ = rig
    h.record(
        {
            "_id": "new-turn",
            "_ts": 3,
            "session_key": "child",
            "session_id": "child-native",
            "event_type": "UserPromptSubmit",
            "hook_event": True,
        }
    )
    code, result = send(rig)
    assert code == 200 and result["closeState"] == "waiting_for_turn"
    assert h.session("child")["state"] != "merged"


def test_old_pending_message_recovers_without_rewriting_body(rig):
    h, server, _ = rig
    unique, summary = "legacy", "Original legacy handoff"
    key = "merge:child:" + unique
    h._conn.execute(
        "INSERT INTO fork_merges (id,child,parent,summary,keep_open,created_at) "
        "VALUES (?,'child','parent',?,1,1)",
        (key, summary),
    )
    h._conn.commit()
    mid = h.session_api.owner_message(
        "parent", summary, request_key=key, priority=True, merged_from="child"
    )
    code, result = send(rig, unique=unique, summary=summary, keep=True)
    assert code == 200 and result["id"] == key
    assert (
        h._conn.execute("SELECT question FROM session_questions WHERE id=?", (mid,)).fetchone()[0]
        == summary
    )
    assert h._conn.execute("SELECT count(*) FROM session_questions").fetchone()[0] == 1


def test_fork_revision_reference_is_bound_to_preview_not_latest_at_send(rig):
    h, server, auth = rig
    h.set_progress("child", json.dumps({"revision_id": "reviewed", "summary": "First summary"}), 3)
    preview = dispatch(server, "GET", "/sessions/child/merge", auth)[1]
    assert preview["memory"]["summaryRevision"] == "reviewed"
    body = {
        "summary": preview["summary"],
        "summaryRevision": "reviewed",
        "keepOpen": True,
        "requestKey": "versioned",
    }
    h.set_progress("child", json.dumps({"revision_id": "newer", "summary": "Later summary"}), 4)
    code, _ = dispatch(server, "POST", "/sessions/child/merge", auth, json.dumps(body).encode())
    assert code == 409
    assert h._conn.execute("SELECT count(*) FROM fork_merges").fetchone()[0] == 0
    body["summaryRevision"] = "newer"
    body["summary"] = "Reviewed later summary"
    code, receipt = dispatch(
        server, "POST", "/sessions/child/merge", auth, json.dumps(body).encode()
    )
    assert code == 200 and receipt["summaryRevision"] == "newer"
    assert send(rig, unique="legacy-text", keep=True)[1]["summaryRevision"] is None


def test_merge_back_carries_fork_memory_and_recent_conversation(rig, monkeypatch):
    # The summary and a memory pointer answered 22% of a merge-back exam on a
    # real fork; the parent did not follow the pointer (2026-11-28).
    from duckterm import memory_reconcile
    from duckterm.persistence.saved_state import memory_scope

    h, server, auth = rig
    items = [
        {
            "id": f"i{n}",
            "kind": "decision",
            "text": f"Decision {n}: " + "gate runs " * 40,
            "refs": [],
        }
        for n in range(40)
    ]
    h._conn.execute(
        "INSERT INTO digest_items (id,session_key,bucket,text,status,created_at,updated_at) "
        "VALUES ('items','child',?,?,'active',1,1)",
        (
            memory_reconcile.BUCKET,
            json.dumps(
                {"format": "memory_items_v1", "scope_hash": memory_scope("child"), "items": items}
            ),
        ),
    )
    h._conn.commit()
    server.digests.merge("child", [{"bucket": "learnings", "text": "Port 4391 is the test"}], [], 1)
    transcript = [
        {"role": "user", "text": "Duckterm session capability:\nRead the instruction file."},
        {"role": "user", "text": "Build it later. Finish basic autopilot first."},
        {"role": "assistant", "text": "Parked the console; building spec gates."},
    ]
    monkeypatch.setattr(server, "_progress_transcript", lambda source, sup: transcript)
    summary = "Fork built spec gates."
    h.set_progress("child", json.dumps({"summary": summary}), 3)
    h.add_checkpoint(
        checkpoint_id="c1",
        session_key="child",
        label="auto",
        summary=summary,
        record={},
        markdown_path=None,
        created_at=3,
    )
    preview = dispatch(server, "GET", "/sessions/child/merge", auth)[1]
    assert preview["summary"].count(summary) == 1
    code, record = send(rig, summary=preview["summary"], keep=True)
    assert code == 200, record
    packet = h._conn.execute(
        "SELECT question FROM session_questions WHERE sender = 'owner'"
    ).fetchone()[0]
    memory, outside = source_memory(packet)
    assert memory["saved_items"] == [f"[decision] {item['text']}" for item in items]
    assert memory["older_notes"] == ["[learnings] Port 4391 is the test"]
    assert [m["text"] for m in memory["recent_conversation"]] == [
        "Build it later. Finish basic autopilot first.",
        "Parked the console; building spec gates.",
    ]
    assert "Decision 0" not in outside
    assert len(packet.encode()) > 16384
    assert (
        packet.index(summary)
        < packet.index("SAVED MEMORY FROM SOURCE")
        < packet.index("SOURCE MEMORY:")
    )


def test_fork_memory_is_read_only_for_a_valid_undelivered_merge(rig, monkeypatch):
    import duckterm.agent_merges as agent_merges

    h, server, auth = rig
    reads = []

    async def saved_memory(server, key):
        reads.append(key)
        return ""

    monkeypatch.setattr(agent_merges, "saved_memory", saved_memory)
    bad = json.dumps({"summary": "S", "keepOpen": True}).encode()
    assert dispatch(server, "POST", "/sessions/child/merge", auth, bad)[0] == 400
    assert reads == []
    assert send(rig, unique="once", keep=True)[0] == 200
    assert reads == ["child"]
    assert send(rig, unique="once", keep=True)[0] == 200  # retry of a delivered merge
    assert reads == ["child"]
