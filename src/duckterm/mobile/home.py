"""Ducky's Home: what needs the owner and which pull requests merged lately.

Read-only. Unlike the dashboard's /relay poll, nothing here syncs or answers
notes, so a phone opening Home can never trigger an approval rule.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from duckterm.runtimes.base import AT_REST_STATES

if TYPE_CHECKING:
    from duckterm.server import Server

# The desktop Home lists merges for a day; the phone narrows that to its own "today".
MERGED_MS = 24 * 3_600_000
TEXT_LIMIT = 400
NEEDS_LIMIT = 50
_NUMBERED = re.compile(r"#(\d+) (.*)", re.S)


def needs(server: Server, *, readable: bool) -> list[dict[str, Any]]:
    """Open notes waiting on the owner, newest first. Without conversation:read the
    phone learns who is waiting and why in kind only, never the question or command."""
    pending = {a.id for a in server.approvals.pending()}
    result = []
    for note in server.relay.needs_you():
        row = server.history.session(note["session_key"])
        if row is None or row.get("test") or row["state"] in AT_REST_STATES:
            continue
        if note["kind"] == "approval" and note.get("approval_id") not in pending:
            continue
        if note["kind"] == "approval":
            # The command itself; the tool name only when there is no detail to show.
            text = str(note.get("detail") or note.get("tool") or "")
        else:
            text = str(note.get("question") or "")
        result.append(
            {
                "id": note["id"],
                "session_id": note["session_key"],
                "name": row.get("name") or note.get("name") or note["session_key"],
                "folder": row.get("grp") or "",
                "kind": note["kind"],
                "text": text[:TEXT_LIMIT] if readable else None,
                "created_at": int(note.get("created_at") or 0),
            }
        )
    result.sort(key=lambda item: item["created_at"], reverse=True)
    return result[:NEEDS_LIMIT]


def merged(server: Server, pulse: list[dict[str, Any]], now: int) -> list[dict[str, Any]]:
    hidden = {row["session_key"] for row in server.history.sessions() if row.get("test")}
    result = []
    for event in pulse:
        if (
            event["kind"] != "pr"
            or now - event["at"] >= MERGED_MS
            or event.get("session_key") in hidden
        ):
            continue
        match = _NUMBERED.fullmatch(event["title"])
        result.append(
            {
                "number": int(match[1]) if match else None,
                "title": match[2] if match else event["title"],
                "repo": event.get("repo") or "",
                "at": event["at"],
            }
        )
    return result
