from pathlib import Path

import pytest

from duckterm.core.eventbus import EventBus
from duckterm.persistence.history import HistoryStore, derive_state, session_key_of


def make_bus(store: HistoryStore) -> EventBus:
    return EventBus(sink=store.record)


def test_session_key_falls_back_through_aliases() -> None:
    assert session_key_of({"session_key": "a", "session_id": "b"}) == "a"
    assert session_key_of({"uvs_session_id": "u", "session_id": "b"}) == "u"
    assert session_key_of({"session_id": "b"}) == "b"
    assert session_key_of({}) is None


def test_derive_state_transitions() -> None:
    assert derive_state({"event_type": "SessionStart"}, None) == "busy"
    # Claude Code restarts an idle session to compact it; no turn follows.
    assert derive_state({"event_type": "SessionStart"}, "idle") == "idle"
    assert derive_state({"event_type": "SessionStart"}, "stopped") == "busy"
    assert derive_state({"event_type": "PreToolUse"}, "idle") == "busy"
    # A tool finishing keeps the agent busy (mid-turn); only Stop is idle.
    assert derive_state({"event_type": "PostToolUse"}, "busy") == "busy"
    assert derive_state({"event_type": "Stop"}, "busy") == "idle"
    assert derive_state({"event_type": "PermissionRequest"}, "busy") == "waiting"
    # Claude's idle-at-prompt notice is not a question for the owner.
    idle = {"event_type": "Notification", "notification_type": "idle_prompt"}
    assert derive_state(idle, "idle") == "idle"
    old_idle = {"event_type": "Notification", "message": "Claude is waiting for your input"}
    assert derive_state(old_idle, "idle") == "idle"
    perm = {"event_type": "Notification", "notification_type": "permission_prompt"}
    assert derive_state(perm, "busy") == "waiting"
    assert derive_state({"event_type": "Notification"}, "busy") == "waiting"
    auth = {"event_type": "Notification", "notification_type": "auth_success"}
    assert derive_state(auth, "busy") == "busy"
    assert derive_state({"event_type": "SessionEnd"}, "busy") == "terminated"
    assert derive_state({"lifecycle": "terminated"}, "busy") == "terminated"
    # Unknown event keeps the previous state.
    assert derive_state({"event_type": "Mystery"}, "waiting") == "waiting"
    # A stopped session stays stopped until explicitly resumed (SessionStart);
    # a stray late event can't revive it.
    assert derive_state({"event_type": "PreToolUse"}, "stopped") == "stopped"
    assert derive_state({"event_type": "Stop"}, "stopped") == "stopped"
    assert derive_state({"event_type": "SessionStart"}, "stopped") == "busy"
    # Archived behaves the same; an explicit lifecycle marker sets state directly.
    assert derive_state({"event_type": "PreToolUse"}, "archived") == "archived"
    assert derive_state({"lifecycle": "archived"}, "busy") == "archived"
    assert derive_state({"lifecycle": "stopped"}, "busy") == "stopped"
    assert derive_state({"event_type": "SessionStart"}, "archived") == "busy"
    # A late SessionEnd (e.g. a resumed-then-exited agent) must NOT flip an
    # at-rest session back to terminated — the at-rest guard wins.
    assert derive_state({"event_type": "SessionEnd"}, "archived") == "archived"
    assert derive_state({"event_type": "SessionEnd"}, "stopped") == "stopped"


