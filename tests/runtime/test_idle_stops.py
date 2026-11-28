"""Opt-in stopping never substitutes age or low CPU for a safe completed turn."""

import asyncio
import json
import threading
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from tests.runtime.test_restarts import hook, rig
from tests.runtime.test_session_api import dispatch

from duckterm import editions
from duckterm.core.orchestrator import SessionSupervisor
from duckterm.core.session_api import APIError
from duckterm.idle_stops import (
    IDLE_SECONDS,
    IdleStops,
    Notices,
    Preferences,
    scheduled_work_clear,
    simple_process_tree,
)
from duckterm.runtimes.codex import CodexRuntime

__all__ = ["rig"]


@pytest.fixture
def idle_rig(rig, monkeypatch, tmp_path):
    server, sup, screen, calls = rig
    server.edition = editions.EditionConfig("full", server.edition.features | {"idle_stopping"})
    sup._last_output = 0.0
    sup._last_input = 0.0
    sup._idle_stopping = False
    sup._preparing = False
    sup._byte_subs = set()
    sup._write_lock = threading.RLock()
    sup._input_queue = None
    sup.runtime = CodexRuntime()
    sup.cwd = server.history.session("a")["cwd"]
    sup.claim_idle_stop = lambda stamp: SessionSupervisor.claim_idle_stop(sup, stamp)
    server.idle_stops.preferences = Preferences(tmp_path / "idle.json")
    server.idle_stops.notices = Notices(tmp_path / "notices.json")

    async def stop(key):
        calls.append(("stop", key))
        sup.running = False
        return True

    monkeypatch.setattr(server.orchestrator, "stop", stop)
    monkeypatch.setattr("duckterm.idle_stops.process_tree_clear", AsyncMock(return_value=True))
    return server, sup, calls


def test_preferences_default_off_atomic_and_corrupt_fail_closed(tmp_path):
    path = tmp_path / "prefs.json"
    prefs = Preferences(path)
    assert prefs.values == {}
    prefs.save("a", True)
    prefs.save("b", True)
    prefs.save("a", False)
    assert Preferences(path).values == {"a": False, "b": True}
    path.write_text("{broken")
    bad = Preferences(path)
    assert bad.values == {} and bad.error
    with pytest.raises(APIError):
        bad.save("a", True)
    assert path.read_text() == "{broken"


def test_opt_in_deadline_exact_lifecycle_and_server_restart_grace(idle_rig):
    server, sup, calls = idle_rig

    async def run():
        await hook(server)
        assert not await server.idle_stops.check("a", now=0)
        server.idle_stops.configure("a", {"enabled": True})
        assert not await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS - 1)
        restarted = IdleStops(server)
        restarted.preferences = server.idle_stops.preferences
        assert not await restarted.check("a", now=IDLE_SECONDS + 10)
        assert await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert calls == [("stop", "a")]
        assert server.history.session("a")["state"] == "stopped"
        assert server.history.session_id_for("a")
        assert not sup._idle_stopping
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS * 2)

    asyncio.run(run())


@pytest.mark.parametrize(
    "change",
    [
        "input",
        "output",
        "busy",
        "viewer",
        "disable",
        "approval",
        "background",
        "identity",
        "child",
        "draft",
    ],
)
def test_activity_and_unverified_work_keep_running(idle_rig, monkeypatch, change):
    server, sup, calls = idle_rig

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        if change == "input":
            sup._last_input = 10
        elif change == "output":
            sup._last_output = 10
        elif change == "busy":
            server.history.set_state("a", "busy", now=3)
        elif change == "viewer":
            sup._byte_subs.add(object())
        elif change == "disable":
            server.idle_stops.configure("a", {"enabled": False})
        elif change == "approval":
            monkeypatch.setattr(
                server.approvals, "pending", lambda: [SimpleNamespace(session_key="a")]
            )
        elif change == "background":
            monkeypatch.setattr(
                server.history, "background_tasks", lambda key: [{"status": "running"}]
            )
        elif change == "identity":
            monkeypatch.setattr(
                server.history,
                "native_identity",
                lambda key: {"status": "contested", "native_id": None},
            )
        elif change == "child":
            monkeypatch.setattr(
                "duckterm.idle_stops.process_tree_clear", AsyncMock(return_value=False)
            )
        else:
            monkeypatch.setattr(server.restarts, "draft_free", AsyncMock(return_value=False))
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert calls == []

    asyncio.run(run())


