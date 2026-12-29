"""Versioned references over existing history. No second history or memory store.

SQLite work runs on the HistoryStore owner thread. Callers acquire a write
transaction before validating sources and inserting a marker. Rendering is read-only.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar, cast

SCHEMA_VERSION = 12
REVISION_BUCKET = "summary_revision_v1"
MARKER_FORMAT = "checkpoint_marker_v2"
WORK_EVENTS_FILTER = "work-v1"

T = TypeVar("T")

_remembered: ContextVar[dict[tuple[str, ...], Any] | None] = ContextVar("remembered", default=None)


def is_status_observation(event_type: str, payload_json: str) -> bool:
    """Only known, content-free attendance/idle observations are not new work.

    Keep unknown fields and notification types material: an approval, message,
    tool result or future event payload must still invalidate prepared context.
    The original events remain in the audit history.
    """
    if event_type not in ("Attended", "Notification"):
        return False
    try:
        payload = json.loads(payload_json)
    except (ValueError, TypeError):
        return False
    return (
        isinstance(payload, dict)
        and payload.get("event_type") == event_type
        and payload.get("notification_type") in (None, "idle_prompt")
        and not payload.keys()
        - {
            "event_type",
            "session_key",
            "source_app",
            "cwd",
            "runtime",
            "launched",
            "test",
            "name",
            "_id",
            "_ts",
            "reconciled",
            "notification_type",
            "branch",
            "repo_path",
        }
    )


def checkpoint_marker(
    captured: dict[str, Any], summary_ref: str | None, git: dict[str, Any], created_at: int
) -> dict[str, Any]:
    source = captured["source"]
    mail = captured["facts"]["required"]["mail"]
    return {
        "format": MARKER_FORMAT,
        "trigger": dict(captured.get("trigger", {"kind": "internal_checkpoint"})),
        "policy": captured["policy"],
        "conversation": captured["conversation"],
        "events": source["events"],
        "summary_ref": summary_ref,
        "required_hash": source["required_hash"],
        "mail_ids": captured["facts"].get("mail_boundary", {}).get("ids", [r["id"] for r in mail]),
        "mail_hash": captured["facts"].get("mail_boundary", {}).get("hash", fingerprint(mail)),
        "transcript": {k: v for k, v in source.items() if k.startswith("transcript_")},
        "git": git,
        "created_at": created_at,
    }


def fingerprint(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@contextmanager
def derived_once() -> Iterator[None]:
    """One checkpoint re-derives every record in each stage (catalog, handoff rows,
    span boundaries, summary input): about 15 hashes and 6 JSON parses per event,
    seconds on the loop at 16k events. Inside this scope each is computed once;
    the formulas, and so every saved hash, stay the same."""
    token = _remembered.set({})
    try:
        yield
    finally:
        _remembered.reset(token)


def remembered(key: tuple[str, ...], compute: Callable[..., T], *args: Any) -> T:
    """compute(*args), once per derived_once() scope. key must determine the
    result: it holds the input strings themselves, so a hit is never stale."""
    memo = _remembered.get()
    if memo is None:
        return compute(*args)
    if key not in memo:
        memo[key] = compute(*args)
    return cast(T, memo[key])


def remembered_fingerprint(value: Any, *key: str) -> str:
    return remembered(key, fingerprint, value)


def memory_scope(key: str) -> str:
    """The partition every summary, fold and memory item is saved under: the agent.

    Owner, 2026-11-11: memory belongs to the agent and moves with it. The card's
    purpose (which the agent rewrites itself) and folder are not part of it;
    sharing is checked when memory is read. Before, an agent's own purpose edit
    started its memory over.

    v2 (owner, 2026-11-16): memory saved under v1 was folded and ordered by the
    broken span_position, so every agent re-summarizes once in conversation
    order. v1 rows stay in the database.
    """
    return fingerprint(["agent-memory-v2", key])


def readable_scopes(key: str) -> tuple[str, str]:
    """Keys whose revisions stay readable as history: current (v2) first, then v1.

    Only memory_scope is written, folded or handed off; v1 summaries remain
    exact historical reads after the rebuild (main-qa, #407).
    """
    return memory_scope(key), fingerprint(["agent-memory", key])


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Own the write lock before reading boundaries; never commit a caller's work."""
    if conn.in_transaction:
        raise RuntimeError("saved-state transaction requires an idle connection")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def event_source(
    conn: sqlite3.Connection, key: str, end: int | None = None, *, work_only: bool = False
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT rowid, id, payload_json, event_type FROM events "
        "WHERE session_key=? AND rowid<=? ORDER BY rowid",
        (key, end if end is not None else 9223372036854775807),
    )
    digest = hashlib.sha256(b"[")
    first = last = count = 0
    first_id = last_id = None
    for row in rows:
        if work_only and is_status_observation(row[3], row[2]):
            continue
        if count:
            digest.update(b",")
        else:
            first, first_id = row[0], row[1]
        # Match fingerprint([list(r[:3]) for r in rows]) byte for byte without
        # retaining the full history or its serialized copy in Python memory.
        digest.update(json.dumps(list(row[:3]), sort_keys=True, separators=(",", ":")).encode())
        last, last_id = row[0], row[1]
        count += 1
    digest.update(b"]")
    return {
        "first": first,
        "last": last,
        "first_id": first_id,
        "last_id": last_id,
        "count": count,
        "fingerprint": digest.hexdigest(),
        # Older markers retain the original all-events interpretation.
        **({"filter": WORK_EVENTS_FILTER} if work_only else {}),
    }


def conversation(history: Any, key: str, row: dict[str, Any]) -> dict[str, Any]:
    binding = history.restart_control(key).get("native_binding") or {}
    return {
        "runtime": row.get("runtime"),
        "native_id": history.session_id_for(key),
        "generation": binding.get("generation"),
        "started_at": row.get("started_at"),
    }


def revision(conn: sqlite3.Connection, key: str, identity: str | None) -> dict[str, Any] | None:
    if not isinstance(identity, str) or not identity:
        return None
    row = conn.execute(
        "SELECT text, created_at FROM digest_items WHERE id=? AND session_key=? AND bucket=?",
        (identity, key, REVISION_BUCKET),
    ).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row[0])
        if (
            not isinstance(value, dict)
            or value.get("format") != REVISION_BUCKET
            or not isinstance(value.get("summary"), str)
            or not isinstance(value.get("source"), dict)
            or not isinstance(value.get("conversation"), dict)
            or not isinstance(value.get("summary_validation"), dict)
        ):
            return None
        return {**value, "id": identity, "created_at": row[1]}
    except (ValueError, TypeError, KeyError):
        return None