def test_session_row_accumulates_across_events(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1", "cwd": "/repo"})
    bus.publish({"event_type": "PreToolUse", "session_key": "s1", "tool_name": "Edit"})
    bus.publish({"event_type": "PostToolUse", "session_key": "s1", "tool_name": "Edit"})
    bus.publish({"event_type": "Stop", "session_key": "s1"})

    row = store.session("s1")
    assert row is not None
    assert row["event_count"] == 4
    assert row["state"] == "idle"
    assert row["last_tool"] == "Edit"
    assert row["cwd"] == "/repo"
    assert row["ended_at"] is None


def test_old_db_missing_columns_is_migrated(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "db.sqlite"
    # Simulate a v1 DB: a sessions table without the later columns.
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE sessions (session_key TEXT PRIMARY KEY, state TEXT, "
        "event_count INTEGER, started_at INTEGER, updated_at INTEGER)"
    )
    conn.commit()
    conn.close()

    # Opening through HistoryStore must add the missing columns, not crash.
    store = HistoryStore(db)
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s", "compare_group": "grp"})

    row = store.session("s")
    assert row is not None
    assert row["compare_group"] == "grp"


def test_runtime_is_persisted_from_event(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1", "runtime": "generic"})
    row = store.session("s1")
    assert row is not None
    assert row["runtime"] == "generic"


def test_terminated_session_records_ended_at(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1"})
    bus.publish({"event_type": "SessionEnd", "session_key": "s1"})

    row = store.session("s1")
    assert row is not None
    assert row["state"] == "terminated"
    assert row["ended_at"] is not None
    assert row["ended_at"] >= row["started_at"]


def test_history_survives_reopen(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    bus = make_bus(HistoryStore(db))
    bus.publish({"event_type": "SessionStart", "session_key": "persisted"})

    reopened = HistoryStore(db)
    keys = [s["session_key"] for s in reopened.sessions()]
    assert keys == ["persisted"]


def test_events_without_session_key_are_stored_but_make_no_session(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "Notification"})  # no session key
    assert store.sessions() == []


def test_fork_tree_returns_parent_links(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "root"})
    # Lineage is written by Act 5; here we set it directly to prove the query.
    store._conn.execute(
        "INSERT INTO sessions "
        "(session_key, parent_session_key, started_at, updated_at) "
        "VALUES ('child', 'root', 1, 1)"
    )
    store._conn.commit()

    tree = {row["session_key"]: row["parent_session_key"] for row in store.fork_tree()}
    assert tree == {"root": None, "child": "root"}


def test_sweep_dead_flags_only_stale_heartbeat_sessions(tmp_path: Path) -> None:
    # sweep_dead returns the keys of launched tabs whose heartbeat went stale (the
    # server archives them); it never includes a fresh tab or a watched session.
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    now = 1_000_000

    # A heartbeat-tracked tab that last pinged 90s ago — killed, should be swept.
    bus.publish({"event_type": "SessionStart", "session_key": "killed", "_ts": now - 200_000})
    store.mark_heartbeat("killed")
    store.touch("killed", now - 90_000)

    # A heartbeat-tracked tab pinging 5s ago — alive, must survive.
    bus.publish({"event_type": "SessionStart", "session_key": "alive", "_ts": now - 200_000})
    store.mark_heartbeat("alive")
    store.touch("alive", now - 5_000)

    # A watched (hook-only) session, quiet for 10 minutes — NOT heartbeat-tracked,
    # must never be swept by the heartbeat path (it has the PID path instead).
    bus.publish({"event_type": "SessionStart", "session_key": "watched", "_ts": now - 600_000})

    swept = store.sweep_dead(now, stale_after_ms=60_000)

    assert swept == ["killed"]


def test_sweep_dead_skips_already_at_rest_sessions(tmp_path: Path) -> None:
    # A stopped/archived launched session must not be re-swept (it's at rest).
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    now = 1_000_000
    bus.publish({"event_type": "SessionStart", "session_key": "s", "_ts": now - 200_000})
    store.mark_heartbeat("s")
    store.touch("s", now - 90_000)
    store.set_state("s", "stopped", now=now - 80_000)

    assert store.sweep_dead(now, stale_after_ms=60_000) == []


def test_live_watched_lists_watched_sessions_with_a_pid(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    store.record(
        {"event_type": "SessionStart", "session_key": "w", "agent_pid": 4242, "_ts": 1, "_id": "a"}
    )
    # A launched session is excluded (it uses the heartbeat path, not PID).
    store.record({"event_type": "SessionStart", "session_key": "L", "_ts": 1, "_id": "b"})
    store.mark_heartbeat("L")

    watched = store.live_watched()
    assert watched == [{"session_key": "w", "agent_pid": 4242}]


def test_launched_flag_is_sticky(tmp_path: Path) -> None:
    """A session launched by Duckterm stays launched even when later watched
    hook events (which carry no `launched`) arrive for the same key."""
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)

    bus.publish({"event_type": "SessionStart", "session_key": "s1", "launched": True})
    assert store.session("s1")["launched"] == 1

    # A plain hook event (no launched field) must not downgrade it.
    bus.publish({"event_type": "PreToolUse", "session_key": "s1", "tool_name": "Bash"})
    assert store.session("s1")["launched"] == 1


def test_watched_session_is_not_launched(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "w1"})  # no launched
    assert store.session("w1")["launched"] == 0


def test_delete_removes_session_and_its_events(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1"})
    bus.publish({"event_type": "PreToolUse", "session_key": "s1", "tool_name": "Edit"})

    assert store.delete_session("s1") is True
    assert store.session("s1") is None
    assert store.events_for("s1") == []


def test_delete_missing_session_returns_false(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    assert store.delete_session("nope") is False


def test_delete_removes_checkpoint_markdown_dir(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # The checkpoint markdown lives under DUCKTERM_HOME (not the DB), so the
    # delete cascade must remove it from disk too — else .md files orphan.
    from duckterm.persistence.checkpoints import markdown_dir, write_markdown

    home = tmp_path / "home"
    monkeypatch.setenv("DUCKTERM_HOME", str(home))
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1"})
    write_markdown("s1", 1, "# cp\n")
    assert markdown_dir("s1").exists()

    assert store.delete_session("s1") is True
    assert not markdown_dir("s1").exists()  # gone from disk, not orphaned


def test_terminated_keys_lists_only_terminated(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "live"})
    bus.publish({"event_type": "SessionStart", "session_key": "dead"})
    bus.publish({"event_type": "SessionEnd", "session_key": "dead"})

    assert store.terminated_keys() == ["dead"]


def test_deleted_session_is_not_resurrected_by_later_events(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1", "cwd": "/repo"})

    assert store.delete_session("s1") is True
    # The terminal is still alive and keeps firing — must NOT recreate the row.
    bus.publish({"event_type": "PreToolUse", "session_key": "s1", "tool_name": "Edit"})
    bus.publish({"event_type": "Notification", "session_key": "s1"})
    assert store.session("s1") is None

    # Deleted stays deleted: not even SessionEnd/SessionStart resurrects it.
    bus.publish({"event_type": "SessionEnd", "session_key": "s1"})
    bus.publish({"event_type": "SessionStart", "session_key": "s1", "cwd": "/repo"})
    assert store.session("s1") is None

    # Only clearing the tombstone (duckterm restart) brings it back.
    store.clear_tombstones()
    bus.publish({"event_type": "SessionStart", "session_key": "s1", "cwd": "/repo"})
    assert store.session("s1") is not None


def test_purge_test_sessions_removes_only_flagged(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "real"})
    bus.publish({"event_type": "SessionStart", "session_key": "seed", "test": True})
    bus.publish({"event_type": "PreToolUse", "session_key": "seed", "tool_name": "Bash"})

    purged = store.purge_test_sessions()

    assert purged == ["seed"]
    keys = {s["session_key"] for s in store.sessions()}
    assert keys == {"real"}
    # All of the test session's data is gone, and it left no tombstone.
    assert store.events_for("seed") == []
    assert store.is_tombstoned("seed") is False


def test_test_flag_is_sticky(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s", "test": True})
    # A later event without the flag must not clear it.
    bus.publish({"event_type": "PreToolUse", "session_key": "s", "tool_name": "Read"})
    assert store.session("s")["test"] == 1


def test_set_meta_group_assigns_changes_and_clears(tmp_path: Path) -> None:
    """A session's folder group can be set, changed, and cleared. Empty string
    ungroups (stores NULL); None leaves it unchanged."""
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s"})

    assert store.session("s")["grp"] is None  # ungrouped by default

    store.set_meta("s", group="payments")
    assert store.session("s")["grp"] == "payments"

    # Setting name/notes must not disturb the group.
    store.set_meta("s", name="checkout")
    assert store.session("s")["grp"] == "payments"

    store.set_meta("s", group="auth")  # move folders
    assert store.session("s")["grp"] == "auth"

    store.set_meta("s", group="")  # ungroup -> NULL
    assert store.session("s")["grp"] is None


def test_set_meta_group_missing_session_returns_false(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    assert store.set_meta("nope", group="x") is False


def test_folders_listed_from_explicit_and_used(tmp_path: Path) -> None:
    """folders() returns explicitly-created folders plus any a session references,
    sorted case-insensitively."""
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1"})

    store.create_folder("Zeta")  # empty folder still listed
    store.set_meta("s1", group="alpha")  # used folder

    assert store.folders() == ["alpha", "Zeta"]


def test_delete_folder_ungroups_its_sessions(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s1"})
    store.set_meta("s1", group="payments")
    assert store.session("s1")["grp"] == "payments"

    store.delete_folder("payments")
    assert "payments" not in store.folders()
    assert store.session("s1")["grp"] is None  # session returns to ungrouped


def test_create_folder_is_idempotent(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "db.sqlite")
    store.create_folder("dup")
    store.create_folder("dup")
    assert store.folders().count("dup") == 1


def test_move_folder_renames_subtree_and_sessions(tmp_path):
    """Folders nest by path: moving one re-prefixes its subfolders and every
    session grouped under them; moving into your own subtree is refused."""
    import pytest

    from duckterm.persistence.history import HistoryStore

    store = HistoryStore(tmp_path / "db.sqlite")
    store.create_folder("orders", now=1)
    store.create_folder("orders/refunds", now=2)
    store.create_folder("billing", now=3)
    store.record({"event_type": "SessionStart", "session_key": "s1", "_ts": 4, "_id": "a"})
    store.set_meta("s1", group="orders/refunds")

    assert store.move_folder("orders", "billing/orders") is True
    assert "billing/orders" in store.folders()
    assert "billing/orders/refunds" in store.folders()
    assert "orders" not in store.folders()
    assert store.session("s1")["grp"] == "billing/orders/refunds"

    with pytest.raises(ValueError):
        store.move_folder("billing", "billing/orders/deeper")  # own subtree

    # Deleting a parent cascades: subfolders go, sessions ungroup.
    store.delete_folder("billing")
    assert store.folders() == []
    assert store.session("s1")["grp"] is None


def test_schema_version_is_stamped_on_a_fresh_db(tmp_path: Path) -> None:
    import sqlite3

    from duckterm.persistence.history import _SCHEMA_VERSION

    db = tmp_path / "db.sqlite"
    HistoryStore(db).close()
    v = sqlite3.connect(str(db)).execute("PRAGMA user_version").fetchone()[0]
    assert v == _SCHEMA_VERSION


def test_refuses_to_open_a_newer_schema(tmp_path: Path) -> None:
    """A DB migrated forward by a newer DuckTerm (higher user_version) must be
    refused, not silently mis-read — the prod-opens-beta's-DB data-loss case."""
    import sqlite3

    from duckterm.persistence.history import SchemaTooNewError

    db = tmp_path / "db.sqlite"
    HistoryStore(db).close()  # stamps the current version
    # Simulate a future build having bumped the schema.
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA user_version = 999")
    conn.commit()
    conn.close()

    with pytest.raises(SchemaTooNewError, match="schema v999"):
        HistoryStore(db)


def test_folders_include_implied_ancestors(tmp_path: Path) -> None:
    """A session grouped under a nested path must surface every ancestor —
    the left-panel tree renders from top-level roots, so a missing parent
    made the whole subtree (and its sessions) invisible."""
    store = HistoryStore(tmp_path / "db.sqlite")
    bus = make_bus(store)
    bus.publish({"event_type": "SessionStart", "session_key": "s"})
    store.set_meta("s", group="a/b/c")

    assert store.folders() == ["a", "a/b", "a/b/c"]