@pytest.mark.parametrize(
    "race", ["event", "input", "output", "schedule", "disable_reenable", "replacement"]
)
def test_probes_cannot_stop_a_changed_session(idle_rig, monkeypatch, race):
    server, sup, calls = idle_rig

    async def probe(_):
        if race == "event":
            server.idle_stops.observe({"session_key": "a", "event_type": "PreToolUse"})
        elif race == "input":
            sup._last_input += 1
        elif race == "output":
            sup._last_output += 1
        elif race == "schedule":
            await hook(server, event_type="PreToolUse", tool_name="CronCreate")
            await hook(server, background_tasks=[])
        elif race == "disable_reenable":
            server.idle_stops.configure("a", {"enabled": False})
            server.idle_stops.configure("a", {"enabled": True})
        else:
            monkeypatch.setattr(server.orchestrator, "get", lambda key: object())
        return True

    monkeypatch.setattr("duckterm.idle_stops.process_tree_clear", probe)

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert calls == []

    asyncio.run(run())


def test_process_tree_unknown_children_or_cycles_fail_closed():
    assert simple_process_tree("10 1 /bin/sh\n11 10 /bin/codex", 10, "codex")
    assert not simple_process_tree("10 1 /bin/codex\n11 10 /bin/node", 10, "codex")
    assert not simple_process_tree("10 11 /bin/sh\n11 10 /bin/codex", 10, "codex")
    assert not simple_process_tree("10 1 /bin/bash", 10, "codex")
    assert not simple_process_tree("malformed", 10, "codex")


def test_claim_loses_to_input_queue_and_rejects_later_input(idle_rig):
    _, sup, _ = idle_rig
    sup._input_queue = asyncio.Queue()
    sup._input_queue.put_nowait((b"x", None))
    assert not sup.claim_idle_stop((0, 0, 0))
    sup._input_queue.get_nowait()
    assert sup.claim_idle_stop((0, 0, 0))
    assert not SessionSupervisor._write_input(sup, "new task")
    assert not SessionSupervisor._write_bytes(sup, b"x")
    assert not sup.claim_idle_stop((0, 0, 0))


def test_api_is_owner_only_and_validates_values(idle_rig):
    server, _, _ = idle_rig
    headers = {"x-duckterm-token": server.token}

    def request(method, body=None, auth=True):
        return dispatch(
            server,
            method,
            "/sessions/a/idle-stop",
            headers if auth else {},
            json.dumps(body).encode() if body is not None else b"",
        )

    assert request("POST", {"enabled": True}, auth=False)[0] == 401
    assert request("POST", {"enabled": "yes"})[0] == 400
    status, body = request("POST", {"enabled": True})
    assert status == 200 and body["enabled"] is True and body["minutes"] == 30
    assert request("GET")[1]["enabled"] is True


def test_missing_transcript_never_stops(idle_rig, monkeypatch):
    server, sup, calls = idle_rig
    monkeypatch.setattr(sup.runtime, "can_resume_unambiguously", lambda **kw: False)

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert not calls

    asyncio.run(run())


def test_disable_still_requires_exact_resume(idle_rig, monkeypatch):
    server, _, _ = idle_rig
    server.idle_stops.configure("a", {"enabled": True})
    server.idle_stops.configure("a", {"enabled": False})
    resume = AsyncMock(return_value=(200, {}))
    monkeypatch.setattr(server, "_resume_session_locked", resume)
    asyncio.run(server._resume_session("a"))
    resume.assert_awaited_once_with("a", exact=True)