def current_revision(row: dict[str, Any]) -> str | None:
    try:
        value = json.loads(row.get("progress") or "{}")
        ref = value.get("revision_id")
        return ref if isinstance(ref, str) else None
    except (ValueError, TypeError, AttributeError):
        return None


def retention_predicate(kind: str) -> str:
    """Internal SQL, used for BOTH analytics aggregation and normal expiry.

    Unknown/malformed markers suspend expiry for that session, conservatively.
    Explicit owner deletion never uses this predicate.
    """
    if kind == "events":
        # Checkpoint evidence can be megabytes. Materialize only its retention
        # metadata once per statement, not once for each candidate event. Keep
        # this inside the predicate so analytics and DELETE use identical rules.
        rule = _retention_rule("NULL")
        return f"""NOT EXISTS (
          WITH pins AS MATERIALIZED (
            SELECT c.session_key, {rule} AS rule,
              CASE WHEN json_valid(c.record_json)
                THEN json_extract(c.record_json,'$.events.first') END AS first_id,
              CASE WHEN json_valid(c.record_json)
                THEN json_extract(c.record_json,'$.events.last') END AS last_id
            FROM checkpoints c)
          SELECT 1 FROM pins c WHERE c.session_key=e.session_key AND
            CASE WHEN c.rule IS NULL THEN e.rowid BETWEEN c.first_id AND c.last_id
              ELSE c.rule END)"""
    # Protected old mail survives every sweep. Parse checkpoint metadata once
    # per statement instead of parsing its evidence again for each old message.
    rule = _retention_rule("NULL")
    return f"""NOT EXISTS (
      WITH pins AS MATERIALIZED (
        SELECT c.session_key, {rule} AS rule,
          CASE WHEN json_valid(c.record_json)
            THEN json_extract(c.record_json,'$.mail_ids') END AS mail_ids
        FROM checkpoints c)
      SELECT 1 FROM pins c WHERE (c.session_key=q.recipient OR c.session_key=q.sender) AND
        CASE WHEN c.rule IS NULL THEN
          EXISTS (SELECT 1 FROM json_each(c.mail_ids) m WHERE m.value=q.id)
          ELSE c.rule END)"""


def _retention_rule(pin: str) -> str:
    """Internal SQL: 1 pins the session, 0 ignores the marker, else evaluate pin."""
    return f"""CASE WHEN NOT json_valid(c.record_json) THEN 1
      WHEN json_type(c.record_json) IS NOT 'object' THEN 1
      WHEN json_type(c.record_json,'$.format') IS NULL THEN 0
      WHEN json_extract(c.record_json,'$.format') = 'checkpoint_fork_merge_v1' THEN 0
      WHEN json_extract(c.record_json,'$.format') != '{MARKER_FORMAT}' THEN 1
      WHEN json_type(c.record_json,'$.events.first') IS NOT 'integer'
        OR json_type(c.record_json,'$.events.last') IS NOT 'integer'
        OR json_type(c.record_json,'$.mail_ids') IS NOT 'array' THEN 1
      ELSE ({pin}) END"""


