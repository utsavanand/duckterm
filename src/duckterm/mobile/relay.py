"""Reach this Mac's Ducky listener through the account relay, away from the LAN.

The Mac only ever connects out. It keeps one control connection to the relay;
for each phone that asks, it opens one more and serves it exactly like a LAN
connection: the phone's TLS ends here, on the bridge's own certificate, so the
relay copies bytes it cannot read.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import re
import socket
import ssl
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from duckterm.helpers.private_files import private_read
from duckterm.mobile import account

if TYPE_CHECKING:
    from duckterm.mobile.bridge import Bridge

PING_SECONDS = 25
# The relay pongs every ping, so silence this long means a dead connection.
SILENT_SECONDS = 60
RETRY_SECONDS = (1, 2, 5, 10, 30, 60)
# No account here yet: look again this often, so a phone that signs in right
# after this Mac reaches it at once. Reading one small file costs nothing.
ACCOUNT_POLL_SECONDS = 1
# Refused by the service (signed out there, or signed in before Ducky was turned on):
# ask again with the same session after this long.
SIGNED_OUT_SECONDS = 30
ACCEPT_LINE = re.compile(rb"accept ([0-9a-f]{32}) ([0-9a-f]{32})\n")
CHUNK = 65536
# The relay allows 12 splices per Mac; anything past that is a confused or hostile relay.
ACCEPTS = 16


class Refused(Exception):
    pass


class Connector:
    def __init__(
        self, bridge: Bridge, directory: Path, context: ssl.SSLContext | None = None
    ) -> None:
        self.bridge = bridge
        self.directory = directory
        self.context = context or ssl.create_default_context()
        self.tasks: set[asyncio.Task[None]] = set()

    def account(self) -> tuple[str, int, str] | None:
        raw = private_read(self.directory / account.ACCOUNT_FILE)
        stored = json.loads(raw) if raw else None
        if not stored or not stored.get("host_id") or not stored.get("session_token"):
            return None
        url = urlsplit(stored["cloud_url"])
        if url.scheme != "https" or not url.hostname:
            return None
        return url.hostname, url.port or 443, stored["session_token"]

    async def open(
        self, host: str, port: int, request: str
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        async with asyncio.timeout(15):
            reader, writer = await asyncio.open_connection(
                host, port, ssl=self.context, server_hostname=host, limit=8192
            )
            try:
                writer.write(request.encode())
                await writer.drain()
                head = await reader.readuntil(b"\r\n\r\n")
            except BaseException:
                writer.close()
                raise
        if not head.startswith(b"HTTP/1.1 200 "):
            writer.close()
            raise Refused(head.split(b"\r\n", 1)[0].decode("latin-1"))
        return reader, writer

    async def run(self) -> None:
        failures = 0
        while True:
            found = await asyncio.to_thread(self.account)
            if found is None:
                await asyncio.sleep(ACCOUNT_POLL_SECONDS)
                continue
            host, port, token = found
            try:
                reader, writer = await self.open(
                    host,
                    port,
                    f"GET /v1/relay/mac HTTP/1.1\r\nHost: {host}\r\n"
                    f"Authorization: Bearer {token}\r\n\r\n",
                )
            except Refused:
                # Signed out on the service, or registered under another account.
                await self.refused(found)
                continue
            except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                await asyncio.sleep(RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)])
                failures += 1
                continue
            failures = 0
            try:
                await self.listen(reader, writer, host, port, token)
            except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
                pass
            finally:
                writer.close()
            # Spread reconnects so a relay restart isn't met by every Mac at once.
            await asyncio.sleep(random.uniform(0.5, 3))

    async def refused(self, found: tuple[str, int, str]) -> None:
        """Wait before asking with the refused session again, but go at once when
        this Mac signs in afresh, as it does after its account is deleted."""
        for _ in range(SIGNED_OUT_SECONDS // ACCOUNT_POLL_SECONDS):
            await asyncio.sleep(ACCOUNT_POLL_SECONDS)
            if await asyncio.to_thread(self.account) != found:
                return

    async def listen(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        host: str,
        port: int,
        token: str,
    ) -> None:
        async def ping() -> None:
            while True:
                await asyncio.sleep(PING_SECONDS)
                writer.write(b"ping\n")
                async with asyncio.timeout(SILENT_SECONDS):
                    await writer.drain()

        pinger = asyncio.create_task(ping())
        try:
            while True:
                async with asyncio.timeout(SILENT_SECONDS):
                    line = await reader.readline()
                if not line:
                    return
                if line == b"pong\n":
                    continue
                match = ACCEPT_LINE.fullmatch(line)
                if match is None:
                    raise ValueError("Unexpected relay message")
                nonce, phone = match.group(1).decode(), match.group(2).decode()
                if len(self.tasks) >= ACCEPTS:
                    continue  # The relay answers that phone 504 once it gives up waiting.
                task = asyncio.create_task(self.accept(host, port, token, nonce, phone))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        finally:
            pinger.cancel()

    async def accept(self, host: str, port: int, token: str, nonce: str, phone: str) -> None:
        """Join one phone: the relay connection on one side, the bridge's TLS on the other."""
        tls = self.bridge.context
        if tls is None:
            return
        try:
            relay_reader, relay_writer = await self.open(
                host,
                port,
                f"POST /v1/relay/accept/{nonce} HTTP/1.1\r\nHost: {host}\r\n"
                f"Authorization: Bearer {token}\r\nContent-Length: 0\r\n\r\n",
            )
        except (Refused, OSError, TimeoutError, asyncio.IncompleteReadError):
            return
        # A socket pair lets asyncio's own server-side TLS run over the relayed bytes,
        # and anything the relay sent right after its answer is copied, never dropped.
        outer, inner = socket.socketpair()
        loop = asyncio.get_running_loop()
        try:
            pair_reader, pair_writer = await asyncio.open_connection(sock=outer, limit=8192)
        except BaseException:
            outer.close()
            inner.close()
            relay_writer.close()
            raise
        # The copies carry the phone's ClientHello, so they start before the handshake.
        copies = [
            asyncio.create_task(_copy(relay_reader, pair_writer)),
            asyncio.create_task(_copy(pair_reader, relay_writer)),
        ]
        try:
            protocol = asyncio.StreamReaderProtocol(
                asyncio.StreamReader(limit=8192, loop=loop),
                lambda r, w: self.bridge.handle(r, w, peer=f"relay:{phone}"),
                loop=loop,
            )
            try:
                await loop.connect_accepted_socket(
                    lambda: protocol, inner, ssl=tls, ssl_handshake_timeout=5
                )
            except (OSError, ssl.SSLError, TimeoutError):
                inner.close()
                return
            await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for copy in copies:
                copy.cancel()
            pair_writer.close()
            relay_writer.close()

    async def close(self) -> None:
        for task in tuple(self.tasks):
            task.cancel()
        for task in tuple(self.tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()