def test_http_input_arriving_during_probe_invalidates_stop(idle_rig, monkeypatch):
    from tests.runtime.test_session_api import Writer

    server, _, calls = idle_rig
    queued = []
    monkeypatch.setattr(server, "_input_locked", AsyncMock())

    async def probe(_):
        queued.append(asyncio.create_task(server._input(Writer(), "a", b'{"text":"hello"}')))
        await asyncio.sleep(0)
        return True

    monkeypatch.setattr("duckterm.idle_stops.process_tree_clear", probe)

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        await asyncio.gather(*queued)
        assert not calls

    asyncio.run(run())


def test_claim_does_not_block_event_loop_on_worker_write(idle_rig):
    _, sup, _ = idle_rig
    acquired, release = threading.Event(), threading.Event()

    def hold():
        with sup._write_lock:
            acquired.set()
            release.wait(5)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert acquired.wait(1)
        assert not sup.claim_idle_stop((0, 0, 0))
    finally:
        release.set()
        worker.join(2)


def test_idle_native_status_does_not_reset_deadline(idle_rig):
    server, _, _ = idle_rig

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        server.idle_stops.observe(
            {"event_type": "NativeStatus", "native_state": "idle", "session_key": "a"}
        )
        assert await server.idle_stops.check("a", now=IDLE_SECONDS)

    asyncio.run(run())


@pytest.mark.parametrize("pending", ["subagent", "inbox", "restart", "archive", "checkpoint"])
def test_other_pending_work_prevents_stop(idle_rig, monkeypatch, pending):
    server, _, calls = idle_rig

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        if pending == "subagent":
            server.history._conn.execute(
                "INSERT INTO subagents (agent_id, session_key, state, started_at) "
                "VALUES ('child', 'a', 'running', 1)"
            )
        elif pending == "inbox":
            server.history._conn.execute(
                "INSERT INTO session_questions (id, sender, recipient, sender_name, root, "
                "question, status, created_at, expires_at, idempotency_key, content_hash) "
                "VALUES ('q', 'b', 'a', 'b', 'test', 'question', 'accepted', 1, 0, 'key', 'hash')"
            )
        elif pending == "restart":
            monkeypatch.setattr(server.restarts, "pending", lambda key: True)
        elif pending == "archive":
            monkeypatch.setattr(server.archives, "pending", lambda key: True)
        else:
            server.auto_checkpoints.running["a"] = asyncio.current_task()
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert not calls
        server.auto_checkpoints.running.clear()

    asyncio.run(run())


def test_empty_opt_in_worker_cancels_cleanly(idle_rig, monkeypatch):
    server, _, calls = idle_rig

    async def run():
        worker = asyncio.create_task(server.idle_stops.loop())
        await asyncio.sleep(0)
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        assert not calls

    asyncio.run(run())


def test_large_metadata_is_not_parsed_by_idle_worker(idle_rig, monkeypatch):
    server, _, calls = idle_rig

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        server.history._conn.execute(
            "UPDATE sessions SET restart_json=? WHERE session_key=?",
            (json.dumps({"notes": "x" * (1024 * 1024 + 1)}), "a"),
        )

        def must_not_parse(_):
            raise AssertionError("Oversized metadata should be refused before parsing")

        monkeypatch.setattr(server.restarts, "pending", must_not_parse)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert not calls

    asyncio.run(run())


def test_native_version_executable_requires_exact_path():
    assert simple_process_tree(
        "10 1 /local/claude/versions/2.1.8", 10, "claude-code", "/local/claude/versions/2.1.8"
    )
    assert not simple_process_tree(
        "10 1 /other/2.1.8", 10, "claude-code", "/local/claude/versions/2.1.8"
    )


def test_idle_stop_pulse_survives_reload_and_manual_stop_invalidates_action(idle_rig):
    server, _, _ = idle_rig

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        assert await server.idle_stops.check("a", now=IDLE_SECONDS)
        records = server.idle_stops.notices.records
        assert len(records) == 1
        server.idle_stops.notices = Notices(server.idle_stops.notices.path)
        pulse = server.idle_stops.pulse(records[0]["at"])
        assert len(pulse) == 1 and pulse[0]["kind"] == "idle_stop"
        assert pulse[0]["can_resume"] and pulse[0]["notice_id"] == records[0]["id"]
        server.idle_stops.validate_resume("a", records[0]["id"])
        server._set_lifecycle("a", "stopped")
        assert not server.idle_stops.pulse(records[0]["at"])[0]["can_resume"]
        with pytest.raises(APIError, match="no longer current"):
            server.idle_stops.validate_resume("a", records[0]["id"])

    asyncio.run(run())