def resolve_checkpoint(
    conn: sqlite3.Connection, key: str, checkpoint: dict[str, Any]
) -> dict[str, Any]:
    """Owner-facing projection; peer APIs must separately enforce source scope."""
    from duckterm.persistence.checkpoints import _extract

    record = checkpoint["record"]
    if not isinstance(record, dict):
        record = {"format": "unsupported"}
    result = dict(checkpoint)
    result.update(saved=True, summary_source_at=None, handoff_eligible=False, reason_codes=[])
    if record.get("format") == "checkpoint_fork_merge_v1":
        note = conn.execute(
            "SELECT summary FROM fork_merges WHERE id=? AND parent=? AND child=?",
            (record.get("request_key"), key, record.get("from_session")),
        ).fetchone()
        result["summary"] = note[0] if note else ""
    if record.get("format") != MARKER_FORMAT:
        result.update(
            format="fork_merge" if record.get("kind") == "merge" else "legacy",
            summary_state="legacy-unverified",
            coverage={"state": "legacy", "events": record.get("event_count")},
            reason_codes=["legacy_baseline_unreviewed"],
        )
        if record.get("format") not in (None, "checkpoint_fork_merge_v1"):
            result.update(
                format="unsupported", summary_state="unavailable", reason_codes=["source_missing"]
            )
        result["record"] = {
            "prompts": [],
            "commands": [],
            "files": [],
            "tools": [],
            "event_count": 0,
            **record,
        }
        return result
    result["format"] = MARKER_FORMAT
    update = record.get("summary_update")
    if (
        isinstance(update, dict)
        and isinstance(update.get("state"), str)
        and update["state"] in {"updated", "reused", "partial", "failed"}
    ):
        result["summary_update"] = update
    captured = record.get("events")
    if (
        not isinstance(captured, dict)
        or any(type(captured.get(k)) is not int for k in ("first", "last", "count"))
        or not 0 <= captured["first"] <= captured["last"]
        or not isinstance(record.get("mail_ids"), list)
        or not isinstance(record.get("transcript", {}), dict)
        or not isinstance(record.get("git", {}), dict)
    ):
        result.update(
            summary_state="unavailable",
            coverage={"state": "missing"},
            reason_codes=["source_missing"],
            record={"prompts": [], "commands": [], "files": [], "tools": [], "event_count": 0},
        )
        return result
    work_only = captured.get("filter") == WORK_EVENTS_FILTER
    actual = event_source(conn, key, int(captured.get("last") or 0), work_only=work_only)
    complete = actual == captured
    summary = revision(conn, key, record.get("summary_ref"))
    state = "unavailable"
    reasons = []
    if summary:
        result["summary"] = summary.get("summary", "")
        result["summary_origin"] = (
            "owner-reviewed" if summary.get("review", {}).get("kind") == "owner" else "generated"
        )
        if result["summary_origin"] == "owner-reviewed":
            result["summary_review"] = summary["review"]
        result["summary_source_at"] = summary.get("source_at", summary["created_at"])
        state = (
            "ready" if summary.get("summary_validation", {}).get("ready") is True else "unverified"
        )
        summary_source = summary.get("source", {})
        span_verified = (
            record.get("summary_span_verified") is True
            and summary.get("span") == "incremental"
            and isinstance(update, dict)
            and update.get("state") in {"updated", "reused"}
            and update.get("revision_id") == record.get("summary_ref")
        )
        if (
            summary.get("policy") != record.get("policy")
            or summary.get("conversation") != record.get("conversation")
            or (
                not span_verified
                and (
                    summary_source.get("events") != captured
                    or summary_source.get("required_hash") != record.get("required_hash")
                    or any(
                        summary_source.get(k) != v
                        for k, v in (record.get("transcript") or {}).items()
                    )
                )
            )
        ):
            state = "stale"
            if result["summary_origin"] == "owner-reviewed":
                # Keeping the prior brief on a failed update must not imply
                # that its exact-boundary review covers this new checkpoint.
                reasons.append("legacy_baseline_unreviewed")
        reasons.extend(summary.get("summary_validation", {}).get("reason_codes", []))
    if state != "ready":
        reasons.append("summary_" + state)
    if not complete:
        reasons.append("source_missing")
    mail = []
    for mail_id in record.get("mail_ids", []):
        item = conn.execute(
            "SELECT id,sender,question,answer,status FROM session_questions "
            "WHERE id=? AND recipient=?",
            (mail_id, key),
        ).fetchone()
        if item is None:
            reasons.append("source_missing")
        else:
            mail.append(dict(item))
    if record.get("mail_hash") != fingerprint(mail):
        reasons.append("source_changed")
    rows = conn.execute(
        "SELECT payload_json, event_type FROM events "
        "WHERE session_key=? AND rowid BETWEEN ? AND ? ORDER BY rowid",
        (key, captured.get("first", 0), captured.get("last", 0)),
    ).fetchall()
    activity = _extract(
        [json.loads(r[0]) for r in rows if not (work_only and is_status_observation(r[1], r[0]))]
    )
    result["record"] = {**record, **activity, **record.get("git", {})}
    result.update(
        summary_state=state,
        coverage={
            "state": "retained" if complete else "missing",
            "events": actual["count"],
            "expected_events": captured.get("count", 0),
            "transcript": record.get("transcript"),
        },
        reason_codes=list(dict.fromkeys(reasons)),
        # This certifies the captured boundary only. Transitions recheck current sources.
        handoff_eligible=state == "ready" and not reasons,
    )
    return result
