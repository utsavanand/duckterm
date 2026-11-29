"""Join a phone's connection to its Mac and copy bytes it cannot read.

The Mac keeps one control connection open (GET /v1/relay/mac). A phone sends
an HTTP CONNECT for <host_id>.ducky.invalid; the relay tells the Mac over the
control connection, the Mac opens a fresh connection for it
(POST /v1/relay/accept/<nonce>), and the two are spliced. The phone then runs
its usual TLS session, pinned to the Mac's certificate, inside the splice.

The relay only checks that the phone and the Mac share an account. Whether the
phone may use the Mac's agents is still the Mac's own decision.

Relayed connections live long, so they don't count against the API's
connection caps (which guard sign-in): once a request is known to be relayed it
moves to the relay's own budget, capped in total and per account. A splice
with no bytes either way for SPLICE_IDLE_SECONDS is closed.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
import secrets
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from duckterm.cloud.store import Store

PHONE_TARGET = re.compile(r"([0-9a-f]{32})\.ducky\.invalid:(\d{1,5})")
ACCEPT_PATH = re.compile(r"/v1/relay/accept/([0-9a-f]{32})")
# The Mac pings every 25 s; two missed pings drop the link.
CONTROL_IDLE_SECONDS = 60
ACCEPT_SECONDS = 10
# Each phone keeps a read connection, a long poll and the odd send open.
SPLICES_PER_MAC = 12
# Relayed sockets: a control link is one, a splice two (phone and Mac). The total
# leaves the unit's 4096 descriptors room for the API's 512 and the database.
RELAY_CONNECTIONS = 1536
# Room for a few busy Macs on one account; one account can't hold the relay.
RELAY_PER_ACCOUNT = 64
# The longest silent stretch a healthy splice has is a /v2/events long poll
# (25 s) or an idle kept-alive connection the phone will reuse; two minutes
# clears both, and a phone whose splice closed just reconnects.
SPLICE_IDLE_SECONDS = 120
# A peer that stops reading can't stall a writer longer than this.
WRITE_SECONDS = 10
CHUNK = 65536


class OverBudget(Exception):
    pass


@dataclass
class Link:
    device_id: str
    account_id: str
    writer: asyncio.StreamWriter


@dataclass
class Pending:
    mac_device_id: str
    mac: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
    done: asyncio.Event = field(default_factory=asyncio.Event)


async def _send(writer: asyncio.StreamWriter, data: bytes) -> None:
    writer.write(data)
    async with asyncio.timeout(WRITE_SECONDS):
        await writer.drain()


async def _reply(writer: asyncio.StreamWriter, status: str, extra: str = "") -> None:
    await _send(writer, f"HTTP/1.1 {status}\r\n{extra}Content-Length: 0\r\n\r\n".encode())


async def _copy(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, active: list[float]
) -> None:
    loop = asyncio.get_running_loop()
    try:
        while data := await reader.read(CHUNK):
            active[0] = loop.time()
            writer.write(data)
            await writer.drain()  # Bounded by the splice's idle watch.
    except (ConnectionError, OSError):
        pass  # A reset is just the end of the splice.
    finally:
        writer.close()


class Relay:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.links: dict[str, Link] = {}
        self.pending: dict[str, Pending] = {}
        # Splice tasks per phone and per Mac device, so removing either on the account
        # page cuts every splice through it, including ones from an earlier control link.
        self.phones: defaultdict[str, set[asyncio.Task[None]]] = defaultdict(set)
        self.macs: defaultdict[str, set[asyncio.Task[None]]] = defaultdict(set)
        self.total = 0
        self.accounts: defaultdict[str, int] = defaultdict(int)

    @contextmanager
    def budget(self, account_id: str, sockets: int = 1) -> Iterator[None]:
        if (
            self.total + sockets > RELAY_CONNECTIONS
            or self.accounts[account_id] + sockets > RELAY_PER_ACCOUNT
        ):
            raise OverBudget()
        self.total += sockets
        self.accounts[account_id] += sockets
        try:
            yield
        finally:
            self.total -= sockets
            self.accounts[account_id] -= sockets
            if not self.accounts[account_id]:
                del self.accounts[account_id]

    async def serve(
        self,
        method: str,
        target: str,
        headers: dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            if "origin" in headers:
                await _reply(writer, "403 Forbidden")
            elif method == "CONNECT":
                await self.phone(target, headers, reader, writer)
            elif (method, target) == ("GET", "/v1/relay/mac"):
                await self.mac(headers, reader, writer)
            elif method == "POST" and (match := ACCEPT_PATH.fullmatch(target)):
                await self.accept(match.group(1), headers, reader, writer)
            else:
                await _reply(writer, "404 Not Found")
        except OverBudget:
            await _reply(writer, "429 Too Many Requests", "X-Ducky-Relay: busy\r\n")

    def bearer(self, headers: dict[str, str], kind: str) -> dict[str, Any] | None:
        authorization = headers.get("authorization", "")
        if not authorization.startswith("Bearer "):
            return None
        device = self.store.authenticate(authorization.removeprefix("Bearer "))
        return device if device is not None and device["kind"] == kind else None

    async def mac(
        self, headers: dict[str, str], reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        device = self.bearer(headers, "mac")
        registered = self.store.mac(str(device["id"])) if device else None
        if device is None or registered is None:
            await _reply(writer, "401 Unauthorized")
            return
        link = Link(str(device["id"]), str(device["account_id"]), writer)
        with self.budget(link.account_id):
            replaced = self.links.get(link.device_id)
            self.links[link.device_id] = link
            if replaced is not None:
                # A Mac that reconnects after a network change leaves a dead link behind.
                # Its splices stay counted under the Mac's device id until they end.
                replaced.writer.close()
            await _reply(writer, "200 OK")
            try:
                while True:
                    async with asyncio.timeout(CONTROL_IDLE_SECONDS):
                        line = await reader.readline()
                    if line != b"ping\n":
                        return
                    await _send(writer, b"pong\n")
            finally:
                if self.links.get(link.device_id) is link:
                    del self.links[link.device_id]

    async def phone(
        self,
        target: str,
        headers: dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        match = PHONE_TARGET.fullmatch(target)
        if match is None:
            await _reply(writer, "400 Bad Request")
            return
        device = self.proxy_device(headers)
        if device is None:
            # Apple's URL loading sends the proxy credential only after this challenge.
            await _reply(
                writer,
                "407 Proxy Authentication Required",
                'Proxy-Authenticate: Basic realm="ducky"\r\n',
            )
            return
        # The host id is read fresh: a Mac that re-registered keeps its link.
        link = next(
            (
                link
                for link in self.links.values()
                if link.account_id == device["account_id"]
                and (self.store.mac(link.device_id) or {}).get("host_id") == match.group(1)
            ),
            None,
        )
        if link is None:
            await _reply(writer, "502 Bad Gateway", "X-Ducky-Relay: mac_offline\r\n")
            return
        if len(self.macs[link.device_id]) >= SPLICES_PER_MAC:
            await _reply(writer, "429 Too Many Requests")
            return
        # The phone's socket and, once it accepts, the Mac's.
        with self.budget(link.account_id, 2):
            await self.splice(link, device, reader, writer)

    async def splice(
        self,
        link: Link,
        device: dict[str, Any],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        nonce = secrets.token_hex(16)
        pending = Pending(link.device_id, asyncio.get_running_loop().create_future())
        self.pending[nonce] = pending
        task = asyncio.current_task()
        assert task is not None
        phone_id = str(device["id"])
        mac_id = link.device_id
        self.macs[mac_id].add(task)
        self.phones[phone_id].add(task)
        try:
            await _send(link.writer, f"accept {nonce} {phone_id}\n".encode())
            try:
                async with asyncio.timeout(ACCEPT_SECONDS):
                    mac_reader, mac_writer = await pending.mac
            except TimeoutError:
                await _reply(writer, "504 Gateway Timeout", "X-Ducky-Relay: mac_silent\r\n")
                return
            await _send(writer, b"HTTP/1.1 200 Connection established\r\n\r\n")
            loop = asyncio.get_running_loop()
            active = [loop.time()]
            copies = [
                asyncio.create_task(_copy(reader, mac_writer, active)),
                asyncio.create_task(_copy(mac_reader, writer, active)),
            ]
            try:
                # Either side closing ends both; the other copy would only wait on a dead peer.
                # Silence in both directions for SPLICE_IDLE_SECONDS ends it too.
                while True:
                    left = active[0] + SPLICE_IDLE_SECONDS - loop.time()
                    if left <= 0:
                        break
                    done, _ = await asyncio.wait(
                        copies, timeout=left, return_when=asyncio.FIRST_COMPLETED
                    )
                    if done:
                        break
            finally:
                for copy in copies:
                    copy.cancel()
                mac_writer.close()
        finally:
            self.pending.pop(nonce, None)
            pending.done.set()
            for tasks, key in ((self.macs, mac_id), (self.phones, phone_id)):
                tasks[key].discard(task)
                if not tasks[key]:
                    del tasks[key]

    def proxy_device(self, headers: dict[str, str]) -> dict[str, Any] | None:
        scheme, _, value = headers.get("proxy-authorization", "").partition(" ")
        if scheme != "Basic":
            return None
        try:
            device_id, _, token = base64.b64decode(value, validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return None
        device = self.store.authenticate(token)
        if device is None or device["kind"] != "phone" or device["id"] != device_id:
            return None
        return device

    async def accept(
        self,
        nonce: str,
        headers: dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        device = self.bearer(headers, "mac")
        pending = self.pending.get(nonce)
        # The Mac's socket was already counted with the phone's when the splice began.
        if (
            device is None
            or pending is None
            or pending.mac_device_id != device["id"]
            # The phone gave up waiting and is still answering its 504.
            or pending.mac.done()
        ):
            await _reply(writer, "404 Not Found")
            return
        del self.pending[nonce]
        pending.mac.set_result((reader, writer))
        await _reply(writer, "200 OK")
        # The phone's handler owns the splice; this connection lives until it ends.
        await pending.done.wait()

    def drop(self, device_ids: set[str]) -> None:
        """Cut off removed devices: a phone's splices, or a Mac's link and everything through it."""
        for device_id in device_ids:
            for task in (*self.phones.get(device_id, ()), *self.macs.get(device_id, ())):
                task.cancel()
            link = self.links.pop(device_id, None)
            if link is not None:
                link.writer.close()