@pytest.mark.parametrize("reported_success", [False, True])
def test_failed_stop_creates_no_pulse(idle_rig, monkeypatch, reported_success):
    server, _, _ = idle_rig
    monkeypatch.setattr(server.orchestrator, "stop", AsyncMock(return_value=reported_success))

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert not server.idle_stops.notices.records

    asyncio.run(run())


def test_pulse_resume_checks_notice_and_native_identity_under_lock(idle_rig, monkeypatch):
    from tests.runtime.test_session_api import Writer

    server, _, _ = idle_rig
    resume = AsyncMock(return_value=(200, {"resumed": True}))
    monkeypatch.setattr(server, "_resume_session_locked", resume)

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        await server.idle_stops.check("a", now=IDLE_SECONDS)
        notice = server.idle_stops.notices.records[0]
        writer = Writer()
        await server._resume_idle_stop(
            writer, "a", json.dumps({"notice_id": notice["id"]}).encode()
        )
        assert b"200 OK" in writer.data
        resume.assert_awaited_once_with("a", exact=True)
        resume.reset_mock()
        monkeypatch.setattr(server.history, "session_id_for", lambda key: "another-conversation")
        writer = Writer()
        await server._resume_idle_stop(
            writer, "a", json.dumps({"notice_id": notice["id"]}).encode()
        )
        assert b"409" in writer.data and not resume.called

    asyncio.run(run())


def test_pulse_events_merge_into_cached_feed_without_git_refresh(idle_rig, monkeypatch):
    import time

    from tests.runtime.test_session_api import Writer

    server, _, _ = idle_rig

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        await server.idle_stops.check("a", now=0)
        await server.idle_stops.check("a", now=IDLE_SECONDS)
        now = int(time.time() * 1000)
        server._pulse_cache = (now, [{"kind": "release", "at": now - 1000, "title": "v1"}])
        writer = Writer()
        await server._fleet_pulse(writer)
        body = json.loads(writer.data.split(b"\r\n\r\n", 1)[1])
        assert [e["kind"] for e in body["events"]] == ["idle_stop", "release"]
        assert body["events"][0]["can_resume"] is True
        server.history.set_state("a", "busy", now=now + 1)
        writer = Writer()
        await server._fleet_pulse(writer)
        body = json.loads(writer.data.split(b"\r\n\r\n", 1)[1])
        assert body["events"][0]["can_resume"] is False

    asyncio.run(run())


@pytest.mark.parametrize("raw", ["{broken", "{}", "[{}]", "[]" * (128 * 1024 + 1)])
def test_invalid_notice_index_prevents_automatic_stop(idle_rig, raw):
    server, _, calls = idle_rig
    path = server.idle_stops.notices.path
    path.write_text(raw)
    server.idle_stops.notices = Notices(path)
    assert server.idle_stops.notices.error

    async def run():
        await hook(server)
        server.idle_stops.configure("a", {"enabled": True})
        assert not await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert not calls
        assert path.read_text() == raw

    asyncio.run(run())


@pytest.mark.parametrize("tool", ["ScheduleWakeup", "CronCreate"])
def test_native_schedules_survive_stop_hooks_and_server_restart(idle_rig, tool):
    server, _, calls = idle_rig

    async def run():
        await hook(server, event_type="PreToolUse", tool_name=tool)
        await hook(server, background_tasks=[])
        server.idle_stops.configure("a", {"enabled": True})
        restarted = IdleStops(server)
        restarted.preferences = server.idle_stops.preferences
        await restarted.check("a", now=0)
        assert not await restarted.check("a", now=IDLE_SECONDS)
        assert "Scheduled work" in restarted.reasons["a"]
        assert not calls

    asyncio.run(run())


