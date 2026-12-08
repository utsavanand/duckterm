"""Tell this Mac's account phones when an agent needs the owner.

The relay sees only the kind of moment ("attention" or "finished"), which picks
its fixed fallback words. Which agent and why travel sealed under each phone's
own push key (sealed.py), so only that phone can read them; a phone that
hasn't sent a key yet gets the fixed words.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.core import events
from duckterm.core.approvals import request_detail
from duckterm.mobile import account, sealed
from duckterm.mobile.grants import Grants

if TYPE_CHECKING:
    from duckterm.server import Server

KINDS = {
    events.PERMISSION_REQUEST: "attention",
    events.NOTIFICATION: "attention",
    events.STOP: "finished",
}
# Claude's idle notice comes a minute after Stop already pushed "finished".
SILENT_NOTICES = {"idle_prompt"}
# Several agents finishing together make one push, not a buzzing phone. Each
# agent that needs the owner still gets its own, once per window.
QUIET_SECONDS = 30
REASON_CHARS = 180
# The sealed plaintext in UTF-8 bytes, name included: inside the relay's 2048-character
# sealed limit and well inside APNs' 4 KB payload whatever the script.
PLAINTEXT_BYTES = 1400
NAME_CHARS = 80

Send = Callable[[Path, list[str], str, dict[str, dict[str, str]]], None]


def _short(text: str, limit: int = REASON_CHARS) -> str:
    # Agent text can hold lone surrogates (a JSON "\ud800" in a tool input), which UTF-8
    # can't encode; they become "?" here, before anything is sealed.
    text = " ".join(text.encode("utf-8", "replace").decode().split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plaintext(content: dict[str, Any]) -> bytes:
    """The content as UTF-8 JSON of at most PLAINTEXT_BYTES, shortening the reason first."""
    content = {**content, "name": _short(content["name"], NAME_CHARS)}
    while True:
        data = json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode()
        reason = content["reason"].encode()
        if len(data) <= PLAINTEXT_BYTES or len(reason) <= 4:
            return data
        # Cut the reason's bytes (an ellipsis is 3), on a character boundary.
        keep = max(1, len(reason) - (len(data) - PLAINTEXT_BYTES) - 3)
        content["reason"] = reason[:keep].decode(errors="ignore").rstrip() + "…"


class Notifier:
    def __init__(
        self,
        server: Server,
        directory: Path,
        *,
        send: Send = account.notify,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.server = server
        self.directory = directory
        self.send = send
        self.clock = clock
        # Sealed into each push so the phone can refuse a replayed old one.
        self.wall = wall
        self.last_push: float | None = None
        self.last_attention: dict[str, float] = {}

    def kind(self, event: dict[str, Any]) -> str | None:
        kind = KINDS.get(event.get("event_type", ""))
        if kind is None or event.get("test") or event.get("notification_type") in SILENT_NOTICES:
            return None
        row = self.server.history.session(str(event.get("session_key", "")))
        if row is None or row.get("test"):
            return None
        return kind

    def describe(self, event: dict[str, Any]) -> dict[str, Any]:
        """The agent's name, why it needs the owner, and whether a typed reply can answer."""
        key = str(event["session_key"])
        row = self.server.history.session(key) or {}
        about: dict[str, Any] = {
            "kind": KINDS[event["event_type"]],
            "session": key,
            "name": str(row.get("name") or key[:8]),
        }
        if event["event_type"] == events.STOP:
            return {**about, "reason": "Finished its turn", "reply": True}
        if event["event_type"] == events.PERMISSION_REQUEST:
            detail = request_detail(event.get("tool_input") or {}, event.get("tool_name") or "")
            wants = f"Wants to run: {_short(detail or str(event.get('tool_name') or 'a tool'))}"
            return {**about, "reason": wants + "\nApprove on your Mac", "reply": False}
        if event.get("notification_type") == "permission_prompt":
            asked = _short(str(event.get("message") or "Needs your approval"))
            return {**about, "reason": asked + "\nApprove on your Mac", "reply": False}
        question = next(
            (
                n.get("question")
                for n in reversed(self.server.relay.open_notes())
                if n["session_key"] == key and n["kind"] == "question" and n.get("question")
            ),
            None,
        )
        if question:
            return {**about, "reason": f"Asked: {_short(str(question))}", "reply": True}
        return {**about, "reason": _short(str(event.get("message") or "Needs you")), "reply": True}

    def sealed(
        self, targets: list[dict[str, Any]], about: dict[str, Any]
    ) -> dict[str, dict[str, str]]:
        """One sealed message per phone with a key, saying only what its grant may read."""
        now = self.wall()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        messages = {}
        for target in targets:
            if not target["push_key"]:
                continue
            key = sealed.decode_key(target["push_key"])
            content = {**about, "at": int(now)}
            if "conversation:read" not in target["capabilities"]:
                content["reason"] = (
                    "Finished its turn" if about["kind"] == "finished" else "Needs you"
                )
            if "session:send" not in target["capabilities"]:
                content["reply"] = False
            messages[target["phone_id"]] = {
                "sealed": sealed.seal(key, _plaintext(content)),
                "thread": sealed.thread(key, about["session"], day),
            }
        return messages

    def quiet(self, kind: str, key: str, now: float) -> bool:
        if kind == "finished":
            return self.last_push is not None and now - self.last_push < QUIET_SECONDS
        last = self.last_attention.get(key)
        return last is not None and now - last < QUIET_SECONDS

    async def push(self, kind: str, event: dict[str, Any]) -> None:
        now = self.clock()
        key = str(event["session_key"])
        if self.quiet(kind, key, now):
            return
        targets = await asyncio.to_thread(Grants(self.directory).push_targets)
        if not targets:
            return
        self.last_push = now
        if kind == "attention":
            self.last_attention[key] = now
        messages = self.sealed(targets, self.describe(event))
        phones = [target["phone_id"] for target in targets]
        # An unreachable service or a signed-out Mac just means no push this time.
        with contextlib.suppress(account.AccountError):
            await asyncio.to_thread(self.send, self.directory, phones, kind, messages)

    async def run(self) -> None:
        with self.server.bus.subscribe() as feed:
            while True:
                event = await feed.next()
                try:
                    if kind := self.kind(event):
                        await self.push(kind, event)
                except Exception as exc:
                    # One bad event must not end every later push.
                    print(f"[duckterm] Ducky push failed: {exc!r}", file=sys.stderr)
