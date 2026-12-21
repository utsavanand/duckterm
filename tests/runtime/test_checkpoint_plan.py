"""Explicit pending-record selection reuses checkpoint publication and receipts."""

import asyncio
import json

import pytest
from test_checkpoint_window import model_provider, writer_texts
from test_maintained_progress import append
from test_memory import memory_rig, transcript

from duckterm import checkpoint_plan, checkpoint_settings
from duckterm.core.session_api import APIError

__all__ = ["memory_rig"]


def history(tmp, count):
    path = transcript(tmp, "agent-claude", "Record 0")
    for n in range(1, count):
        append(path, f"Record {n}")
    return path


def test_newest_selection_prioritizes_current_conversation_over_catalog_insertion(monkeypatch):
    from duckterm.persistence.saved_state import fingerprint

    rows = [
        {
            "kind": "conversation",
            "reference_only": False,
            "source": source,
            "record": str(i),
            "hash": str(i),
            "current": current,
        }
        for source, current in (("current", True), ("old", False))
        for i in range(25)
    ]
    monkeypatch.setattr(checkpoint_plan.memory_spans, "rows_through", lambda *args: rows)
    monkeypatch.setattr(checkpoint_plan, "coverage", lambda *args: {})
    selection = {
        "records": 20,
        "plan": {
            "version": 2,
            "order": "newest_unprocessed_first",
            "boundary": {},
            "conversation": fingerprint({}),
            "settings_hash": fingerprint({}),
            "covered_hash": fingerprint([]),
        },
    }
    chosen, available = checkpoint_plan.selected(None, "agent", {"conversation": {}}, {}, selection)
    assert available == 50
    assert [(r["source"], r["record"]) for r in chosen] == [
        ("current", str(i)) for i in range(5, 25)
    ]


async def submit(server, preview, count=20, request="test-plan"):
    return await server.checkpoint_requests.request(
        "agent",
        {
            "request_id": request,
            "selection": {"plan": preview["selection_plan"], "records": count},
        },
    )


