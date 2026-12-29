import asyncio
import hashlib

import pytest
from test_memory import memory_rig, transcript

from duckterm import memory_continuity, memory_spans
from duckterm.core.session_api import APIError
from duckterm.persistence import saved_state

__all__ = ["memory_rig"]


def tool_events(server, count):
    for n in range(count):
        server.history.record(
            {
                "_id": f"tool-{n}",
                "_ts": 2 + n,
                "session_key": "agent",
                "event_type": "PostToolUse",
                "tool_name": "Bash",
                "tool_response": {"stdout": f"marker-{n} output"},
                "test": True,
            }
        )


def test_a_checkpoint_hashes_each_event_text_once(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "First owner instruction")
    tool_events(server, 12)
    real = hashlib.sha256
    hashed = []

    def counted(data=b"", **kwargs):
        hashed.append(bytes(data))
        return real(data, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", counted)
    cp = asyncio.run(server._create_checkpoint("agent", server.history.session("agent"), "manual"))
    assert cp["record"]
    # The catalog version and the handoff row hash are two formulas over the same
    # text; main hashed it once per stage, about 15 times.
    assert [sum(b"marker-7 " in data for data in hashed)] == [2]
    assert saved_state._remembered.get() is None


def test_remembered_derivations_equal_fresh_ones(memory_rig):
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "First owner instruction")
    tool_events(server, 6)

    async def derive():
        captured = await server.progress_coordinator.capture("agent")
        captured = await memory_continuity.capture(server, "agent", captured)
        return (
            server.memory.catalog("agent"),
            memory_spans.original_rows(captured),
            memory_spans.boundary(captured),
            memory_spans.boundary(captured, empty=True),
        )

    async def twice_remembered():
        with saved_state.derived_once():
            await derive()
            return await derive()

    assert asyncio.run(twice_remembered()) == asyncio.run(derive())


def test_an_event_recorded_while_materializing_still_fails_capture(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "First owner instruction")
    tool_events(server, 2)
    real = server.memory.materialize
    event = {"_id": "late", "_ts": 99, "session_key": "agent", "event_type": "Stop", "test": True}

    async def run():
        loop = asyncio.get_running_loop()

        def late(catalog):
            result = real(catalog)
            # Queued ahead of this thread's result, so it lands between the reads.
            loop.call_soon_threadsafe(server.history.record, event)
            return result

        monkeypatch.setattr(server.memory, "materialize", late)
        captured = await server.progress_coordinator.capture("agent")
        with saved_state.derived_once():
            await memory_continuity.capture(server, "agent", captured)

    with pytest.raises(APIError, match="Memory records changed during capture"):
        asyncio.run(run())
