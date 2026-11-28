"""Join a phone's connection to its Mac and copy bytes it cannot read.

The Mac keeps one control connection open (GET /v1/relay/mac). A phone sends
an HTTP CONNECT for <host_id>.ducky.invalid; the relay tells the Mac over the
control connection, the Mac opens a fresh connection for it
(POST /v1/relay/accept/<nonce>), and the two are spliced. The phone then runs
its usual TLS session, pinned to the Mac's certificate, inside the splice.

The relay only checks that the phone and the Mac share an account. Whether the
phone may use the Mac's agents is still the Mac's own decision.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
import secrets
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from duckterm.cloud.store import Store

PHONE_TARGET = re.compile(r"([0-9a-f]{32})\.ducky\.invalid:(\d{1,5})")
ACCEPT_PATH = re.compile(r"/v1/relay/accept/([0-9a-f]{32})")
# The Mac pings every 25 s; two missed pings drop the link.
CONTROL_IDLE_SECONDS = 60
ACCEPT_SECONDS = 10
# Each phone keeps a read connection, a long poll and the odd send open. With the
# control link this stays under the service's 16 connections per address.
SPLICES_PER_MAC = 12
CHUNK = 65536


@dataclass
class Link:
    device_id: str
    account_id: str
    host_id: str
    writer: asyncio.StreamWriter
    splices: set[asyncio.Task[None]] = field(default_factory=set)


@dataclass
class Pending:
    mac_device_id: str
    mac: asyncio.Future[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
    done: asyncio.Event = field(default_factory=asyncio.Event)


async def _reply(writer: asyncio.StreamWriter, status: str, extra: str = "") -> None:
    writer.write(f"HTTP/1.1 {status}\r\n{extra}Content-Length: 0\r\n\r\n".encode())
    await writer.drain()


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass  # A reset is just the end of the splice.
    finally:
        writer.close()


class Relay:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.links: dict[str, Link] = {}
        self.pending: dict[str, Pending] = {}
        # Splice tasks per phone device, so removing a phone on the account page cuts it off.
        self.phones: defaultdict[str, set[asyncio.Task[None]]] = defaultdict(set)

    async def serve(
        self,
        method: str,
        target: str,
        headers: dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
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
        link = Link(str(device["id"]), str(device["account_id"]), registered["host_id"], writer)
        replaced = self.links.get(link.device_id)
        self.links[link.device_id] = link
        if replaced is not None:
            # A Mac that reconnects after a network change leaves a dead link behind.
            replaced.writer.close()
        await _reply(writer, "200 OK")
        try:
            while True:
                async with asyncio.timeout(CONTROL_IDLE_SECONDS):
                    line = await reader.readline()
                if line != b"ping\n":
                    return
                writer.write(b"pong\n")
                await writer.drain()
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
        link = next(
            (
                link
                for link in self.links.values()
                if link.account_id == device["account_id"] and link.host_id == match.group(1)
            ),
            None,
        )
        if link is None:
            await _reply(writer, "502 Bad Gateway", "X-Ducky-Relay: mac_offline\r\n")
            return
        if len(link.splices) >= SPLICES_PER_MAC:
            await _reply(writer, "429 Too Many Requests")
            return
        nonce = secrets.token_hex(16)
        pending = Pending(link.device_id, asyncio.get_running_loop().create_future())
        self.pending[nonce] = pending
        task = asyncio.current_task()
        assert task is not None
        phone_id = str(device["id"])
        link.splices.add(task)
        self.phones[phone_id].add(task)
        try:
            link.writer.write(f"accept {nonce} {phone_id}\n".encode())
            await link.writer.drain()
            try:
                async with asyncio.timeout(ACCEPT_SECONDS):
                    mac_reader, mac_writer = await pending.mac
            except TimeoutError:
                await _reply(writer, "504 Gateway Timeout", "X-Ducky-Relay: mac_silent\r\n")
                return
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            copies = [
                asyncio.create_task(_copy(reader, mac_writer)),
                asyncio.create_task(_copy(mac_reader, writer)),
            ]
            try:
                # Either side closing ends both; the other copy would only wait on a dead peer.
                await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for copy in copies:
                    copy.cancel()
                mac_writer.close()
        finally:
            self.pending.pop(nonce, None)
            pending.done.set()
            link.splices.discard(task)
            self.phones[phone_id].discard(task)
            if not self.phones[phone_id]:
                del self.phones[phone_id]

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
            for task in tuple(self.phones.get(device_id, ())):
                task.cancel()
            link = self.links.pop(device_id, None)
            if link is not None:
                link.writer.close()
                for task in tuple(link.splices):
                    task.cancel()
