import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

from test_maintained_progress import provider
from test_memory import memory_rig, transcript
from test_memory_large_native import message, source
from test_session_api import dispatch

from duckterm import memory_sources
from duckterm.core import memory_refresh
from duckterm.memory_contract import CATEGORIES

__all__ = ["memory_rig"]

REAL_RUNNING = memory_refresh.running_reply


def remember_owner(prompt):
    """A running-memory reply that keeps each owner message as a constraint."""
    payload = json.loads(prompt.split("RUNNING MEMORY UPDATE:\n", 1)[1])
    add = [
        {"kind": "constraint", "text": r["text"], "refs": [r["ref"]]}
        for r in payload["records"]
        if r["role"] == "user"
    ]
    return json.dumps({"add": add, "update": [], "retire": []})


def test_real_checkpoint_without_running_memory_stub(memory_rig, monkeypatch):
    from duckterm import server as sm

    server, headers, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "Retain the owner instruction.")
    provider(monkeypatch)
    writer = sm.summarize
    calls = []

    def shaped(prompt, *, tier, claude_model=None, effort=None, schema=None):
        calls.append((prompt, tier, claude_model))
        if "RUNNING MEMORY UPDATE:\n" in prompt:
            return SimpleNamespace(text=remember_owner(prompt), failure_reason=None)
        if "MEMORY UPDATE:\n" in prompt:
            return writer(prompt)
        raise AssertionError("unexpected model call")

    monkeypatch.setattr(memory_refresh, "running_reply", REAL_RUNNING)
    monkeypatch.setattr(sm, "summarize", shaped)
    asyncio.run(server._create_checkpoint("agent", server.history.session("agent"), "manual"))
    rows = server.history._conn.execute(
        "SELECT text FROM digest_items WHERE session_key='agent' AND bucket='memory_items_v1'"
    ).fetchall()
    assert rows and json.loads(rows[-1]["text"])["items"]
    assert any("RUNNING MEMORY UPDATE:\n" in p and tier == "fast" for p, tier, _ in calls)
    # A handoff that leaves older facts out points the agent at `memory items`.
    saved = json.loads(rows[-1]["text"])["items"]
    status, body = dispatch(server, "GET", "/api/v1/session/memory/items", headers)
    assert status == 200
    assert body["items"] == [{k: i[k] for k in ("id", "kind", "text", "refs")} for i in saved]
    status, body = dispatch(server, "GET", "/api/v1/session/memory/items?category=facts", headers)
    assert status == 200 and all(i["kind"] in CATEGORIES["facts"] for i in body["items"])
    assert dispatch(server, "GET", "/api/v1/session/memory/items?category=x", headers)[0] == 400


def test_more_than_256_appends_retain_every_version(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "state"))
    p = tmp_path / "native.jsonl"
    p.write_bytes(message("first"))
    first = memory_sources.read_native("probe", source(p), retain=True)
    for i in range(257):
        with p.open("ab") as f:
            f.write(message(str(i)))
        memory_sources.read_native("probe", source(p), retain=True)
    assert memory_sources.read_native("probe", first)["version"] == first["version"]


def test_legacy_copy_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "state"))
    p = tmp_path / "native.jsonl"
    p.write_bytes(message("legacy"))
    first = memory_sources.read_native("probe", source(p), retain=True)
    root = memory_sources.directory("probe")
    (root / "latest.json").unlink()
    old = root / (first["snapshot"] + ".records")
    before = old.read_bytes()
    with p.open("ab") as f:
        f.write(message("new"))
    memory_sources.read_native("probe", source(p), retain=True)
    assert old.read_bytes() == before
    assert memory_sources.read_native("probe", first)["version"] == first["version"]


def test_retry_after_interrupted_index_write_preserves_old_version(tmp_path, monkeypatch):
    import os

    import pytest

    from duckterm.core.session_api import APIError

    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "state"))
    p = tmp_path / "native.jsonl"
    p.write_bytes(message("first"))
    first = memory_sources.read_native("probe", source(p), retain=True)
    real_replace = os.replace

    def failed_index(src, dst):
        if Path(dst).name == "latest.json":
            raise OSError("injected index interruption")
        return real_replace(src, dst)

    with p.open("ab") as f:
        f.write(message("second"))
    with monkeypatch.context() as m:
        m.setattr(os, "replace", failed_index)
        with pytest.raises(APIError):
            memory_sources.read_native("probe", source(p), retain=True)
    assert memory_sources.read_native("probe", first)["version"] == first["version"]
    write = Path.write_text

    def partial_pointer(path, text, *args, **kw):
        if path.suffix == ".records-prefix":
            write(path, "{")
            raise OSError("injected pointer interruption")
        return write(path, text, *args, **kw)

    with p.open("ab") as f:
        f.write(message("third"))
    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", partial_pointer)
        with contextlib.suppress(APIError):
            memory_sources.read_native("probe", source(p), retain=True)
    assert memory_sources.read_native("probe", first)["version"] == first["version"]


def test_cycle_is_rejected(tmp_path, monkeypatch):
    import pytest

    from duckterm.core.session_api import APIError

    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "state"))
    root = memory_sources.directory("probe")
    root.mkdir(parents=True, exist_ok=True)
    a, b = "a" * 64, "b" * 64
    (root / (a + ".prefix")).write_text(json.dumps({"of": b, "bytes": 1}))
    (root / (b + ".prefix")).write_text(json.dumps({"of": a, "bytes": 1}))
    with pytest.raises(APIError):
        memory_sources.snapshot_file("probe", a)


