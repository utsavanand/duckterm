"""Tell this Mac's account phones when an agent needs the owner.

Only the kind of moment leaves the Mac ("attention" or "finished"); the push
says so in fixed words, and Ducky reads the rest over its own connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.core import events
from duckterm.mobile import account
from duckterm.mobile.grants import Grants

if TYPE_CHECKING:
    from duckterm.server import Server

KINDS = {
    events.PERMISSION_REQUEST: "attention",
    events.NOTIFICATION: "attention",
    events.STOP: "finished",
}
# Several agents finishing together make one push, not a buzzing phone. A
# request for the owner still gets through after a "finished" one.
QUIET_SECONDS = 30


class Notifier:
    def __init__(
        self,
        server: Server,
        directory: Path,
        *,
        send: Callable[[Path, list[str], str], None] = account.notify,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.server = server
        self.directory = directory
        self.send = send
        self.clock = clock
        self.last: tuple[float, str] | None = None

    def kind(self, event: dict[str, Any]) -> str | None:
        kind = KINDS.get(event.get("event_type", ""))
        if kind is None or event.get("test"):
            return None
        row = self.server.history.session(str(event.get("session_key", "")))
        if row is None or row.get("test"):
            return None
        return kind

    def phones(self) -> list[str]:
        """Account phones the owner allowed here; a pending or QR-paired phone gets nothing."""
        return [
            device["account"]["phone_id"]
            for device in Grants(self.directory).devices()
            if device["status"] == "active" and device.get("account")
        ]

    async def push(self, kind: str) -> None:
        now = self.clock()
        if (
            self.last is not None
            and now - self.last[0] < QUIET_SECONDS
            and not (kind == "attention" and self.last[1] == "finished")
        ):
            return
        phones = await asyncio.to_thread(self.phones)
        if not phones:
            return
        self.last = (now, kind)
        # An unreachable service or a signed-out Mac just means no push this time.
        with contextlib.suppress(account.AccountError):
            await asyncio.to_thread(self.send, self.directory, phones, kind)

    async def run(self) -> None:
        with self.server.bus.subscribe() as feed:
            while True:
                event = await feed.next()
                if kind := self.kind(event):
                    await self.push(kind)
