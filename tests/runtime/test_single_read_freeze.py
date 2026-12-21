"""A checkpoint retains the live conversation from the read it summarizes."""

import asyncio

import pytest
from test_checkpoint_plan import submit
from test_checkpoint_window import model_provider
from test_maintained_progress import append
from test_memory import memory_rig, transcript

from duckterm import (
    checkpoint_plan,
    checkpoint_settings,
    memory_checkpoint,
    memory_continuity,
    memory_sources,
)
from duckterm.core.session_api import APIError
from duckterm.persistence.saved_state import current_revision

__all__ = ["memory_rig"]


def switch(server, runtime, native_id):
    binding = {"runtime": runtime, "native_id": native_id, "generation": native_id}
    server.history.set_harness_identity(
        "agent", runtime, None, None, control={"native_binding": binding}
    )


def conversations(captured):
    return [s for s in captured["memory_sources"] if s["kind"] == "conversation"]


def live(captured):
    return next(s for s in conversations(captured) if s.get("current"))


def counted(monkeypatch):
    real = memory_sources.read_native
    reads = []

    def counting(key, source, *, retain=False):
        reads.append((source["native_id"], source.get("snapshot") is not None, retain))
        return real(key, source, retain=retain)

    monkeypatch.setattr(memory_sources, "read_native", counting)
    return reads, real


async def freeze(server):
    captured = await server.progress_coordinator.capture("agent")
    return await memory_checkpoint.freeze(server, "agent", captured, checkpoint_settings.load())


def checkpoint(server):
    row = server.history.session("agent")
    return asyncio.run(server._create_checkpoint("agent", row, "manual"))


@pytest.mark.parametrize("runtime", ["claude-code", "codex"])
def test_checkpoint_reads_each_conversation_once(memory_rig, monkeypatch, runtime):
    server, _, _, tmp = memory_rig
    model_provider(monkeypatch)
    transcript(tmp, "agent-claude", "first decision")
    checkpoint(server)
    switch(server, runtime, "agent-next")
    transcript(tmp, "agent-next", "second decision", runtime)
    reads, real = counted(monkeypatch)

    frozen = asyncio.run(freeze(server))

    # The older generation is verified from its retained copy; the live one is
    # retained by the same read that produced its records.
    assert sorted(reads) == [("agent-claude", True, True), ("agent-next", False, True)]
    source = live(frozen)
    assert [r["text"] for r in source["records"]] == ["second decision"]
    plain = {k: source[k] for k in ("id", "kind", "runtime", "native_id", "path", "cwd")}
    again = real("agent", plain, retain=True)
    assert (source["snapshot"], source["records_sha256"]) == (
        again["snapshot"],
        again["records_sha256"],
    )


def test_warm_search_cache_neither_skips_retention_nor_receives_snapshots(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    path = transcript(tmp, "agent-claude", "first decision")
    append(path, "second decision")
    asyncio.run(server.memory.operate("agent", "search", {"q": ["decision"]}))
    assert server.memory.cache["agent"]
    reads, _ = counted(monkeypatch)

    frozen = asyncio.run(freeze(server))

    assert reads == [("agent-claude", False, True)]
    assert live(frozen)["snapshot"]
    cached = [v for v in server.memory.cache["agent"].values()]
    assert cached and not any("snapshot" in v for v in cached)

    async def ordinary():
        captured = await server.progress_coordinator.capture("agent")
        return await memory_continuity.capture(server, "agent", captured)

    assert "snapshot" not in live(asyncio.run(ordinary()))


def test_capture_outside_checkpoints_retains_nothing(memory_rig):
    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "first decision")

    async def run():
        captured = await server.progress_coordinator.capture("agent")
        return await memory_continuity.capture(server, "agent", captured)

    assert "snapshot" not in live(asyncio.run(run()))
    assert not list(memory_sources.directory("agent").glob("*.records"))


def disk_full(*_args, **_kwargs):
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("earlier_copy", [False, True])
def test_failed_retention_fails_an_unselected_checkpoint(memory_rig, monkeypatch, earlier_copy):
    server, _, _, tmp = memory_rig
    calls, _ = model_provider(monkeypatch)
    path = transcript(tmp, "agent-claude", "first decision")
    if earlier_copy:
        checkpoint(server)
        append(path, "second decision")
    revision = current_revision(server.history.session("agent"))
    before = len(calls)
    monkeypatch.setattr(memory_sources, "_retain_records", disk_full)

    with pytest.raises(APIError, match="Conversation could not be read or retained") as error:
        asyncio.run(freeze(server))
    assert error.value.status == 409
    update = checkpoint(server)["record"]["summary_update"]
    assert (update["state"], update["reason"], update["diagnostic"]) == (
        "failed",
        "source_changed",
        "freeze:memory_conflict",
    )
    assert current_revision(server.history.session("agent")) == revision
    assert len(calls) == before


@pytest.mark.parametrize("earlier_copy", [False, True])
def test_failed_retention_saves_no_selected_checkpoint(memory_rig, monkeypatch, earlier_copy):
    server, _, _, tmp = memory_rig
    calls, _ = model_provider(monkeypatch)
    path = transcript(tmp, "agent-claude", "first decision")
    if earlier_copy:
        checkpoint(server)
    append(path, "second decision")
    saved = len(server.history.checkpoints("agent"))
    before = len(calls)
    monkeypatch.setattr(memory_sources, "_retain_records", disk_full)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        return await submit(server, plan, 1)

    status, receipt = asyncio.run(run())
    assert (status, receipt["state"], receipt["error"]) == (
        409,
        "failed",
        "checkpoint_source_changed",
    )
    assert len(server.history.checkpoints("agent")) == saved
    assert len(calls) == before


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("damage", ["missing", "altered"])
def test_damaged_earlier_copy_is_a_gap_whether_or_not_cached(memory_rig, monkeypatch, warm, damage):
    server, _, _, tmp = memory_rig
    model_provider(monkeypatch)
    transcript(tmp, "agent-claude", "first decision")
    checkpoint(server)
    switch(server, "claude-code", "agent-next")
    transcript(tmp, "agent-next", "second decision")
    if warm:
        asyncio.run(server.memory.operate("agent", "search", {"q": ["decision"]}))
    (copy,) = memory_sources.directory("agent").glob("*.records")
    if damage == "missing":
        copy.unlink()
    else:
        copy.write_bytes(copy.read_bytes().replace(b"first", b"forged"))

    frozen = asyncio.run(freeze(server))

    # Read fresh, the damaged copy never stands in for verified evidence.
    assert [s["native_id"] for s in conversations(frozen)] == ["agent-next"]
    assert [g["id"] for g in frozen["memory_gaps"]] == [
        memory_sources.identity("agent", "claude-code", "agent-claude")
    ]
