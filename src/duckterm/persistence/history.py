"""Durable mirror of the event stream in SQLite at ~/.duckterm/db.sqlite.

The in-memory EventBus ring is the live tier; this is what survives a restart.
Every published event is inserted here and folded into its session row so that
GET /sessions can list past sessions (including terminated ones) without
replaying the whole event log.

Schema is created idempotently on open. Columns that later Acts fill
(worktree_path, branch, parent_session_key, intention, outcome_summary) exist
now but stay NULL until Acts 4/5/7 populate them.
"""

import contextlib
import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, cast

from duckterm import __version__, editions
from duckterm.core import events
from duckterm.core.session_api import SYSTEM_SENDERS, SessionAPI
from duckterm.helpers import paths
from duckterm.helpers.metrics import classify
from duckterm.persistence import mail_analytics, native_identity
from duckterm.persistence.folder_chats import FolderChats
from duckterm.persistence.layouts import Layouts
from duckterm.persistence.saved_state import resolve_checkpoint, retention_predicate
from duckterm.runtimes.base import AT_REST_STATES, SessionState

Event = dict[str, Any]

SESSION_PIN_LIMIT = 30

# Bump when the schema shape changes (a new column, a table rebuild). Stamped
# into the DB's PRAGMA user_version after migrating. A server refuses to open a
# DB whose user_version is NEWER than this — the old-binary-on-new-DB case, e.g.
# a stable build opening a DB a beta build already migrated forward. Without the
# guard, the old code would silently mis-read or clobber the newer data. Additive
# column-adds are backward-compatible (old code ignores extra columns), so this
# is a floor for "safe to open," not a hard per-version lock.
# v3 keeps enrollment synchronized with folder moves and automatically enrolls sessions.
# v4 persists session pins for the owner's Focus view (PR #78).
# v5 added collaboration work tables (PR #84). The owner deferred that feature and
# its code was reverted, but installed DBs are already stamped v5 and keep the
# (now unused) tables and session_questions columns. Keep those rows on migration.
# v6 retains analytics at deletion. Older sweep code would lose these counts.
# v7 persists restart requests and model preferences on the session.
# v8 persists archive grace periods so a quit cannot lose an acknowledged archive.
# v9 was the unreleased fork-merge candidate. v10 shipped Folder Tasks first.
# v11 adds fork merges to v10, including installations that never had v9.
# v12 protects checkpoint references; older expiry writers must refuse this DB.
_SCHEMA_VERSION = 12


class SchemaTooNewError(RuntimeError):
    """The database was written by a newer DuckTerm than this one."""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS fork_merges (
 id TEXT PRIMARY KEY, child TEXT NOT NULL, parent TEXT NOT NULL,
 summary TEXT NOT NULL, keep_open INTEGER NOT NULL, created_at INTEGER NOT NULL,
 message_id TEXT, delivery TEXT NOT NULL DEFAULT 'pending next turn'
);

CREATE TABLE IF NOT EXISTS sessions (
    session_key         TEXT PRIMARY KEY,
    runtime             TEXT,
    repo_path           TEXT,
    worktree_path       TEXT,
    branch              TEXT,
    parent_session_key  TEXT REFERENCES sessions(session_key),
    compare_group       TEXT,
    intention           TEXT,
    outcome_summary     TEXT,
    name                TEXT,
    notes               TEXT,
    state               TEXT NOT NULL DEFAULT 'busy',
    source_app          TEXT,
    cwd                 TEXT,
    last_event_type     TEXT,
    last_tool           TEXT,
    event_count         INTEGER NOT NULL DEFAULT 0,
    started_at          INTEGER NOT NULL,
    updated_at          INTEGER NOT NULL,
    ended_at            INTEGER,
    heartbeat           INTEGER NOT NULL DEFAULT 0,
    last_seen           INTEGER,
    tty                 TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id           TEXT PRIMARY KEY,
    session_key  TEXT,
    event_type   TEXT,
    ts           INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_key, ts);
