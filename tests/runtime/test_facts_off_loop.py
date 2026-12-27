"""Checkpoint capture hashes event history in a worker, not on the loop."""

import asyncio
import threading

from test_checkpoint_window import model_provider
from test_memory import memory_rig, transcript

from duckterm.core import saved_progress

__all__ = ["memory_rig"]


def scans(monkeypatch):
    """Record, for each event-history scan, whether the loop ran while it did."""
    real = saved_progress.event_source
    seen = []

    def watched(conn, key, end=None, *, work_only=False):
        if conn.in_transaction:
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
    seen, loop = scans(monkeypatch)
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
