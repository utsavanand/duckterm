"""Follow local opt-in and network changes without restarting the terminal server."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import ssl
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.helpers import instance
from duckterm.helpers.private_files import private_read, private_write
from duckterm.mobile import network
from duckterm.mobile.analysis import Analysis
from duckterm.mobile.bridge import Bridge, start
from duckterm.mobile.cli import address, local_name
from duckterm.mobile.messages import Messages
from duckterm.mobile.push import Notifier
from duckterm.mobile.relay import Connector

if TYPE_CHECKING:
    from duckterm.server import Server


class Manager:
    def __init__(self, server: Server, directory: Path | None = None) -> None:
        self.server = server
        self.directory = directory or instance.home()
        self.bridge: Bridge | None = None
        self.connector: tuple[Connector, asyncio.Task[None]] | None = None
        self.notifier: asyncio.Task[None] | None = None
        self.signature: tuple[str, str, str, int] | None = None
        self.status: dict[str, Any] | None = None
        self.messages = Messages(server, self.directory)
        self.analysis = Analysis(server, self.directory)

    def desired(self) -> tuple[tuple[str, str, str, int], dict[str, Any]] | None:
        raw = private_read(self.directory / "ducky-bridge.json")
        if raw is None:
            return None
        config = json.loads(raw)
        if not isinstance(config, dict) or config.get("version") != 1:
            raise ValueError("Unsupported Ducky bridge configuration")
        host = address(config["address"])
        port = config["port"]
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Invalid Ducky port")
        if config.get("hostname"):
            local_name(config["hostname"])
        if config.get("interface"):
            # Discovery refuses ambiguity, public addresses and virtual adapters.
            # The old address is only a saved identity hint, never a wildcard.
            host = network.detect_address(interface=config["interface"], family=config["family"])
        certificate = private_read(self.directory / "ducky-cert.pem")
        if certificate is None:
            raise ValueError("Ducky identity is unavailable")
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(certificate)).hexdigest()
        signature = (raw, host, fingerprint, (self.directory / "ducky-key.pem").stat().st_mtime_ns)
        return signature, {"address": host, "port": port, "certificate_sha256": fingerprint}

    async def report(self, status: dict[str, Any]) -> None:
        if status != self.status:
            await asyncio.to_thread(
                private_write,
                self.directory / "ducky-status.json",
                json.dumps(
                    {"version": 1, "pid": os.getpid(), "updated_at": int(time.time()), **status}
                ),
            )
            self.status = status

    async def close_listener(self) -> None:
        bridge, self.bridge = self.bridge, None
        self.signature = None
        if self.notifier is not None:
            self.notifier.cancel()
            self.notifier = None
        if self.connector is not None:
            connector, runner = self.connector
            self.connector = None
            runner.cancel()
            await connector.close()
        if bridge is not None:
            await bridge.close()

    async def tick(self) -> None:
        try:
            desired = await asyncio.to_thread(self.desired)
            if desired is None:
                await self.messages.disable()
                await self.analysis.disable()
                await self.close_listener()
                if self.status is not None:
                    await self.report({"state": "disabled"})
                return
            signature, status = desired
            if self.signature == signature:
                return
            await self.close_listener()
            self.bridge = await start(
                self.server,
                directory=self.directory,
                bind_address=status["address"],
                messages=self.messages,
                analysis=self.analysis,
            )
            if self.bridge is None:
                return  # Disabled while the new listener was being prepared.
            # A concurrent opt-out/reconfiguration must not leave an old listener
            # advertised as ready. dispatch also checks opt-out before each read.
            if await asyncio.to_thread(self.desired) != desired:
                await self.close_listener()
                return
            await self.messages.start()
            await self.analysis.start()
            if self.server.edition.includes("ducky_remote"):
                # Idles until this Mac is signed in; reaches the phone away from the LAN.
                connector = Connector(self.bridge, self.directory)
                self.connector = (connector, asyncio.create_task(connector.run()))
                self.notifier = asyncio.create_task(Notifier(self.server, self.directory).run())
            self.signature = signature
            await self.report({"state": "ready", **status})
        except (OSError, ValueError, KeyError, TypeError):
            await self.close_listener()
            await self.report({"state": "unavailable"})

    async def run(self) -> None:
        try:
            while True:
                try:
                    await self.tick()
                except Exception:
                    # An optional listener or damaged local file must never stop
                    # the terminal server. tick retries after the next interval.
                    await self.close_listener()
                await asyncio.sleep(2)
        finally:
            await self.messages.close()
            await self.analysis.close()
            await self.close_listener()
            if self.status is not None:
                with contextlib.suppress(OSError, ValueError):
                    await self.report({"state": "stopped"})
