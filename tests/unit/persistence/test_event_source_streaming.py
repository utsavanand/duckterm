"""Checkpoint event boundaries stay compatible without copying full history."""

import json
import random
import sqlite3
import tracemalloc

import pytest

from duckterm.persistence.saved_state import event_source, fingerprint, is_status_observation


@pytest.fixture
def conn():
    db = sqlite3.connect(":memory:")
    db.executescript(
        "CREATE TABLE events(id TEXT PRIMARY KEY, ts INTEGER, session_key TEXT,"
        " event_type TEXT, payload_json TEXT);"
        "CREATE INDEX idx_events_session ON events(session_key,ts);"
    )
    yield db
    db.close()


def legacy_source(conn, key, end=None, *, work_only=False):
    """Frozen pre-streaming implementation, including the full-list encoding."""
    rows = conn.execute(
        "SELECT rowid, id, payload_json, event_type FROM events "
        "WHERE session_key=? AND rowid<=? ORDER BY rowid",
        (key, end if end is not None else 9223372036854775807),
    ).fetchall()
    if work_only:
        rows = [r for r in rows if not is_status_observation(r[3], r[2])]
    return {
        "first": rows[0][0] if rows else 0,
        "last": rows[-1][0] if rows else 0,
        "first_id": rows[0][1] if rows else None,
        "last_id": rows[-1][1] if rows else None,
        "count": len(rows),
        "fingerprint": fingerprint([list(r[:3]) for r in rows]),
        **({"filter": "work-v1"} if work_only else {}),
    }


@pytest.mark.parametrize("row_factory", [None, sqlite3.Row])
@pytest.mark.parametrize("work_only", [False, True])
def test_generated_histories_match_legacy_bytes_and_boundaries(conn, row_factory, work_only):
    conn.row_factory = row_factory
    rng = random.Random(8241)
    payloads = [
        "{",
        "null",
        "[]",
        "17",
        '"\\ud800"',
        '{"z":1,"a":2}',
        '{ "a": 2, "z": 1 }',
        json.dumps({"test": True, "event_type": "Attended"}),
        json.dumps(
            {"test": True, "event_type": "Notification", "notification_type": "idle_prompt"}
        ),
        json.dumps({"test": True, "event_type": "Notification", "notification_type": "approval"}),
        json.dumps({"test": True, "event_type": "Attended", "future": {"work": True}}),
        json.dumps({"test": True, "text": '🦆 é 漢字 \n\t\x00 " \\ , : [] {}'}, ensure_ascii=False),
    ]
    for seed in range(50):
        conn.execute("DELETE FROM events")
        conn.executemany(
            "INSERT INTO events(rowid,id,ts,session_key,event_type,payload_json) "
            "VALUES(?,?,?,?,?,?)",
            (
                (
                    i * 3 + 1,
                    f'{seed}:{i}:🦆"\\\n',
                    rng.randrange(4),
                    rng.choice(["test-a", "test-b"]),
                    rng.choice(["Attended", "Notification", "PostToolUse", "Future"]),
                    rng.choice(payloads),
                )
                for i in range(rng.randrange(40))
            ),
        )
        for key in ("test-a", "test-b", "test-missing"):
            for end in (None, -1, 0, 1, 2, 24, 49, 120):
                assert event_source(conn, key, end, work_only=work_only) == legacy_source(
                    conn, key, end, work_only=work_only
                )


def test_filtered_edges_and_caller_transaction_are_preserved(conn):
    idle = json.dumps({"test": True, "event_type": "Attended"})
    work = json.dumps({"test": True, "event_type": "PostToolUse"})
    conn.executemany(
        "INSERT INTO events VALUES(?,?,?,?,?)",
        [
            (str(i), 4 - i, "test-a", kind, payload)
            for i, kind, payload in (
                (0, "Attended", idle),
                (1, "PostToolUse", work),
                (2, "PostToolUse", work),
                (3, "Attended", idle),
            )
        ],
    )
    conn.commit()
    assert not conn.in_transaction
    filtered = event_source(conn, "test-a", work_only=True)
    assert not conn.in_transaction
    assert (filtered["first"], filtered["last"], filtered["count"]) == (2, 3, 2)
    assert (filtered["first_id"], filtered["last_id"]) == ("1", "2")
    empty = event_source(conn, "test-a", 1, work_only=True)
    assert empty == {
        "first": 0,
        "last": 0,
        "first_id": None,
        "last_id": None,
        "count": 0,
        "fingerprint": fingerprint([]),
        "filter": "work-v1",
    }
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("UPDATE events SET payload_json=? WHERE id='1'", (work + " ",))
    assert event_source(conn, "test-a", work_only=True) == legacy_source(
        conn, "test-a", work_only=True
    )
    assert event_source(conn, "test-a", work_only=True) != filtered
    assert conn.in_transaction
    conn.rollback()
    assert event_source(conn, "test-a", work_only=True) == filtered


@pytest.mark.parametrize("work_only", [False, True])
def test_peak_python_memory_does_not_scale_with_history(conn, work_only):
    payload = json.dumps({"test": True, "event_type": "PostToolUse", "text": "x" * 4000})
    conn.executemany(
        "INSERT INTO events VALUES(?,?,?,?,?)",
        ((str(i), i % 17, "test-memory", "PostToolUse", payload) for i in range(5000)),
    )
    expected = legacy_source(conn, "test-memory", work_only=work_only)
    tracemalloc.start()
    try:
        actual = event_source(conn, "test-memory", work_only=work_only)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert actual == expected
    # More than 20 MB of payloads; allow ample allocator/version overhead but
    # reject history-sized copies. SQLite's native sorter is outside this bound.
    assert peak < 1024 * 1024
