"""Checkpoint capture hashes event history in a worker, not on the loop."""

import asyncio
import sqlite3
import threading

import pytest
from test_checkpoint_window import model_provider
from test_memory import memory_rig, transcript
from test_memory_spans import capture, provider

from duckterm import memory_spans
from duckterm.core import saved_progress

__all__ = ["memory_rig"]


def scans(monkeypatch, owner):
    """Record, for each event-history scan, whether the loop ran while it did."""
    real = saved_progress.event_source
    seen = []

    def watched(conn, key, end=None, *, work_only=False):
        if conn is owner and conn.in_transaction:
            seen.append("locked")
        else:
            ran = threading.Event()
            loop.call_soon_threadsafe(ran.set)
            # On the loop's thread this callback cannot run until the scan returns.
            seen.append("loop ran" if ran.wait(2) else "loop blocked")
        return real(conn, key, end, work_only=work_only)

    monkeypatch.setattr(saved_progress, "event_source", watched)
    loop = asyncio.new_event_loop()
    return seen, loop


def test_checkpoint_capture_leaves_the_loop_free_during_event_scans(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    model_provider(monkeypatch)
    transcript(tmp, "agent-claude", "first decision")
    seen, loop = scans(monkeypatch, server.history._conn)
    row = server.history.session("agent")
    try:
        result = loop.run_until_complete(server._create_checkpoint("agent", row, "manual"))
    finally:
        loop.close()

    assert result["record"]["summary_update"]["state"] == "updated"
    # Capture reads before and after the transcript; the save's own check stays
    # under its write lock, where moving it would break the check-and-write.
    assert seen == ["loop ran", "loop ran", "locked"]


def test_worker_facts_equal_loop_facts(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "first decision")
    coordinator = server.progress_coordinator
    asyncio.run(coordinator.capture("agent"))

    assert asyncio.run(coordinator.read_facts("agent")) == coordinator.facts("agent")
    assert asyncio.run(coordinator.read_facts("missing")) is None


def test_an_event_recorded_during_capture_still_fails_it(memory_rig, monkeypatch):
    # The worker's connection sees only committed rows; an event the loop
    # records between capture's two reads must still be seen by the second.
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "first decision")
    coordinator = server.progress_coordinator
    real = coordinator.read_facts
    reads = []

    async def then_record(key):
        facts = await real(key)
        if not reads:
            event = {"_id": "late", "_ts": 9, "session_key": "agent", "event_type": "PostToolUse"}
            server.history.record({**event, "tool_name": "Bash"})
        reads.append(facts)
        return facts

    monkeypatch.setattr(coordinator, "read_facts", then_record)

    assert asyncio.run(coordinator.capture("agent")) is None
    assert reads[0]["events"]["count"] + 1 == reads[1]["events"]["count"]


@pytest.mark.parametrize("writer", ["owner-record", "external-update", "external-delete"])
def test_a_write_after_the_worker_snapshot_rejects_span_reuse(memory_rig, monkeypatch, writer):
    # perf-dev's review of fd12b61e: write_span reused the old leaf on a stale
    # worker hash, and no locked save runs on that path to catch it.
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "First owner instruction")
    provider(monkeypatch)
    coordinator = server.progress_coordinator

    async def run():
        frozen = await capture(server)
        lower = memory_spans.boundary(frozen, empty=True)
        first, _ = await coordinator.write_span("agent", frozen, lower)
        assert first.state == "updated"
        started = asyncio.Event()
        resume = threading.Event()
        real = saved_progress.event_source
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()

        def held(conn, key, *args, **kwargs):
            result = real(conn, key, *args, **kwargs)
            if threading.get_ident() != loop_thread:
                loop.call_soon_threadsafe(started.set)
                assert resume.wait(5)
            return result

        monkeypatch.setattr(saved_progress, "event_source", held)
        task = asyncio.create_task(coordinator.write_span("agent", frozen, lower))
        try:
            await asyncio.wait_for(started.wait(), 3)
            if writer == "owner-record":
                event = {"_id": "late", "_ts": 9, "session_key": "agent", "test": True}
                server.history.record({**event, "event_type": "PostToolUse", "tool_name": "Bash"})
            else:
                other = sqlite3.connect(server.history.path)
                try:
                    if writer == "external-update":
                        payload = '{"event_type":"SessionStart","session_key":"agent","note":"x"}'
                        other.execute(
                            "UPDATE events SET payload_json=? WHERE id='agent'", (payload,)
                        )
                    else:
                        other.execute("DELETE FROM events WHERE id='agent'")
                    other.commit()
                finally:
                    other.close()
            assert coordinator.facts("agent") != frozen["facts"]
        finally:
            resume.set()
        outcome, _ = await task
        assert (outcome.state, outcome.reason) == ("failed", "source_changed")

    asyncio.run(run())


def test_uncommitted_owner_writes_are_hashed_on_the_owner_connection(memory_rig):
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "First instruction")
    conn = server.history._conn
    conn.execute("BEGIN")
    try:
        payload = '{"event_type":"SessionStart","session_key":"agent","note":"uncommitted"}'
        conn.execute("UPDATE events SET payload_json=? WHERE id='agent'", (payload,))
        expected = server.progress_coordinator.facts("agent")
        assert asyncio.run(server.progress_coordinator.read_facts("agent")) == expected
    finally:
        conn.rollback()
