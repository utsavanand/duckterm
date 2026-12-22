"""Identity reads reuse small results without hiding database changes."""

import json
import sqlite3
import tracemalloc

import pytest

from duckterm.persistence.history import HistoryStore


def control(native_id, padding=0):
    return json.dumps(
        {
            "native_binding": {"runtime": "codex", "native_id": native_id, "source": "assigned"},
            "saved_context": "x" * padding,
        }
    )


@pytest.fixture
def history(tmp_path):
    store = HistoryStore(tmp_path / "db.sqlite")
    store.record(
        {
            "_id": "start",
            "_ts": 1,
            "event_type": "SessionStart",
            "session_key": "test-session",
            "runtime": "codex",
            "test": True,
        }
    )
    store._conn.execute(
        "UPDATE sessions SET restart_json=? WHERE session_key='test-session'", (control("one"),)
    )
    store._conn.commit()
    yield store
    store.close()


def test_warm_identity_read_does_not_reload_large_context(history):
    history._conn.execute(
        "UPDATE sessions SET restart_json=? WHERE session_key='test-session'",
        (control("one", 8 * 1024 * 1024),),
    )
    history._conn.commit()
    assert history.native_identity("test-session")["native_id"] == "one"
    tracemalloc.start()
    try:
        for _ in range(10):
            result = history.native_identity("test-session")
            assert result["native_id"] == "one"
            result["native_id"] = "caller-mutated"
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 512 * 1024


def test_local_writes_transaction_reads_and_rollback(history):
    assert history.native_identity("test-session")["native_id"] == "one"
    history._conn.execute(
        "UPDATE sessions SET restart_json=? WHERE session_key='test-session'", (control("two"),)
    )
    assert history.native_identity("test-session")["native_id"] == "two"
    history._conn.rollback()
    assert history.native_identity("test-session")["native_id"] == "one"
    history._conn.execute(
        "UPDATE sessions SET restart_json=? WHERE session_key='test-session'", (control("three"),)
    )
    history._conn.commit()
    assert history.native_identity("test-session")["native_id"] == "three"


def test_external_commit_invalidates_and_uncommitted_write_is_not_visible(history):
    assert history.native_identity("test-session")["native_id"] == "one"
    other = sqlite3.connect(history.path)
    try:
        other.execute(
            "UPDATE sessions SET restart_json=? WHERE session_key='test-session'",
            (control("external"),),
        )
        assert history.native_identity("test-session")["native_id"] == "one"
        other.commit()
        assert history.native_identity("test-session")["native_id"] == "external"
        other.execute("DELETE FROM sessions WHERE session_key='test-session'")
        other.commit()
        assert history.native_identity("test-session")["status"] == "missing"
    finally:
        other.close()


def test_missing_id_is_invalidated_by_a_new_legacy_event(history):
    history._conn.execute("UPDATE sessions SET restart_json='{}' WHERE session_key='test-session'")
    history._conn.commit()
    assert history.native_identity("test-session")["status"] == "missing"
    history.record(
        {
            "_id": "observed",
            "_ts": 2,
            "event_type": "Stop",
            "session_key": "test-session",
            "session_id": "observed-id",
            "runtime": "codex",
            "test": True,
        }
    )
    assert history.native_identity("test-session")["native_id"] == "observed-id"


def test_cache_bounds_keys_and_does_not_keep_nonstandard_values(history):
    for index in range(300):
        history.native_identity(f"missing-{index}")
    assert len(history._native_identities._entries) <= 256
    history.native_identity("x" * 10000)
    assert "x" * 10000 not in history._native_identities._entries
    value = json.loads(control("one"))
    value["native_binding"]["source"] = ["nested"]
    history._conn.execute(
        "UPDATE sessions SET restart_json=? WHERE session_key='test-session'", (json.dumps(value),)
    )
    history._conn.commit()
    result = history.native_identity("test-session")
    result["source"].append("changed")
    assert history.native_identity("test-session")["source"] == ["nested"]