def test_atomic_pointer_publication_failure_preserves_prior_route(tmp_path, monkeypatch):
    import os

    import pytest

    from duckterm.core.session_api import APIError

    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "state"))
    p = tmp_path / "native.jsonl"
    p.write_bytes(message("first"))
    first = memory_sources.read_native("probe", source(p), retain=True)
    with p.open("ab") as f:
        f.write(message("second"))
    replace = os.replace

    def fail_pointer(src, dst):
        if Path(dst).suffix == ".records-prefix":
            raise OSError("injected publish failure")
        return replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail_pointer)
        with pytest.raises(APIError):
            memory_sources.read_native("probe", source(p), retain=True)
    assert memory_sources.read_native("probe", first)["version"] == first["version"]


def test_checkpoints_do_not_retain_tool_events(memory_rig, monkeypatch):
    from duckterm import server as sm

    server, _, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "Retain the owner instruction.")
    provider(monkeypatch)
    writer = sm.summarize

    def shaped(prompt, *, tier, claude_model=None, effort=None, schema=None):
        if "RUNNING MEMORY UPDATE:\n" in prompt:
            return SimpleNamespace(text=remember_owner(prompt), failure_reason=None)
        if "MEMORY UPDATE:\n" in prompt:
            return writer(prompt)
        raise AssertionError("unexpected model call")

    monkeypatch.setattr(memory_refresh, "running_reply", REAL_RUNNING)
    monkeypatch.setattr(sm, "summarize", shaped)
    root = tmp / "duckterm" / "checkpoints" / "agent" / "memory"
    sizes = []
    for n in range(3):
        for i in range(40):
            for kind in ("PreToolUse", "PostToolUse"):
                server.history.record(
                    {
                        "_id": f"{kind}-{n}-{i}",
                        "_ts": 10 + 100 * n + i,
                        "event_type": kind,
                        "session_key": "agent",
                        "tool_name": "Bash",
                        "tool_input": {"command": f"ls {n} {i}"},
                    }
                )
        asyncio.run(server._create_checkpoint("agent", server.history.session("agent"), "manual"))
        row = server.history._conn.execute(
            "SELECT record_json FROM checkpoints WHERE session_key='agent' "
            "ORDER BY created_at DESC, rowid DESC"
        ).fetchone()
        record = json.loads(row["record_json"])
        assert record["summary_update"]["state"] in {"updated", "reused"}
        assert [r["kind"] for r in record["retained_sources"]] == ["session"]
        sizes.append(len(row["record_json"]))
    # 240 tool events later, nothing per event was copied or listed.
    assert len(list(root.glob("record-*.json"))) == 1  # the session card only
    assert max(sizes) - min(sizes) < 2000, sizes


def test_a_checkpoint_from_another_sharing_scope_stays_hidden(memory_rig, monkeypatch):
    # Architect ruling: retained references are the sharing-scope check
    # (memory_records.projections). Retaining only citable rows must keep it.
    from test_session_api import enroll

    from duckterm import memory_records
    from duckterm import server as sm

    # Put the checkpoint after page one deterministically. Its generated id
    # otherwise makes this regression depend on random source ordering.
    original_projection = memory_records.projection

    def checkpoint_last(key, kind, *args, **kwargs):
        value = original_projection(key, kind, *args, **kwargs)
        if kind == "checkpoint":
            value["id"] = "f" * 32
        return value

    monkeypatch.setattr(memory_records, "projection", checkpoint_last)

    server, headers, _, tmp = memory_rig
    transcript(tmp, "agent-claude", "Retain the owner instruction.")
    provider(monkeypatch)
    writer = sm.summarize

    def shaped(prompt, *, tier, claude_model=None, effort=None, schema=None):
        if "RUNNING MEMORY UPDATE:\n" in prompt:
            return SimpleNamespace(text=remember_owner(prompt), failure_reason=None)
        if "MEMORY UPDATE:\n" in prompt:
            return writer(prompt)
        raise AssertionError("unexpected model call")

    monkeypatch.setattr(memory_refresh, "running_reply", REAL_RUNNING)
    monkeypatch.setattr(sm, "summarize", shaped)
    for i in range(20):
        server.history.record(
            {
                "_id": f"tool-{i}",
                "_ts": 10 + i,
                "event_type": "PreToolUse",
                "session_key": "agent",
                "tool_name": "Bash",
                "tool_input": {"command": "ls"},
            }
        )
    asyncio.run(server._create_checkpoint("agent", server.history.session("agent"), "manual"))

    status, first = dispatch(server, "GET", "/api/v1/session/memory/sources", headers)
    assert status == 200 and first["next_cursor"] is not None
    assert not any(s["kind"] == "checkpoint" for s in first["sources"])

    def checkpoint_sources(auth):
        # Source listings are paginated. A checkpoint need not be on page one.
        from urllib.parse import urlencode

        found, cursor = [], None
        while True:
            query = {"limit": 1}
            if cursor:
                query["cursor"] = cursor
            status, body = dispatch(
                server, "GET", "/api/v1/session/memory/sources?" + urlencode(query), auth
            )
            assert status == 200
            found.extend(s for s in body["sources"] if s["kind"] == "checkpoint")
            next_cursor = body["next_cursor"]
            if next_cursor is None:
                return found
            assert cursor is None or next_cursor > cursor
            cursor = next_cursor

    assert len(checkpoint_sources(headers)) == 1
    server.history.set_meta("agent", group="Elsewhere")
    assert checkpoint_sources(enroll(server.history, "agent", "Elsewhere")) == []