CREATE TABLE IF NOT EXISTS metrics (
    session_key TEXT NOT NULL,
    kind        TEXT NOT NULL,
    count       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session_key, kind)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    id          TEXT PRIMARY KEY,
    session_key TEXT NOT NULL,
    label       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    record_json TEXT NOT NULL DEFAULT '{}',
    markdown_path TEXT,
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tombstones (
    session_key TEXT PRIMARY KEY,
    deleted_at  INTEGER NOT NULL
);
-- Sub-agents an agent spawns via the Task tool. Keyed to the parent session by
-- session_key (Claude shares the parent's session_id across sub-agent events;
-- agent_id distinguishes each sub-agent). One row per sub-agent; state flips to
-- 'done' on SubagentStop. Powers the per-parent sub-agent tree in the UI.
CREATE TABLE IF NOT EXISTS subagents (
    agent_id     TEXT PRIMARY KEY,
    session_key  TEXT NOT NULL,
    agent_type   TEXT,
    agent_prompt TEXT,
    state        TEXT NOT NULL DEFAULT 'running',
    started_at   INTEGER NOT NULL,
    ended_at     INTEGER
);
CREATE INDEX IF NOT EXISTS idx_subagents_session ON subagents(session_key);
-- Annotations a user makes on an agent's rendered response (HTML-annotation
-- mode): a quoted span + the user's note. Stored so they persist and so the
-- note can be sent back to the agent as a follow-up.
CREATE TABLE IF NOT EXISTS message_pins (
    session_key TEXT NOT NULL,
    message_key TEXT NOT NULL,
    message_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (session_key, message_key)
);
CREATE TABLE IF NOT EXISTS annotations (
    id          TEXT PRIMARY KEY,
    session_key TEXT NOT NULL,
    quote       TEXT NOT NULL,
    note        TEXT NOT NULL,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_annotations_session ON annotations(session_key);
-- Left-panel folders. Stored on their own so an empty folder (created before any
-- session is moved into it) persists. Session membership lives in sessions.grp.
-- Installable harnesses (suites of skills/hooks/sub-agents, e.g. uv-suite)
-- the user registered by path. The manifest is re-read from disk on use, so
-- only the pointer lives here.
CREATE TABLE IF NOT EXISTS harnesses (
    name          TEXT PRIMARY KEY,
    path          TEXT NOT NULL,
    registered_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS folders (
    name       TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL
);
"""


def session_key_of(event: Event) -> str | None:
    key = event.get("session_key") or event.get("uvs_session_id") or event.get("session_id")
    return str(key) if key else None


def _is_idle_notice(event: Event) -> bool:
    # Older Claude Code builds send only the message text, not notification_type.
    return event.get("notification_type") == "idle_prompt" or str(
        event.get("message") or ""
    ).startswith("Claude is waiting for your input")


def background_task_count(event: Event) -> int:
    """Count Claude's native in-flight snapshot, not scheduled future wakeups."""
    tasks = event.get("background_tasks")
    if not isinstance(tasks, list):
        return 0
    return len(
        {
            task["id"]
            for task in tasks
            if isinstance(task, dict)
            and isinstance(task.get("id"), str)
            and task["id"]
            and task.get("status") in ("running", "pending")
        }
    )


def derive_state(event: Event, prev: SessionState | None) -> SessionState:
    # An explicit lifecycle marker (a deliberate stop/archive/sweep) always wins.
    if prev == "merged" or event.get("lifecycle") == "merged":
        return "merged"
    lifecycle = event.get("lifecycle")
    if lifecycle == "archived":
        return "archived"
    if lifecycle == "stopped":
        return "stopped"
    if lifecycle == "interrupted":
        return "interrupted"
    # A stopped, interrupted, or archived session is at rest: only an explicit
    # resume (SessionStart) revives it. A stray late event — including the
    # resumed-then-exited agent's SessionEnd — must NOT flip it (e.g. archived
    # -> terminated). This guard runs before the SessionEnd/terminated rule on
    # purpose.
    if (
        prev in ("stopped", "interrupted", "archived")
        and event.get("event_type") != events.SESSION_START
    ):
        return prev
    if lifecycle == "terminated" or event.get("event_type") == events.SESSION_END:
        return "terminated"
    match event.get("event_type"):
        case "NativeStatus" if event.get("runtime") == "opencode":
            native = event.get("native_state")
            if native in ("idle", "busy", "waiting", "unknown"):
                return cast(SessionState, native)
            return prev or "unknown"
        case "Notification" if _is_idle_notice(event):
            # Claude Code notifies ~60s after a turn ends with nothing to answer.
            # Counting that as waiting flooded the "needs you" count with idle
            # sessions and hid the real permission prompts among them.
            return "busy" if background_task_count(event) else "idle"
        case "Notification" if event.get("notification_type") == "auth_success":
            return prev or "busy"
        case "PermissionRequest" if event.get("auto_reviewed"):
            # Codex's own reviewer settles nearly every request and the command
            # runs on; the server flips it to waiting once a prompt shows.
            return "busy"
        case "PermissionRequest" | "Notification":
            return "waiting"
        case "SessionStart" if prev == "idle":
            # Claude Code sends SessionStart again inside a live session when it
            # compacts an idle conversation, about an hour after the last turn.
            # No turn follows, so no Stop does either: counting it as busy left
            # idle agents "busy" for weeks, and Oracle never told them of mail.
            return prev
        case "PreToolUse" | "PostToolUse" | "UserPromptSubmit" | "SessionStart":
            # PostToolUse means a tool just finished — the agent is still mid-turn.
            # Only `Stop` (turn ended) is idle. Treating PostToolUse as idle made
            # sessions flap busy<->idle on every tool call.
            return "busy"
        case "Stop":
            return "busy" if background_task_count(event) else "idle"
        case _:
            return prev or "busy"


# Columns added to `sessions` after the first release. CREATE TABLE IF NOT
# EXISTS won't add these to a pre-existing DB, so we ALTER them in on open.
_SESSIONS_COLUMNS = {
    "merged_into": "TEXT",
    "restart_json": "TEXT",
    "archive_json": "TEXT",
    "pinned": "INTEGER NOT NULL DEFAULT 0 CHECK (pinned IN (0, 1))",
    # When the session last started waiting on the owner; NULL once the owner
    # attended to it. The raised hand stays up until then, whatever the agent
    # does next (owner decision, 2026-09-30).
    "attention_since": "INTEGER",
    "runtime": "TEXT",
    # Model id observed in the session's transcript (e.g. "claude-fable-5").
    # Persisted so AGENTS.md rule scopes like "claude-code/fable-5" can match
    # sessions whose transcript is gone. NULL when the runtime doesn't expose it.
    "model": "TEXT",
    "repo_path": "TEXT",
    "worktree_path": "TEXT",
    "branch": "TEXT",
    "parent_session_key": "TEXT",
    "compare_group": "TEXT",
    # A freeform folder label for organizing the left panel. NULL = ungrouped.
    # Sessions sharing a grp string render under one collapsible header.
    "grp": "TEXT",
    "intention": "TEXT",
    "outcome_summary": "TEXT",
    "name": "TEXT",
    "notes": "TEXT",
    "source_app": "TEXT",
    "cwd": "TEXT",
    "last_event_type": "TEXT",
    "last_tool": "TEXT",
    "ended_at": "INTEGER",
    "heartbeat": "INTEGER NOT NULL DEFAULT 0",
    # 1 when Duckterm launched the session itself (vs a watched/hook session).
    # Set once at creation from the SessionStart event; never cleared, so the
    # watched/launched badge is stable regardless of later events or sweeps.
    "launched": "INTEGER NOT NULL DEFAULT 0",
    # 1 when the session was created for testing/seeding (SessionStart carried
    # test:true). Lets `purge-test` delete all test data deterministically
    # instead of guessing by key prefix, so tests never pollute real history.
    "test": "INTEGER NOT NULL DEFAULT 0",
    "last_seen": "INTEGER",
    "tty": "TEXT",
    # The shell command the agent was launched with, recorded from SessionStart.
    # Resume relaunches THIS for agents with no native conversation resume —
    # without it a generic/custom agent would be "resumed" as a bare `claude`.
    "command": "TEXT",
    # The agent process's pid (the hook's $PPID). For a watched session — which
    # has no heartbeat — this is how the liveness sweep tells a still-running
    # agent from one whose terminal was closed.
    "agent_pid": "INTEGER",
    # Running progress digest, JSON {deliverables, learnings, next_actions} —
    # regenerated every few turns (core/progress.py) and shown in the right
    # panel. progress_at is its wall-clock stamp (ms).
    "progress": "TEXT",
    "progress_at": "INTEGER",
}


class HistoryStore:
    def __init__(
        self, db_path: Path | None = None, *, edition: editions.EditionConfig | None = None
    ) -> None:
        edition = edition or editions.configured()
        path = db_path if db_path is not None else paths.db_path()
        self.path = path
        self.folder_chats = FolderChats(path.parent / "folder-chats.json", self.folders)
        self.layouts = Layouts(path.parent / "layouts.json", self.folders)
        # Separate file: an older build validates every surface in layouts.json
        # and would quarantine the whole file on seeing an unknown "home" slot.
        self.home_layout = Layouts(path.parent / "home-layout.json", self.folders)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=True)
        self._conn.row_factory = sqlite3.Row
        self._native_identities = native_identity.IdentityCache(self._conn)
        # All access belongs to the creating thread; workers receive snapshots.
        # WAL and busy_timeout handle contention with independent connections,
        # not concurrent use of this connection by background workers.
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        # Refuse a DB written by a newer DuckTerm — opening it with older code
        # would silently mis-read or clobber the newer schema (the prod-opens-a-
        # beta-migrated-DB case). A fresh DB reports user_version 0, which passes.
        db_version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        if db_version > _SCHEMA_VERSION:
            raise SchemaTooNewError(
                f"database at {path} is schema v{db_version}, but this DuckTerm "
                f"supports up to v{_SCHEMA_VERSION} — upgrade DuckTerm, or point "
                f"DUCKTERM_HOME/DUCKTERM_INSTANCE at a matching data dir."
            )
        if (
            db_version < _SCHEMA_VERSION
            and self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1"
            ).fetchone()
        ):
            from duckterm.persistence.migration_backup import before_migration

            try:
                before_migration(path, db_version, _SCHEMA_VERSION, __version__)
            except Exception:
                self._conn.close()
                raise
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_connector_usage "
            "ON events(json_extract(payload_json, '$.tool_name'), ts) "
            "WHERE event_type = 'PreToolUse' AND "
            "json_extract(payload_json, '$.tool_name') LIKE 'mcp!_!_%' ESCAPE '!'"
        )
        from duckterm.core.folder_tasks import FolderTasks, migrate

        self._conn.commit()
        migrate(self._conn, path.parent)
        self.folder_tasks = FolderTasks(self._conn)
        self.session_api = SessionAPI(
            self._conn, path.parent / "session-credentials", edition=edition
        )
        from duckterm.core.fork_merges import ForkMerges

        self.fork_merges = ForkMerges(self)
        self.session_api.before_retire = self._retain_mail
        self.fork_merges.refresh_checkpoints()
        self.artifacts = self.session_api.artifacts
        mail_analytics.initialize(self._conn)
        self.session_api.backfill()
        # Stamp the current version after migrating so a later older binary is
        # refused. (Can't parameterize a PRAGMA; the value is our own int.)
        self._conn.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        if self.session_api.edition.includes("inbox"):
            self.session_api._sweep(force_retire=True)
        # Retention: hooks write thousands of event rows a day and nothing
        # else ever deletes them — sweep everything older than 30 days at
        # startup so the DB doesn't grow without bound. Session rows stay.
        cutoff = int((time.time() - 30 * 86400) * 1000)
        mail_analytics.retire_events(
            self._conn, "ts < ? AND " + retention_predicate("events"), (cutoff,)
        )
        self._conn.commit()

    def _retain_mail(self) -> None:
        self.folder_chats.refresh_dispatches(self._conn)
        self.fork_merges.refresh_checkpoints()

    def _migrate(self) -> None:
        """Add any columns missing from an older sessions table; rebuild the
        checkpoints table if it predates the 'session record' shape."""
        existing = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        for column, sql_type in _SESSIONS_COLUMNS.items():
            if column not in existing:
                self._conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} {sql_type}")

        # Older versions displayed launch names from SSE but never persisted
        # them on the row. Recover only missing names; owner renames (including
        # an explicitly empty name) and existing source_app remain untouched.
        self._conn.execute(
            "UPDATE sessions SET name = ("
            "SELECT json_extract(e.payload_json, '$.name') FROM events e "
            "WHERE e.session_key = sessions.session_key AND e.event_type = 'SessionStart' "
            "AND json_type(e.payload_json, '$.name') = 'text' "
            "AND json_extract(e.payload_json, '$.name') != '' "
            "ORDER BY e.ts ASC, e.rowid ASC LIMIT 1) WHERE name IS NULL"
        )

        # Repair active links to explicitly deleted parents without changing
        # fork history or guessing about parents whose events have not arrived.
        self._conn.execute(
            "UPDATE sessions SET parent_session_key = NULL "
            "WHERE parent_session_key IN (SELECT session_key FROM tombstones)"
        )

        cp_cols = {
            row["name"] for row in self._conn.execute("PRAGMA table_info(checkpoints)").fetchall()
        }
        # Old checkpoints stored a git-stash sha; the new record table is keyed by
        # `id`. The old rows were disposable rollback points, so drop and recreate.
        if cp_cols and "record_json" not in cp_cols:
            self._conn.execute("DROP TABLE checkpoints")
            self._conn.executescript(_SCHEMA)

    def record(self, event: Event) -> None:
        with self._conn:
            self._record(event)

    def _record(self, event: Event) -> None:
        """Persist an event and fold it into its session row. Called for every
        published event (the EventBus sink)."""
        key = session_key_of(event)
        # "owner" and "autopilot" name system senders in mail, never an agent
        # session: a session under either key would send as that system.
        if key in SYSTEM_SENDERS:
            return
        # A deleted session whose terminal is still alive keeps firing events.
        # Drop ALL of them — deleted stays deleted (no resurrection, even by a
        # SessionEnd/SessionStart). `clear_tombstones()` (duckterm restart) is
        # the only way back, for a session deleted by mistake.
        if key is not None and self._is_tombstoned(key):
            if event.get("_assigned_native_id"):
                raise ValueError("Cannot assign conversation identity to a deleted session")
            return
        parent = event.get("parent_session_key")
        if parent and self._is_tombstoned(str(parent)):
            # Also sanitize the live event fan-out: a supervisor retains its
            # original launch metadata after its parent has been removed.
            event["parent_session_key"] = None
        self._conn.execute(
            "INSERT OR IGNORE INTO events (id, session_key, event_type, ts, payload_json) "
            "VALUES (?, ?, ?, ?, json(?))",
            (
                event["_id"],
                key,
                event.get("event_type"),
                event["_ts"],
                json.dumps(event),
            ),
        )
        # Enrich only the state fold and live stream. The stored idle observation
        # stays metadata-only: repeating a known task snapshot is not new memory.
        if key and _is_idle_notice(event) and "background_tasks" not in event:
            tasks = self.background_tasks(key)
            if tasks:
                event["background_tasks"] = tasks
        etype = event.get("event_type")
        if etype == events.MERGE_DELIVERED:
            # Server bookkeeping for the merge checkpoint, not agent activity:
            # it must not move the session's state, last event or settle time.
            self._conn.commit()
            return
        if etype in (events.SUBAGENT_START, events.SUBAGENT_STOP):
            # A sub-agent event shares the parent's session_id, so it would
            # otherwise fold into the PARENT's row. Record it as a sub-agent
            # instead and don't touch the session table or metrics.
            if key is not None:
                self._record_subagent(key, event)
                # SubagentStop carries the parent's authoritative task snapshot.
                # It can settle a completed parent turn, never an active turn or wait.
                latest = self.latest_turn_event(key)
                row = self.session(key)
                if (
                    isinstance(event.get("background_tasks"), list)
                    and latest
                    and latest.get("event_type") == events.STOP
                    and row
                    and row["state"] in ("busy", "idle")
                ):
                    state = "busy" if background_task_count(event) else "idle"
                    self._conn.execute(
                        "UPDATE sessions SET state = ? WHERE session_key = ?", (state, key)
                    )
            self._conn.commit()
            return
        if key is not None:
            self._upsert_session(key, event)
            native_identity.record(self._conn, key, event)
            from duckterm.agents import hook_connection

            hook_connection.record(self._conn, key, event)
            row = self.session(key)
            if row and row["state"] in AT_REST_STATES:
                # A late SessionEnd after a stop or interruption must not cancel
                # resumable work. Archive and permanent ends still cancel it.
                self.session_api.revoke(
                    key, cancel_pending=row["state"] not in ("stopped", "interrupted")
                )
            elif row:
                self.session_api.ensure(key)
            kind = classify(event)
            if kind is not None:
                self._bump_metric(key, kind)
        self._conn.commit()

    def _record_subagent(self, session_key: str, event: Event) -> None:
        agent_id = event.get("agent_id")
        if not agent_id:
            return  # without an id we can't distinguish or update it
        ts = int(event["_ts"])
        if event.get("event_type") == events.SUBAGENT_START:
            self._conn.execute(
                "INSERT INTO subagents "
                "(agent_id, session_key, agent_type, agent_prompt, state, started_at) "
                "VALUES (?, ?, ?, ?, 'running', ?) "
                "ON CONFLICT(agent_id) DO UPDATE SET "
                "  agent_type = excluded.agent_type, agent_prompt = excluded.agent_prompt",
                (
                    str(agent_id),
                    session_key,
                    event.get("agent_type"),
                    event.get("agent_prompt"),
                    ts,
                ),
            )
        else:  # SubagentStop
            self._conn.execute(
                "UPDATE subagents SET state = 'done', ended_at = ? WHERE agent_id = ?",
                (ts, str(agent_id)),
            )

    def background_tasks(self, key: str) -> list[dict[str, Any]]:
        """Latest native snapshot, bounded by the current harness run.

        Missing fields on older harnesses are unknown, never an invented task.
        Existing event storage retains the snapshot across server restarts.
        """
        row = self._conn.execute(
            "SELECT payload_json FROM events WHERE session_key = ? AND "
            "(event_type IN ('SessionStart', 'SessionEnd', 'Stop') OR "
            "(event_type = 'SubagentStop' AND "
            "json_type(payload_json, '$.background_tasks') = 'array')) "
            "ORDER BY rowid DESC LIMIT 1",
            (key,),
        ).fetchone()
        event = json.loads(row[0]) if row else {}
        tasks = event.get("background_tasks")
        if event.get("event_type") in (events.SESSION_START, events.SESSION_END):
            return []
        return tasks if isinstance(tasks, list) else []

    def subagents_by_session(self) -> dict[str, list[dict[str, Any]]]:
        """All sub-agents grouped by parent session_key, for one /sessions fetch."""
        rows = self._conn.execute(
            "SELECT session_key, agent_id, agent_type, agent_prompt, state, started_at, ended_at "
            "FROM subagents ORDER BY started_at DESC"
        ).fetchall()
        out: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r["session_key"], []).append(dict(r))
        return out

    def add_annotation(
        self,
        ann_id: str,
        session_key: str,
        quote: str,
        note: str,
        ts: int,
        *,
        message_key: str | None = None,
    ) -> None:
        # Like artifact feedback, message feedback carries its source reference
        # in the existing quote field. No duplicate transcript or schema change.
        if message_key is not None:
            quote = json.dumps(
                {
                    "type": "message_annotation",
                    "version": 1,
                    "message_key": message_key,
                    "quote": quote,
                }
            )
        self._conn.execute(
            "INSERT INTO annotations (id, session_key, quote, note, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (ann_id, session_key, quote, note, ts),
        )
        self._conn.commit()

    def message_pins(self, session_key: str) -> list[dict[str, Any]]:
        """Saved messages remain readable even after their transcript disappears."""
        rows = self._conn.execute(
            "SELECT message_key, message_json, created_at FROM message_pins "
            "WHERE session_key = ? ORDER BY created_at, message_key",
            (session_key,),
        )
        return [
            {
                "message_key": row["message_key"],
                "message": json.loads(row["message_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def add_message_pin(self, session_key: str, message: dict[str, object]) -> None:
        self._conn.execute(
            "INSERT OR IGNORE INTO message_pins "
            "(session_key, message_key, message_json, created_at) VALUES (?, ?, ?, ?)",
            (session_key, message["message_key"], json.dumps(message), int(time.time() * 1000)),
        )
        self._conn.commit()

    def remove_message_pin(self, session_key: str, message_key: str) -> None:
        self._conn.execute(
            "DELETE FROM message_pins WHERE session_key = ? AND message_key = ?",
            (session_key, message_key),
        )
        self._conn.commit()

    def annotations(self, session_key: str) -> list[dict[str, Any]]:
        """A session's annotations, oldest first."""
        rows = self._conn.execute(
            "SELECT id, quote, note, created_at FROM annotations "
            "WHERE session_key = ? ORDER BY created_at",
            (session_key,),
        ).fetchall()
        annotations = [dict(r) for r in rows]
        for annotation in annotations:
            try:
                source = json.loads(annotation["quote"])
            except (TypeError, ValueError):
                continue
            if (
                isinstance(source, dict)
                and source.get("type") == "message_annotation"
                and source.get("version") == 1
                and isinstance(source.get("quote"), str)
                and isinstance(source.get("message_key"), str)
            ):
                annotation["quote"] = source["quote"]
                annotation["message_key"] = source["message_key"]
        return annotations

    def is_tombstoned(self, key: str) -> bool:
        """Whether a session was deleted and not yet revived by a SessionStart."""
        row = self._conn.execute(
            "SELECT 1 FROM tombstones WHERE session_key = ?", (key,)
        ).fetchone()
        return row is not None

    _is_tombstoned = is_tombstoned  # internal alias (kept for existing callers)

    def _lift_tombstone(self, key: str) -> None:
        self._conn.execute("DELETE FROM tombstones WHERE session_key = ?", (key,))
        self._conn.commit()

    def clear_tombstones(self) -> int:
        """Forget all deletions, so any still-running agent's events flow again
        and its session reappears. `duckterm restart` calls this — the escape
        hatch for sessions deleted by mistake while their agent kept running.
        Returns how many tombstones were cleared."""
        cur = self._conn.execute("DELETE FROM tombstones")
        self._conn.commit()
        return cur.rowcount

    def _bump_metric(self, key: str, kind: str) -> None:
        self._conn.execute(
            "INSERT INTO metrics (session_key, kind, count) VALUES (?, ?, 1) "
            "ON CONFLICT(session_key, kind) DO UPDATE SET count = count + 1",
            (key, kind),
        )

    def metrics(self, key: str) -> dict[str, int]:
        """Per-kind counts (e.g. build/test) recorded for a session."""
        rows = self._conn.execute(
            "SELECT kind, count FROM metrics WHERE session_key = ?", (key,)
        ).fetchall()
        return {r["kind"]: r["count"] for r in rows}

    def session_id_for(self, key: str) -> str | None:
        native_id = self.native_identity(key)["native_id"]
        return str(native_id) if native_id else None

    def native_identity(self, key: str) -> dict[str, Any]:
        """Identity evidence only; a recorded ID does not prove a transcript exists."""
        return self._native_identities.read(key)

    def add_checkpoint(
        self,
        *,
        checkpoint_id: str,
        session_key: str,
        label: str,
        summary: str,
        record: dict[str, Any],
        markdown_path: str | None,
        created_at: int,
    ) -> None:
        """Persist a checkpoint record (summary + raw record JSON) for a session."""
        self._conn.execute(
            "INSERT INTO checkpoints "
            "(id, session_key, label, summary, record_json, markdown_path, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                checkpoint_id,
                session_key,
                label,
                summary,
                json.dumps(record),
                markdown_path,
                created_at,
            ),
        )
        self._conn.commit()

    def set_checkpoint_markdown(self, checkpoint_id: str, markdown_path: str) -> None:
        """Fill in a checkpoint's markdown path after the file is written — the
        row is inserted first (source of truth), the file second, so a crash
        between them leaves this NULL rather than pointing at a missing file."""
        self._conn.execute(
            "UPDATE checkpoints SET markdown_path = ? WHERE id = ?",
            (markdown_path, checkpoint_id),
        )
        self._conn.commit()

    def checkpoints(self, key: str) -> list[dict[str, Any]]:
        """A session's checkpoint records, newest first."""
        rows = self._conn.execute(
            "SELECT id, label, summary, record_json, markdown_path, created_at "
            "FROM checkpoints WHERE session_key = ? ORDER BY created_at DESC",
            (key,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["record"] = json.loads(d.pop("record_json"))
            except (ValueError, TypeError):
                d["record"] = {"format": "unreadable"}
            out.append(resolve_checkpoint(self._conn, key, d))
        return out

    def latest_checkpoint(self, key: str) -> dict[str, Any] | None:
        """The newest checkpoint only. checkpoints() resolves every one, which
        costs a revision read per checkpoint when only the newest is wanted.
        retained_sources is nearly all of a large record (8.4 of 8.4 MB on the
        owner's machine) and resolving never reads it, so SQLite drops it
        before Python parses the rest."""
        row = self._conn.execute(
            "SELECT id, label, summary, CASE WHEN json_valid(record_json) "
            "THEN json_remove(record_json, '$.retained_sources') ELSE record_json END "
            "AS record_json, markdown_path, created_at "
            "FROM checkpoints WHERE session_key = ? ORDER BY created_at DESC LIMIT 1",
            (key,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        try:
            d["record"] = json.loads(d.pop("record_json"))
        except (ValueError, TypeError):
            d["record"] = {"format": "unreadable"}
        return resolve_checkpoint(self._conn, key, d)

    def since_checkpoint(self, key: str, after: int, max_bytes: int) -> list[tuple[int, str, str]]:
        """Prompts and finished replies after `after` (ms), newest kept when
        they exceed max_bytes, returned oldest first as (ts, kind, text). Each
        text is cut to a quarter of the budget so one pasted log can't crowd
        out the rest."""
        rows = self._conn.execute(
            "SELECT ts, event_type, json_extract(payload_json, '$.prompt') AS prompt, "
            "json_extract(payload_json, '$.last_assistant_message') AS reply FROM events "
            "WHERE session_key = ? AND ts > ? AND event_type IN ('UserPromptSubmit', 'Stop') "
            "ORDER BY ts DESC",
            (key, after),
        )
        out: list[tuple[int, str, str]] = []
        used = 0
        for row in rows:
            prompt = row["event_type"] == "UserPromptSubmit"
            text = row["prompt"] if prompt else row["reply"]
            if not isinstance(text, str) or not text.strip():
                continue
            text = text.encode()[: max_bytes // 4].decode(errors="ignore")
            used += len(text.encode())
            if used > max_bytes:
                break
            out.append((row["ts"], "prompt" if prompt else "reply", text))
        out.reverse()
        return out

    def events_for(self, key: str, limit: int = 200) -> list[dict[str, Any]]:
        """The most recent events for a session, oldest-first, for building a
        checkpoint record."""
        rows = self._conn.execute(
            "SELECT payload_json FROM events WHERE session_key = ? ORDER BY ts DESC LIMIT ?",
            (key, limit),
        ).fetchall()
        events = [json.loads(r["payload_json"]) for r in rows]
        events.reverse()
        return events

    def set_intention(self, key: str, intention: str) -> None:
        """Record what a session set out to do (its launch prompt)."""
        self._conn.execute(
            "UPDATE sessions SET intention = ? WHERE session_key = ?", (intention, key)
        )
        self._conn.commit()

    def latest_turn_event(self, key: str) -> dict[str, Any] | None:
        # Insertion order resolves multiple hooks within the same millisecond.
        types = (
            events.SESSION_START,
            events.USER_PROMPT_SUBMIT,
            events.PRE_TOOL_USE,
            events.POST_TOOL_USE,
            events.PERMISSION_REQUEST,
            events.SESSION_END,
            events.STOP,
        )
        row = self._conn.execute(
            "SELECT payload_json FROM events WHERE session_key = ? AND event_type IN "
            "(?, ?, ?, ?, ?, ?, ?) ORDER BY rowid DESC LIMIT 1",
            (key, *types),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def restart_control(self, key: str) -> dict[str, Any]:
        row = self.session(key)
        return json.loads(row.get("restart_json") or "{}") if row else {}

    def set_restart_control(self, key: str, value: dict[str, Any]) -> None:
        self._conn.execute(
            "UPDATE sessions SET restart_json = ? WHERE session_key = ?",
            (json.dumps(value), key),
        )
        self._conn.commit()

    def set_harness_identity(
        self,
        key: str,
        runtime: str,
        command: str | None,
        model: str | None,
        *,
        control: dict[str, Any] | None = None,
    ) -> None:
        """Change only launch identity; preserve folder, worktree, tasks and notes."""
        self._conn.execute(
            "UPDATE sessions SET runtime = ?, command = ?, model = ?, agent_pid = NULL, "
            "restart_json = ? WHERE session_key = ?",
            (
                runtime,
                command,
                model,
                json.dumps(self.restart_control(key) if control is None else control),
                key,
            ),
        )
        self._conn.commit()

    def archive_request(self, key: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT archive_json FROM sessions WHERE session_key = ?", (key,)
        ).fetchone()
        return json.loads(row[0]) if row and row[0] else {}

    def archive_requests(self) -> list[dict[str, Any]]:
        return [
            json.loads(row[0])
            for row in self._conn.execute(
                "SELECT archive_json FROM sessions WHERE archive_json IS NOT NULL"
            )
        ]

    def set_archive_request(self, key: str, value: dict[str, Any] | None) -> None:
        self._conn.execute(
            "UPDATE sessions SET archive_json = ? WHERE session_key = ?",
            (json.dumps(value) if value else None, key),
        )
        self._conn.commit()

    def set_model(self, key: str, model: str) -> None:
        """Record the model a session runs on, first observed in its transcript."""
        self._conn.execute("UPDATE sessions SET model = ? WHERE session_key = ?", (model, key))
        self._conn.commit()

    def set_pinned(self, key: str, pinned: bool) -> bool:
        """Set a Focus pin. The conditional write enforces the global cap atomically.

        Returns False for a missing session; raises ValueError at the limit.
        Retrying an already-pinned session succeeds without replacing any pin.
        """
        cur = self._conn.execute(
            "UPDATE sessions SET pinned = ? WHERE session_key = ? "
            "AND (? = 0 OR pinned = 1 OR "
            "(SELECT COUNT(*) FROM sessions WHERE pinned = 1) < ?)",
            (int(pinned), key, int(pinned), SESSION_PIN_LIMIT),
        )
        self._conn.commit()
        if cur.rowcount:
            return True
        if self.session(key) is None:
            return False
        raise ValueError("Unpin one first")

    def set_meta(
        self,
        key: str,
        *,
        name: str | None = None,
        notes: str | None = None,
        group: str | None = None,
    ) -> bool:
        """Set a user-given name, personal notes, and/or folder group on a session
        (local only, never sent anywhere). For `group`, an empty string clears it
        (ungroups); None means "leave unchanged". Returns whether the session
        exists."""
        if name is not None:
            self._conn.execute("UPDATE sessions SET name = ? WHERE session_key = ?", (name, key))
        if notes is not None:
            self._conn.execute("UPDATE sessions SET notes = ? WHERE session_key = ?", (notes, key))
        if group is not None:
            self._conn.execute(
                "UPDATE sessions SET grp = ? WHERE session_key = ?",
                (group or None, key),  # "" -> NULL so ungrouped is consistently NULL
            )
            self.session_api.sync_memberships()
            if group:  # moving into a folder also ensures the folder exists
                self.create_folder(group)
        self._conn.commit()
        return self.session(key) is not None

    def count_events(self, event_type: str, since_ms: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM events WHERE event_type = ? AND ts >= ?",
            (event_type, since_ms),
        ).fetchone()
        return int(row[0])

    def count_session_events(self, session_key: str, event_type: str, since_ms: int) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM events WHERE session_key = ? AND event_type = ? AND ts > ?",
            (session_key, event_type, since_ms),
        ).fetchone()
        return int(row[0])

    def events_of_type(
        self, event_type: str, since_ms: int, limit: int = 50
    ) -> list[tuple[str, dict[str, Any], int]]:
        """(session key, payload, ts) of one event type across sessions, newest first."""
        rows = self._conn.execute(
            "SELECT session_key, payload_json, ts FROM events WHERE event_type = ? AND ts >= ? "
            "ORDER BY ts DESC LIMIT ?",
            (event_type, since_ms, limit),
        ).fetchall()
        return [(str(r["session_key"]), json.loads(r["payload_json"]), int(r["ts"])) for r in rows]

    def reader(self) -> contextlib.closing[sqlite3.Connection]:
        """A read-only connection for a scan run in a worker thread.

        `_conn` belongs to the loop's thread. This one sees only committed rows."""
        return contextlib.closing(
            sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        )

    def push_commands(self, since_ms: int) -> list[tuple[str, int, str, str]]:
        """(session key, ts, command, directory) for recorded shell commands
        that may push a branch, open a pull request or add a worktree (so a
        push from a worktree removed since still maps to its repository),
        oldest first. Test events and test sessions are left out, so a probe
        cannot take a real branch. The scan reads every recent event, so it opens its own
        read-only connection: callers run it in a worker, off the loop that
        owns `_conn`."""
        with self.reader() as conn:
            rows = conn.execute(
                "SELECT e.session_key, e.ts, "
                "json_extract(e.payload_json, '$.tool_input.command') AS c, "
                "COALESCE(json_extract(e.payload_json, '$.repo_path'), "
                "json_extract(e.payload_json, '$.cwd'), '') "
                "FROM events e LEFT JOIN sessions s ON s.session_key = e.session_key "
                "WHERE e.event_type = 'PreToolUse' AND e.ts >= ? "
                "AND NOT COALESCE(json_extract(e.payload_json, '$.test'), 0) "
                "AND NOT COALESCE(s.test, 0) "
                "AND (c LIKE '%push%' OR c LIKE '%pr create%' OR c LIKE '%worktree add%') "
                "ORDER BY e.ts",
                (since_ms,),
            ).fetchall()
        return [
            (str(row[0]), int(row[1]), str(row[2]), str(row[3]))
            for row in rows
            if row[0] and row[2]
        ]

    def last_event_ts(self, session_key: str, event_type: str) -> int:
        row = self._conn.execute(
            "SELECT MAX(ts) FROM events WHERE session_key = ? AND event_type = ?",
            (session_key, event_type),
        ).fetchone()
        return int(row[0] or 0)

    def connector_last_used(self) -> dict[str, tuple[int, int]]:
        """{connector: (last_ts_ms, call_count)} from harness tool calls.

        Harnesses name an MCP tool `mcp__<server>__<tool>`, and the server
        segment is the connector name because Duckterm writes that entry.
        Hook-derived: a harness without hooks contributes nothing, so a
        missing connector means "no recorded use", never "never used"."""
        rows = self._conn.execute(
            "SELECT json_extract(payload_json, '$.tool_name') AS tool, ts FROM events "
            "WHERE event_type = 'PreToolUse' AND tool LIKE 'mcp!_!_%' ESCAPE '!'"
        ).fetchall()
        used: dict[str, tuple[int, int]] = {}
        for row in rows:
            # Index numerically: sqlite3.Row and a plain tuple both support it,
            # so this survives the connection's row_factory changing either way.
            parts = str(row[0]).split("__")
            if len(parts) < 3 or not parts[1]:
                continue
            last, count = used.get(parts[1], (0, 0))
            used[parts[1]] = (max(last, int(row[1])), count + 1)
        return used

    def last_event(self, session_key: str, event_type: str) -> tuple[dict[str, Any], int] | None:
        """The newest event of a type for a session, with its timestamp."""
        row = self._conn.execute(
            "SELECT payload_json, ts FROM events WHERE session_key = ? AND event_type = ? "
            "ORDER BY ts DESC LIMIT 1",
            (session_key, event_type),
        ).fetchone()
        return (json.loads(row["payload_json"]), int(row["ts"])) if row else None

    def folders(self, *, include_test: bool = True) -> list[str]:
        """Folder names: those explicitly created plus any referenced by a
        session's group (so a folder never silently disappears), plus every
        implied ancestor — the tree renders from top-level roots, so a session
        grouped under "a/b" would be INVISIBLE if "a" were missing. Excluding
        test references preserves the explicitly registered folder catalog."""
        rows = self._conn.execute("SELECT name FROM folders").fetchall()
        used = self._conn.execute(
            "SELECT DISTINCT grp FROM sessions WHERE grp IS NOT NULL AND grp != ''"
            + ("" if include_test else " AND test = 0")
        ).fetchall()
        names = {r["name"] for r in rows} | {r["grp"] for r in used}
        for name in list(names):
            while "/" in name:
                name = name.rsplit("/", 1)[0]
                names.add(name)
        return sorted(names, key=str.lower)

    def create_folder(self, name: str, *, now: int | None = None) -> None:
        """Register a folder so an empty one persists. Idempotent."""
        ts = now if now is not None else 0
        self._conn.execute(
            "INSERT OR IGNORE INTO folders (name, created_at) VALUES (?, ?)", (name, ts)
        )
        self._conn.commit()

    def add_harness(self, name: str, path: str, ts: int) -> None:
        self._conn.execute(
            "INSERT INTO harnesses (name, path, registered_at) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET path = excluded.path",
            (name, path, ts),
        )
        self._conn.commit()

    def harnesses(self) -> list[dict[str, Any]]:
        """Registered installable harnesses, oldest first."""
        rows = self._conn.execute(
            "SELECT name, path, registered_at FROM harnesses ORDER BY registered_at"
        ).fetchall()
        return [dict(r) for r in rows]

    def remove_harness(self, name: str) -> bool:
        cur = self._conn.execute("DELETE FROM harnesses WHERE name = ?", (name,))
        self._conn.commit()
        return cur.rowcount > 0

    def delete_folder(self, name: str) -> None:
        """Remove a folder AND its subfolders (path-nested, `a/b`); all their
        sessions return to Ungrouped."""
        prefix = name + "/"
        self._conn.execute(
            "DELETE FROM folders WHERE name = ? OR substr(name, 1, ?) = ?",
            (name, len(prefix), prefix),
        )
        self._conn.execute(
            "UPDATE sessions SET grp = NULL WHERE grp = ? OR substr(grp, 1, ?) = ?",
            (name, len(prefix), prefix),
        )
        self.session_api.sync_memberships()
        self._conn.commit()

    def move_folder(self, old: str, new: str) -> bool:
        """Re-parent a folder: rename `old` (and every descendant, and every
        session grouped under them) to `new`. Folders nest by path (`a/b`), so
        a move is a prefix rename. Refuses a move into the folder's own
        subtree. Returns False when `old` doesn't exist."""
        if new == old or new.startswith(old + "/"):
            raise ValueError(f"can't move {old!r} inside itself")
        if new in self.folders():
            raise ValueError(f"a folder named {new!r} already exists")
        if old not in self.folders():
            return False
        cut = len(old) + 1  # substr() is 1-indexed: keep from the char AFTER old
        self._conn.execute(
            "UPDATE OR REPLACE folders SET name = ? || substr(name, ?) "
            "WHERE name = ? OR substr(name, 1, ?) = ?",
            (new, cut, old, len(old) + 1, old + "/"),
        )
        self._conn.execute(
            "UPDATE sessions SET grp = ? || substr(grp, ?) "
            "WHERE grp = ? OR substr(grp, 1, ?) = ?",
            (new, cut, old, len(old) + 1, old + "/"),
        )
        self._conn.execute(
            "UPDATE folder_tasks SET folder = ? || substr(folder, ?) "
            "WHERE folder = ? OR substr(folder, 1, ?) = ?",
            (new, cut, old, len(old) + 1, old + "/"),
        )
        self.session_api.sync_memberships(moved=(old, new))
        self._conn.commit()
        return True

    def mark_heartbeat(self, key: str) -> None:
        """Flag a session as heartbeat-tracked (Duckterm launched it in a tab
        that pings us). Only these are eligible for the killed-tab sweep."""
        self._conn.execute("UPDATE sessions SET heartbeat = 1 WHERE session_key = ?", (key,))
        self._conn.commit()

    def clear_heartbeat(self, key: str) -> None:
        """Unflag a heartbeat-tracked session — a resume moves it into a PTY
        Duckterm owns, and heartbeat=1 would read as 'runs in the user's own
        terminal' and hide the browser terminal for it."""
        self._conn.execute("UPDATE sessions SET heartbeat = 0 WHERE session_key = ?", (key,))
        self._conn.commit()

    def set_state(self, key: str, state: SessionState, *, now: int | None = None) -> bool:
        """Set a session's state directly — for an explicit user action (Stop sets
        'stopped', Resume sets 'busy', Archive sets 'archived'). Distinct from
        event-derived state. Returns whether the session exists.

        Stamps ended_at when a session ends; keeps the existing ended_at when
        archiving an already-ended session; clears it when reviving."""
        row = self.session(key)
        if row and row["state"] == "merged" and state != "merged":
            return False
        if state in AT_REST_STATES:
            self.session_api.revoke(key, cancel_pending=state not in ("stopped", "interrupted"))
        if state in ("stopped", "interrupted", "terminated"):
            cur = self._conn.execute(
                "UPDATE sessions SET state = ?, ended_at = ? WHERE session_key = ?",
                (state, now, key),
            )
        elif state not in AT_REST_STATES:
            cur = self._conn.execute(
                "UPDATE sessions SET state = ?, ended_at = NULL WHERE session_key = ?",
                (state, key),
            )
        else:  # archived (and any other) — keep ended_at as-is
            cur = self._conn.execute(
                "UPDATE sessions SET state = ? WHERE session_key = ?", (state, key)
            )
        if state not in AT_REST_STATES and cur.rowcount:
            self.session_api.ensure(key)
        self._conn.commit()
        return cur.rowcount > 0

    def recover_interrupted(self, key: str) -> bool:
        """Repair a stale interruption only after the caller verifies a live pane.

        Adoption is not a new run: preserve history, activity timestamps and
        intentional Stop/Archive states. Restore the latest agent-reported state
        and enrollment so normal events and session messaging work again.
        """
        session = self.session(key)
        if not session or not session.get("launched") or session["state"] != "interrupted":
            return False
        state: SessionState = "idle"
        rows = self._conn.execute(
            "SELECT payload_json FROM events WHERE session_key = ? "
            "AND event_type IN ('SessionStart', 'PreToolUse', 'PostToolUse', "
            "'UserPromptSubmit', 'PermissionRequest', 'Notification', 'Stop') "
            "ORDER BY ts DESC, rowid DESC",
            (key,),
        )
        for row in rows:
            event = json.loads(row["payload_json"])
            if event.get("lifecycle") or event.get("notification_type") == "auth_success":
                continue
            state = derive_state(event, None)
            break
        return self.set_state(key, state)

    def touch(self, key: str, ts: int, *, tty: str | None = None) -> bool:
        """Record a liveness ping (and the tab's tty, so delete can close it).
        Returns whether the session exists."""
        cur = self._conn.execute(
            "UPDATE sessions SET last_seen = ?, tty = COALESCE(?, tty) WHERE session_key = ?",
            (ts, tty, key),
        )
        self._conn.commit()
        return cur.rowcount > 0

    # States we never sweep — the session is already at rest or put away.
    _AT_REST = AT_REST_STATES

    def sweep_dead(self, now: int, *, stale_after_ms: int) -> list[str]:
        """Heartbeat-tracked (launched) sessions whose tab stopped pinging — the
        tab is gone but the user didn't delete it. Returns their keys (the caller
        publishes a lifecycle event to archive them; kept and resumable, not
        wiped). Never includes watched sessions (no heartbeat); those go through
        the PID sweep."""
        cutoff = now - stale_after_ms
        placeholders = ", ".join("?" for _ in self._AT_REST)
        rows = self._conn.execute(
            f"SELECT session_key FROM sessions WHERE heartbeat = 1 "
            f"AND state NOT IN ({placeholders}) "
            f"AND COALESCE(last_seen, started_at) < ?",
            (*self._AT_REST, cutoff),
        ).fetchall()
        return [r["session_key"] for r in rows]

    def live_watched(self) -> list[dict[str, Any]]:
        """Watched (non-launched) sessions that are still considered running, with
        their recorded agent pid — so the server can check whether the agent
        process is actually alive and archive it if its terminal is gone."""
        placeholders = ", ".join("?" for _ in self._AT_REST)
        rows = self._conn.execute(
            f"SELECT session_key, agent_pid FROM sessions WHERE launched = 0 "
            f"AND state NOT IN ({placeholders}) AND agent_pid IS NOT NULL",
            self._AT_REST,
        ).fetchall()
        return [{"session_key": r["session_key"], "agent_pid": r["agent_pid"]} for r in rows]

    def stale_launched(self, live_keys: set[str]) -> list[str]:
        """Launched sessions the DB still thinks are running but which have no
        live backing — the reboot-zombie set. On startup the orchestrator adopts
        every tmux session that survived (live_keys); any launched, non-at-rest
        row NOT in that set has a dead PTY/tmux pane (a reboot kills the tmux
        server) and would otherwise show 'busy'/'idle' forever, because state is
        only advanced by events and no event will ever arrive. Returns their keys
        so the caller can mark them stopped (resumable) — honest, not a lie."""
        placeholders = ", ".join("?" for _ in self._AT_REST)
        rows = self._conn.execute(
            f"SELECT session_key FROM sessions WHERE launched = 1 "
            f"AND state NOT IN ({placeholders})",
            self._AT_REST,
        ).fetchall()
        return [r["session_key"] for r in rows if r["session_key"] not in live_keys]

    def set_outcome(self, key: str, outcome: str) -> None:
        """Record a session's outcome summary (written when it ends)."""
        self._conn.execute(
            "UPDATE sessions SET outcome_summary = ? WHERE session_key = ?", (outcome, key)
        )
        self._conn.commit()

    def events_summary(self, key: str) -> str:
        """A one-line factual digest of a session's activity, for summaries."""
        row = self._conn.execute(
            "SELECT event_count FROM sessions WHERE session_key = ?", (key,)
        ).fetchone()
        if row is None:
            return "no activity recorded"
        tools = self._conn.execute(
            "SELECT json_extract(payload_json, '$.tool_name') AS tool "
            "FROM events WHERE session_key = ? AND tool IS NOT NULL",
            (key,),
        ).fetchall()
        tool_names = [t["tool"] for t in tools]
        m = self.metrics(key)
        parts = [f"{row['event_count']} events"]
        if tool_names:
            parts.append(f"tools used: {', '.join(sorted(set(tool_names)))}")
        if m:
            parts.append(", ".join(f"{v} {k}s" for k, v in m.items()))
        return "; ".join(parts) + "."

    def _upsert_session(self, key: str, event: Event) -> None:
        if event.get("event_type") == events.ATTENDED:
            # Only clears the raised hand; it isn't agent activity.
            self._conn.execute(
                "UPDATE sessions SET attention_since = NULL WHERE session_key = ?", (key,)
            )
            return
        row = self._conn.execute(
            "SELECT state, started_at FROM sessions WHERE session_key = ?", (key,)
        ).fetchone()
        prev_state: SessionState | None = row["state"] if row else None
        state = derive_state(event, prev_state)
        ts = int(event["_ts"])
        ended_at = ts if state == "terminated" else None

        if row is None:
            self._conn.execute(
                "INSERT INTO sessions "
                "(session_key, runtime, repo_path, worktree_path, branch, "
                " parent_session_key, compare_group, state, source_app, cwd, "
                " last_event_type, last_tool, event_count, started_at, updated_at, ended_at, "
                " last_seen, launched, test, agent_pid, command, name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    event.get("runtime"),
                    event.get("repo_path"),
                    event.get("worktree_path"),
                    event.get("branch"),
                    event.get("parent_session_key"),
                    event.get("compare_group"),
                    state,
                    event.get("source_app"),
                    event.get("cwd"),
                    event.get("event_type"),
                    event.get("tool_name"),
                    ts,
                    ts,
                    ended_at,
                    ts,
                    1 if event.get("launched") else 0,
                    1 if event.get("test") else 0,
                    event.get("agent_pid"),
                    event.get("command"),
                    event.get("name"),
                ),
            )
        else:
            self._conn.execute(
                "UPDATE sessions SET "
                "name = COALESCE(name, ?), "
                "runtime = COALESCE(?, runtime), "
                "repo_path = COALESCE(?, repo_path), "
                "worktree_path = COALESCE(?, worktree_path), "
                "branch = COALESCE(?, branch), "
                "parent_session_key = COALESCE(?, parent_session_key), "
                "compare_group = COALESCE(?, compare_group), "
                "state = ?, "
                # source_app is identity: set once on the first event, never
                # overwritten — later events (hooks) only carry a cwd-basename guess.
                "cwd = COALESCE(?, cwd), "
                "last_event_type = ?, "
                "last_tool = COALESCE(?, last_tool), "
                "event_count = event_count + 1, "
                "updated_at = ?, "
                "ended_at = ?, "
                "last_seen = ?, "
                # Sticky: only ever flips 0 -> 1, so a later hook event can't
                # downgrade a launched session to watched.
                "launched = MAX(launched, ?), "
                "test = MAX(test, ?), "
                "agent_pid = COALESCE(?, agent_pid), "
                "command = COALESCE(?, command) "
                "WHERE session_key = ?",
                (
                    event.get("name"),
                    event.get("runtime"),
                    event.get("repo_path"),
                    event.get("worktree_path"),
                    event.get("branch"),
                    event.get("parent_session_key"),
                    event.get("compare_group"),
                    state,
                    event.get("cwd"),
                    event.get("event_type"),
                    event.get("tool_name"),
                    ts,
                    ended_at,
                    ts,
                    1 if event.get("launched") else 0,
                    1 if event.get("test") else 0,
                    event.get("agent_pid"),
                    event.get("command"),
                    key,
                ),
            )
        if state == "waiting" and prev_state != "waiting":
            self._conn.execute(
                "UPDATE sessions SET attention_since = COALESCE(attention_since, ?) "
                "WHERE session_key = ?",
                (ts, key),
            )

    def grouped_sessions(self) -> list[dict[str, Any]]:
        """Every non-test session in some workspace, any state, with its
        workspace and only the fields that say where it ran."""
        rows = self._conn.execute(
            "SELECT session_key, name, grp, repo_path, worktree_path, cwd FROM sessions "
            "WHERE test = 0 AND grp IS NOT NULL AND grp != '' ORDER BY session_key"
        ).fetchall()
        return [dict(row) for row in rows]

    def workspace_sessions(self, folder: str) -> list[dict[str, Any]]:
        """Every non-test session of a workspace and its subfolders, any
        state, with only the fields that say where it ran."""
        rows = self._conn.execute(
            "SELECT session_key, name, repo_path, worktree_path, cwd FROM sessions "
            "WHERE test = 0 AND (grp = ? OR substr(grp, 1, ?) = ?) ORDER BY session_key",
            (folder, len(folder) + 1, folder + "/"),
        ).fetchall()
        return [dict(row) for row in rows]

    def analysis_sessions(
        self,
        folder: str | None = None,
        *,
        ungrouped: bool = False,
        binding_only: bool = False,
        include_test: bool = False,
    ) -> list[dict[str, Any]]:
        """Scoped analysis rows, with no metrics or unrelated session enrichment."""
        fields = (
            "session_key, grp, runtime, cwd, started_at, state, restart_json, test"
            if binding_only
            else "*"
        )
        where = "state NOT IN ('archived', 'merged')"
        parameters: tuple[object, ...] = ()
        if not include_test:
            where += " AND test = 0"
        if folder is not None:
            # Literal, case-sensitive subtree boundary; % and _ are folder text.
            where += " AND (grp = ? OR substr(grp, 1, ?) = ?)"
            parameters = (folder, len(folder) + 1, folder + "/")
        elif ungrouped:
            where += " AND (grp IS NULL OR grp = '')"
        rows = self._conn.execute(
            f"SELECT {fields} FROM sessions WHERE {where} ORDER BY session_key", parameters
        ).fetchall()
        return [dict(row) for row in rows]

    def sessions(self) -> list[dict[str, Any]]:
        """All session rows, newest-updated first, each with its metrics."""
        # Restart metadata can contain megabytes of saved context. Sorting full
        # rows in SQLite copies those blobs into a temporary B-tree (and can
        # spill it to disk). Sort references after the one required row read.
        rows = self._conn.execute("SELECT * FROM sessions").fetchall()
        rows.sort(key=lambda row: row["updated_at"], reverse=True)
        out = []
        for r in rows:
            row = dict(r)
            row["metrics"] = self.metrics(row["session_key"])
            out.append(row)
        return out

    def session(self, key: str) -> dict[str, Any] | None:
        """One session row by key, or None if there's no such session."""
        row = self._conn.execute("SELECT * FROM sessions WHERE session_key = ?", (key,)).fetchone()
        return dict(row) if row else None

    def fork_tree(self) -> list[dict[str, Any]]:
        """All sessions with their parent_session_key, for the dashboard to
        assemble into a tree. (Lineage is written starting in Act 5.)"""
        rows = self._conn.execute(
            "SELECT session_key, parent_session_key, state, started_at "
            "FROM sessions ORDER BY started_at"
        ).fetchall()
        return [dict(r) for r in rows]

    def _delete_digest_rows(self, key: str) -> None:
        if self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='digest_items'"
        ).fetchone():
            self._conn.execute("DELETE FROM digest_items WHERE session_key=?", (key,))

    def delete_session(self, key: str, *, now: int = 0) -> bool:
        """Remove a session and everything attached to it (events, metrics,
        checkpoints). Tombstones the key so a still-running terminal's events
        can't resurrect the row. Returns whether a row was removed."""
        self.session_api.revoke(key)
        self._conn.execute("DELETE FROM session_api_members WHERE session_key = ?", (key,))
        mail_analytics.retire_mail(self._conn, "sender = ? OR recipient = ?", (key, key))
        mail_analytics.retire_events(self._conn, "session_key = ?", (key,))
        # Children remain independent live sessions. Remove only their active
        # tree edge; their own events retain the original fork provenance.
        self._conn.execute(
            "UPDATE sessions SET parent_session_key = NULL WHERE parent_session_key = ?", (key,)
        )
        cur = self._conn.execute("DELETE FROM sessions WHERE session_key = ?", (key,))
        self._conn.execute("DELETE FROM metrics WHERE session_key = ?", (key,))
        self._conn.execute("DELETE FROM checkpoints WHERE session_key = ?", (key,))
        self._delete_digest_rows(key)
        self._conn.execute("DELETE FROM message_pins WHERE session_key = ?", (key,))
        self._conn.execute("DELETE FROM artifacts WHERE session_key = ?", (key,))
        self._conn.execute(
            "INSERT OR REPLACE INTO tombstones (session_key, deleted_at) VALUES (?, ?)",
            (key, now),
        )
        self._conn.commit()
        _remove_checkpoint_dir(key)  # the markdown log lives on disk, not in the DB
        return cur.rowcount > 0

    def purge_test_sessions(self) -> list[str]:
        """Hard-delete every session flagged test=1 and ALL its data (events,
        metrics, checkpoints, and its tombstone) so a test run leaves zero trace.
        Returns the keys purged."""
        keys = [
            r["session_key"]
            for r in self._conn.execute("SELECT session_key FROM sessions WHERE test = 1")
        ]
        for key in keys:
            self.session_api.revoke(key)
            self._conn.execute("DELETE FROM session_api_members WHERE session_key = ?", (key,))
            self._conn.execute(
                "DELETE FROM session_questions WHERE sender = ? OR recipient = ?", (key, key)
            )
            self._conn.execute("DELETE FROM sessions WHERE session_key = ?", (key,))
            self._conn.execute("DELETE FROM events WHERE session_key = ?", (key,))
            self._conn.execute("DELETE FROM metrics WHERE session_key = ?", (key,))
            self._conn.execute("DELETE FROM checkpoints WHERE session_key = ?", (key,))
            self._delete_digest_rows(key)
            self._conn.execute("DELETE FROM message_pins WHERE session_key = ?", (key,))
            self._conn.execute("DELETE FROM artifacts WHERE session_key = ?", (key,))
            self._conn.execute("DELETE FROM tombstones WHERE session_key = ?", (key,))
            _remove_checkpoint_dir(key)  # leave zero trace, including on disk
        self._conn.commit()
        return keys

    def set_progress(self, key: str, digest_json: str, now: int) -> bool:
        """Store the running progress digest (JSON text) on the session row."""
        cur = self._conn.execute(
            "UPDATE sessions SET progress = ?, progress_at = ? WHERE session_key = ?",
            (digest_json, now, key),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def terminated_keys(self) -> list[str]:
        """Keys of all terminated sessions. The server deletes them one by one
        (each needs supervisor/tmux/worktree teardown, not just a row drop)."""
        rows = self._conn.execute(
            "SELECT session_key FROM sessions WHERE state = 'terminated'"
        ).fetchall()
        return [r["session_key"] for r in rows]

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()


def _remove_checkpoint_dir(session_key: str) -> None:
    """Delete a session's checkpoint markdown directory under DUCKTERM_HOME so a
    deleted session leaves no orphaned .md files on disk. Best-effort; the DB
    rows are already gone by the time this runs."""
    d = paths.home() / "checkpoints" / session_key
    with contextlib.suppress(OSError):
        shutil.rmtree(d, ignore_errors=True)