def test_preview_is_read_only_and_selection_advances_over_actual_coverage(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    history(tmp, 55)
    calls, _ = model_provider(monkeypatch)

    async def run():
        first = await checkpoint_plan.preview(server, "agent")
        assert first["order"] == first["selection_plan"]["order"] == "newest_unprocessed_first"
        assert first["pending_records"] == 55
        # The default summarizes every unprocessed record; a count is a one-off choice.
        assert first["default_records"] == "all" and "batch_records" not in first
        assert first["selected_records"] == 55 and first["remaining_records"] == 0
        assert not calls and not server.history.checkpoints("agent")
        status, saved = await submit(server, first)
        assert status == 200 and saved["summary_update"]["state"] == "updated", saved
        assert writer_texts(calls) == [[f"Record {i}" for i in range(35, 55)]]
        next_plan = await checkpoint_plan.preview(server, "agent")
        assert next_plan["processed_records"] == 20
        assert next_plan["pending_records"] == 35
        status, saved = await submit(server, next_plan, "all", "test-all")
        assert status == 200 and saved["summary_update"]["state"] == "updated", saved
        assert [len(v) for v in writer_texts(calls)] == [20, 35]
        final = await checkpoint_plan.preview(server, "agent")
        assert final["pending_records"] == final["selected_records"] == 0
        assert checkpoint_settings.load()["lookback_records"] == "all"

    asyncio.run(run())


def test_new_messages_do_not_change_the_confirmed_selection(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    path = history(tmp, 3)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        append(path, "New message after preview")
        status, saved = await submit(server, plan, "all")
        assert status == 200 and saved["summary_update"]["state"] == "updated", saved
        assert writer_texts(calls) == [["Record 0", "Record 1", "Record 2"]]
        remaining = await checkpoint_plan.preview(server, "agent")
        assert remaining["pending_records"] == 1

    asyncio.run(run())


@pytest.mark.parametrize("change", ["edit", "conversation", "settings", "scope", "coverage"])
def test_stale_plan_cannot_start_generation_or_save_checkpoint(memory_rig, monkeypatch, change):
    server, _, _, tmp = memory_rig
    path = history(tmp, 3)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        if change == "edit":
            path.write_text(path.read_text().replace("Record 0", "Edited 0"))
        elif change == "conversation":
            plan["selection_plan"]["conversation"] = "different"
        elif change == "settings":
            plan["selection_plan"]["settings_hash"] = "different"
        elif change == "scope":
            plan["selection_plan"]["boundary"]["scope"] = "different"
        else:
            await submit(server, plan, 1, "first-checkpoint")
        before = len(calls)
        count = len(server.history.checkpoints("agent"))
        status, result = await submit(server, plan)
        assert status == 409 and result["error"] == "checkpoint_source_changed", result
        assert len(calls) == before
        assert len(server.history.checkpoints("agent")) == count

    asyncio.run(run())


def test_receipt_replays_same_selection_but_rejects_changed_count(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    history(tmp, 3)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        _, first = await submit(server, plan, 1)
        count = len(calls)
        _, replay = await submit(server, plan, 1)
        assert first["id"] == replay["id"] and len(calls) == count
        with pytest.raises(APIError, match="different checkpoint options"):
            await submit(server, plan, 2)

    asyncio.run(run())


def test_receipt_stores_selection_digest_not_plan(memory_rig, monkeypatch):
    from duckterm.persistence.saved_state import fingerprint

    server, _, _, tmp = memory_rig
    history(tmp, 3)
    model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        await submit(server, plan, 1)
        stored = server.history.restart_control("agent")["checkpoint_receipts"]["test-plan"]
        assert "selection" not in stored
        assert stored["selection_digest"] == fingerprint(
            {"plan": plan["selection_plan"], "records": 1}
        )

    asyncio.run(run())


def test_legacy_receipt_with_full_selection_still_replays_and_conflicts(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    history(tmp, 3)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        _, first = await submit(server, plan, 1)
        control = server.history.restart_control("agent")
        legacy = dict(control["checkpoint_receipts"]["test-plan"])
        legacy.pop("selection_digest")
        legacy["selection"] = {"plan": plan["selection_plan"], "records": 1}
        server.history.set_restart_control(
            "agent", {**control, "checkpoint_receipts": {"test-plan": legacy}}
        )
        count = len(calls)
        status, replay = await submit(server, plan, 1)
        assert status == 200 and replay["id"] == first["id"] and len(calls) == count
        assert "selection" not in server.checkpoint_requests.receipt("agent", "test-plan")
        with pytest.raises(APIError, match="different checkpoint options"):
            await submit(server, plan, 2)

    asyncio.run(run())


def test_next_save_converts_every_legacy_receipt_to_a_digest(memory_rig, monkeypatch):
    from duckterm.persistence.saved_state import fingerprint

    server, _, _, tmp = memory_rig
    history(tmp, 3)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        _, first = await submit(server, plan, 1)
        control = server.history.restart_control("agent")
        done = dict(control["checkpoint_receipts"]["test-plan"])
        done["selection"] = {"plan": plan["selection_plan"], "records": 1}
        del done["selection_digest"]
        # A legacy receipt left running by a server that stopped mid-checkpoint.
        running = {
            **done,
            "request_id": "old-run",
            "checkpoint_id": "never-saved",
            "state": "running",
            "selection": {"plan": plan["selection_plan"], "records": 2},
        }
        server.history.set_restart_control(
            "agent",
            {**control, "checkpoint_receipts": {"test-plan": done, "old-run": running}},
        )
        await submit(server, plan, 1, request="new-run")
        stored = server.history.restart_control("agent")["checkpoint_receipts"]
        assert not any("selection" in r for r in stored.values())
        assert [stored["test-plan"]["state"], stored["old-run"]["state"]] == [
            "complete",
            "interrupted",
        ]
        assert stored["test-plan"]["selection_digest"] == fingerprint(done["selection"])
        assert stored["old-run"]["selection_digest"] == fingerprint(running["selection"])

        count = len(calls)
        status, replay = await submit(server, plan, 1)
        assert status == 200 and replay["id"] == first["id"] and len(calls) == count
        status, interrupted = await submit(server, plan, 2, request="old-run")
        assert status == 409 and interrupted["state"] == "interrupted"
        with pytest.raises(APIError, match="different checkpoint options"):
            await submit(server, plan, 1, request="old-run")

    asyncio.run(run())


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("committed", [False, True])
def test_recovered_receipt_preserves_selection_identity(memory_rig, monkeypatch, legacy, committed):
    from duckterm.checkpoint_requests import CheckpointRequests
    from duckterm.persistence.saved_state import fingerprint

    server, _, _, tmp = memory_rig
    history(tmp, 3)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        _, first = await submit(server, plan, 1)
        control = server.history.restart_control("agent")
        stored = dict(control["checkpoint_receipts"]["test-plan"])
        if legacy:
            stored.pop("selection_digest")
            stored["selection"] = {"plan": plan["selection_plan"], "records": 1}
        stored["state"] = "running"
        if not committed:
            stored["checkpoint_id"] = "not-committed"
        server.checkpoint_requests._save("agent", stored)
        server.checkpoint_requests = CheckpointRequests(server)
        before = len(calls)

        # Polling after a restart persists recovery state; that write must keep
        # the retry identity, converting a legacy selection to its digest.
        response = server.checkpoint_requests.receipt("agent", "test-plan")
        assert "selection" not in response
        recovered = server.checkpoint_requests._receipts("agent")["test-plan"]
        assert "selection" not in recovered
        assert recovered["selection_digest"] == fingerprint(
            {"plan": plan["selection_plan"], "records": 1}
        )
        status, replay = await submit(server, plan, 1)
        assert status == (200 if committed else 409)
        if committed:
            assert replay["id"] == first["id"]
        else:
            assert replay["state"] == "interrupted"
        with pytest.raises(APIError, match="different checkpoint options"):
            await submit(server, plan, 2)
        assert len(calls) == before

    asyncio.run(run())


@pytest.mark.parametrize("count", [0, -1, 1001, True, None, [], "20"])
def test_invalid_count_rejected_before_receipt(memory_rig, count):
    server, _, _, _ = memory_rig
    with pytest.raises(APIError, match="Choose"):
        asyncio.run(submit(server, {"selection_plan": {}}, count))
    assert not server.checkpoint_requests._receipts("agent")


def test_http_plan_is_read_only_and_submit_keeps_write_auth(memory_rig, monkeypatch):
    from test_session_api import Writer, dispatch

    server, headers, _, tmp = memory_rig
    history(tmp, 3)
    calls, _ = model_provider(monkeypatch)
    path = "/sessions/agent/checkpoint-plan"
    owner = {"x-duckterm-token": server.token}
    assert dispatch(server, "GET", path, {})[0] == 401
    status, plan = dispatch(server, "GET", path, owner)
    assert status == 200 and plan["pending_records"] == 3
    assert not calls and not server.checkpoint_requests._receipts("agent")
    assert dispatch(server, "GET", path, headers)[0] == 403
    writer = Writer()

    async def cross_origin():
        await server._dispatch(
            "GET", path, asyncio.StreamReader(), writer, {"origin": "https://example.com"}, b""
        )

    asyncio.run(cross_origin())
    assert int(writer.data.split(b"\r\n", 1)[0].split()[1]) == 403
    assert dispatch(server, "GET", "/sessions/absent/checkpoint-plan", owner)[0] == 404
    payload = json.dumps(
        {"request_id": "http-plan", "selection": {"plan": plan["selection_plan"], "records": 2}}
    ).encode()
    assert dispatch(server, "POST", "/sessions/agent/checkpoint", {}, payload)[0] == 401
    status, result = dispatch(server, "POST", "/sessions/agent/checkpoint", owner, payload)
    assert status == 200 and result["summary_update"]["state"] == "updated", result
    assert writer_texts(calls) == [["Record 1", "Record 2"]]


def test_open_legacy_dialog_keeps_oldest_selection_after_upgrade(memory_rig, monkeypatch):
    server, _, _, tmp = memory_rig
    history(tmp, 25)
    calls, _ = model_provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        plan["selection_plan"].pop("order")
        plan["selection_plan"]["version"] = 1
        status, saved = await submit(server, plan)
        assert status == 200 and saved["summary_update"]["state"] == "updated", saved
        assert writer_texts(calls) == [[f"Record {i}" for i in range(20)]]
        assert saved["summary_update"]["span_coverage"]["order"] == "oldest_unprocessed_first"

    asyncio.run(run())


@pytest.mark.parametrize("order", [[], {}, None, True, "random"])
def test_invalid_plan_order_is_rejected(order):
    plan = {
        "version": 2,
        "order": order,
        "boundary": {},
        "conversation": "",
        "covered_hash": "",
        "settings_hash": "",
    }
    with pytest.raises(APIError, match="Invalid checkpoint selection plan"):
        checkpoint_plan.validate_plan(plan)


def test_previous_recent_window_does_not_hide_older_pending_records(memory_rig, monkeypatch):
    from test_checkpoint_window import checkpoint

    server, _, _, tmp = memory_rig
    history(tmp, 25)
    calls, _ = model_provider(monkeypatch)

    async def run():
        await checkpoint(server)
        plan = await checkpoint_plan.preview(server, "agent")
        assert plan["pending_records"] == plan["selected_records"] == 5
        assert plan["processed_records"] == 20
        _, result = await submit(server, plan)
        assert result["summary_update"]["state"] == "updated", result
        assert writer_texts(calls)[-1] == [f"Record {i}" for i in range(5)]
        assert (await checkpoint_plan.preview(server, "agent"))["pending_records"] == 0

    asyncio.run(run())


def test_provider_failure_leaves_unaccepted_records_pending(memory_rig, monkeypatch):
    from test_memory_spans import provider

    server, _, _, tmp = memory_rig
    history(tmp, 3)
    _, fail = provider(monkeypatch)

    async def run():
        plan = await checkpoint_plan.preview(server, "agent")
        fail[0] = True
        _, result = await submit(server, plan)
        assert result["summary_update"]["state"] == "failed", result
        retry = await checkpoint_plan.preview(server, "agent")
        assert retry["pending_records"] == 3
        fail[0] = False
        _, result = await submit(server, retry, request="retry-success")
        assert result["summary_update"]["state"] == "updated", result
        empty = await checkpoint_plan.preview(server, "agent")
        assert empty["pending_records"] == 0
        before = len(server.history.checkpoints("agent"))
        status, _ = await submit(server, empty, request="no-work")
        assert status == 409 and len(server.history.checkpoints("agent")) == before

    asyncio.run(run())


def test_unavailable_history_does_not_look_like_zero_pending(memory_rig):
    server, _, _, _ = memory_rig
    with pytest.raises(APIError, match="unavailable"):
        asyncio.run(checkpoint_plan.preview(server, "agent"))
    assert not server.history.checkpoints("agent")


@pytest.mark.parametrize("plan", [None, {}, [], {"version": 1}])
def test_malformed_plan_is_rejected_before_receipt(memory_rig, plan):
    server, _, _, _ = memory_rig
    with pytest.raises(APIError, match="Invalid checkpoint selection plan"):
        asyncio.run(submit(server, {"selection_plan": plan}))
    assert not server.checkpoint_requests._receipts("agent")