def test_loop_and_unknown_schedule_history_keep_running(idle_rig):
    server, _, _ = idle_rig
    assert scheduled_work_clear(server.history.path, "a")
    asyncio.run(hook(server, event_type="UserPromptSubmit", prompt="/loop 45m check the build"))
    assert not scheduled_work_clear(server.history.path, "a")
    # A cancellation request is not an authoritative empty scheduler snapshot.
    asyncio.run(hook(server, event_type="PostToolUse", tool_name="CronDelete"))
    assert not scheduled_work_clear(server.history.path, "a")


@pytest.mark.parametrize("unknown", ["old", "large", "multibyte", "missing", "many"])
def test_schedule_verification_is_bounded_and_fails_closed(idle_rig, unknown):
    server, _, _ = idle_rig
    conn = server.history._conn
    if unknown == "missing":
        assert not scheduled_work_clear(server.history.path, "missing")
        return
    if unknown == "old":
        conn.execute("UPDATE sessions SET started_at=1 WHERE session_key='a'")
    elif unknown in {"large", "multibyte"}:
        content = "x" * 65536 if unknown == "large" else "🙂" * 20000
        conn.execute(
            "INSERT INTO events VALUES ('oversized','a','PreToolUse',1,?)",
            (json.dumps({"tool_name": "Read", "tool_input": content}, ensure_ascii=False),),
        )
    else:
        conn.executemany(
            "INSERT INTO events VALUES (?,'a','PreToolUse',1,?)",
            [(f"event-{n}", '{"tool_name":"Read"}') for n in range(4097)],
        )
    conn.commit()
    assert not scheduled_work_clear(server.history.path, "a")


def test_default_off_flag_blocks_routes_and_saved_opt_in(idle_rig):
    server, _, calls = idle_rig
    server.idle_stops.configure("a", {"enabled": True})
    server.edition = editions.FULL
    for method, suffix in [("GET", ""), ("POST", ""), ("POST", "/resume")]:
        status, body = dispatch(
            server,
            method,
            "/sessions/a/idle-stop" + suffix,
            {"x-duckterm-token": server.token},
            b'{"enabled":true}',
        )
        assert status == 403 and body["code"] == "feature_unavailable"
    with pytest.raises(APIError):
        server.idle_stops.configure("a", {"enabled": True})

    async def run():
        await hook(server)
        assert not await server.idle_stops.check("a", now=0)
        assert not await server.idle_stops.check("a", now=IDLE_SECONDS)
        assert not calls
        assert server.idle_stops.pulse(0) == []

    asyncio.run(run())


@pytest.mark.parametrize("native", ["claude", "codex"])
def test_wrappers_are_allowed_only_before_native_process(native):
    runtime = "claude-code" if native == "claude" else "codex"
    assert simple_process_tree(f"10 1 /bin/sh\n11 10 /bin/{native}", 10, runtime)
    assert not simple_process_tree(
        f"10 1 /bin/{native}\n11 10 /bin/zsh\n12 11 /bin/{native}", 10, runtime
    )


def test_input_after_idle_stop_claim_returns_conflict_without_waiting(idle_rig, monkeypatch):
    from tests.runtime.test_session_api import Writer

    server, sup, _ = idle_rig
    assert sup.claim_idle_stop((0, 0, 0))
    handler = AsyncMock()
    monkeypatch.setattr(server, "_input_locked", handler)

    async def run():
        lock = server._lifecycle_locks.setdefault("a", asyncio.Lock())
        async with lock:
            writer = Writer()
            await asyncio.wait_for(server._input(writer, "a", b'{"text":"hello"}'), 1)
            assert b"409" in writer.data and b"Resume before sending" in writer.data
        handler.assert_not_awaited()

    asyncio.run(run())


def test_raw_terminal_output_invalidates_the_stop_claim(idle_rig):
    _, sup, _ = idle_rig
    stamp = IdleStops.stamp(sup)
    sup._byte_tail = deque()
    SessionSupervisor._record_bytes(sup, b"shell command finished\r\n")
    assert not sup.claim_idle_stop(stamp)
    assert sup._last_output > 0
