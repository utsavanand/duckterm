"""Disposable loopback TLS hosts for native tests; no real configuration or credentials."""

import asyncio
import json
import os
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

from duckterm.editions import LITE, EditionConfig
from duckterm.mobile.bridge import Bridge
from duckterm.mobile.cli import configure, invitation
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server


def ordinary_fixture_view(history: HistoryStore) -> None:
    """Expose only the named protocol fixture as ordinary; keep persisted test:true."""
    session, sessions, folders = history.session, history.sessions, history.folders

    def view(row):
        return {**row, "test": False} if row and row["session_key"] == "test-agent" else row

    def folder_view(*, include_test=True):
        names = set(folders(include_test=include_test))
        row = session("test-agent")
        group = row.get("grp") if row else None
        while not include_test and group:
            names.add(group)
            group = group.rsplit("/", 1)[0] if "/" in group else None
        return sorted(names, key=str.lower)

    history.session = lambda key: view(session(key))
    history.sessions = lambda: [view(row) for row in sessions()]
    history.folders = folder_view


async def run(root: Path, mode: str) -> None:
    os.environ["HOME"] = str(root)
    os.environ["DUCKTERM_HOME"] = str(root)
    os.environ["DUCKTERM_TMUX_SOCKET"] = "ducky-native-test-" + str(os.getpid())
    os.environ["DUCKTERM_SUMMARIZER"] = "off"
    configure(
        root, "127.0.0.1", 4430, hostname="ducky-native-fixture.local" if mode == "local" else None
    )
    path = root / "ducky-bridge.json"
    config = json.loads(path.read_text())
    if mode == "legacy-local":
        # Reuse an existing IP-only leaf while newly pairing with a stable name.
        config.update(hostname="ducky-native-fixture.local", tls_name="127.0.0.1")
    # Account pairing is still behind the development flag.
    edition = EditionConfig("lite", LITE.features | {"ducky_remote"}) if mode == "relay" else LITE
    history = HistoryStore(root / "state.sqlite", edition=edition)
    server = Server(history=history, edition=edition)
    ordinary_fixture_view(history)
    bridge = Bridge(server, root)
    secondary = None
    counters = {"requests": 0, "handshakes": 0, "relayed": 0}
    redirect_next = False
    transcript = None
    original_dispatch = bridge.dispatch

    async def dispatch(*args, **kwargs):
        counters["requests"] += 1
        if mode == "v1" and args[1].startswith("/v2/"):
            return 404, {"error": "Read-only endpoint unavailable"}
        return await original_dispatch(*args, **kwargs)

    bridge.dispatch = dispatch
    original_handle = bridge.handle

    async def counted_handle(reader, writer, peer=None):
        if peer is not None and peer.startswith("relay:"):
            counters["relayed"] += 1
        await original_handle(reader, writer, peer)

    bridge.handle = counted_handle

    async def handle(reader, writer):
        nonlocal redirect_next
        if not redirect_next:
            await bridge.handle(reader, writer)
            return
        redirect_next = False
        try:
            async with asyncio.timeout(3):
                await reader.readuntil(b"\r\n\r\n")
                counters["requests"] += 1
                # A loopback-only redirect detects following without risking external traffic.
                writer.write(
                    f"HTTP/1.1 302 Found\r\nLocation: https://[::1]:{config['port']}/v1/pair/status\r\n"
                    "Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
                )
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(root / "ducky-cert.pem", root / "ducky-key.pem")

    def handshake(*_args):
        counters["handshakes"] += 1

    context.set_servername_callback(handshake)
    bridge.context = context
    relay = None
    try:
        event_extra = {}
        if mode == "conversations":
            from types import SimpleNamespace

            from duckterm.core.orchestrator import SessionSupervisor
            from duckterm.mobile import delivery
            from duckterm.runtimes.claude_code import project_slug
            from duckterm.runtimes.generic import GenericRuntime

            cwd = root / "project"
            cwd.mkdir()
            event_extra = {
                "runtime": "claude-code",
                "cwd": str(cwd),
                "session_id": "fixture-native",
            }
            transcript = root / ".claude/projects" / project_slug(cwd) / "fixture-native.jsonl"
            transcript.parent.mkdir(parents=True)
            transcript.write_text(
                json.dumps(
                    {"type": "user", "message": {"role": "user", "content": "Fixture question"}}
                )
                + "\n"
                + json.dumps(
                    {
                        "type": "assistant",
                        "message": {"role": "assistant", "content": "Fixture reply"},
                    }
                )
                + "\n"
            )
            supervisor = SessionSupervisor(
                bus=server.bus,
                runtime=GenericRuntime("cat"),
                session_key="test-agent",
                cwd=str(cwd),
                extra={"test": True},
            )
            supervisor.runtime = SimpleNamespace(name="claude-code")
            supervisor._tmux_target = "rd_test_mobile_synthetic"
            server.orchestrator._supervisors["test-agent"] = supervisor
            # This fixture checks protocol acceptance, never a real terminal.
            delivery.identity = lambda _: "%fixture:1:0"

            def prohibited_terminal(*_args):
                raise AssertionError("TLS conversation fixture must never touch a terminal")

            delivery.write = prohibited_terminal
            delivery.screen = prohibited_terminal
            bridge.messages.ensure_worker = lambda: None
        history.record(
            {
                "_id": "initial",
                "_ts": 1,
                "event_type": "SessionStart",
                "session_key": "test-agent",
                "test": True,
                **event_extra,
            }
        )
        history.set_meta("test-agent", name="Native protocol test", group="Test folder")
        assert history._conn.execute("SELECT test FROM sessions").fetchone()[0] == 1
        if mode == "conversations":
            history.set_state("test-agent", "busy", now=2)
        bridge.listener = await asyncio.start_server(
            handle, "127.0.0.1", 0, ssl=context, ssl_handshake_timeout=3, limit=8192
        )
        config["port"] = bridge.listener.sockets[0].getsockname()[1]
        # One identity on two distinct private literals models DHCP/address-family churn.
        secondary = await asyncio.start_server(
            handle, "::1", config["port"], ssl=context, ssl_handshake_timeout=3, limit=8192
        )
        path.write_text(json.dumps(config))
        certificate = subprocess.run(
            ["openssl", "x509", "-in", str(root / "ducky-cert.pem"), "-noout", "-text"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
        assert "CA:FALSE" in certificate and "CA:TRUE" not in certificate
        print(invitation(root), flush=True)
        if mode == "relay":
            relay = await start_relay(root, bridge, config)
            print(json.dumps(relay["phone"]), flush=True)
        while line := await asyncio.to_thread(sys.stdin.readline):
            operation, identifier = line.strip().split(" ", 1)
            if operation == "approve":
                bridge.grants.approve(identifier)
            elif operation == "approve-conversations" and mode == "conversations":
                bridge.grants.approve(
                    identifier, capabilities=["conversation:read", "session:send"]
                )
            elif operation == "stop-session" and mode == "conversations":
                history.set_state("test-agent", "stopped", now=3)
            elif operation == "remove-history" and transcript is not None:
                transcript.unlink()
            elif operation == "revoke":
                bridge.grants.revoke(identifier)
            elif operation == "redirect":
                redirect_next = True
            elif operation == "stop-v4":
                bridge.listener.close()
                await bridge.listener.wait_closed()
                bridge.listener = None
            elif operation == "stats":
                print(json.dumps({**counters, "ca": False}), flush=True)
                continue
            elif operation == "code":
                # The code the Mac's approval window would show for this phone.
                device = next(d for d in bridge.grants.devices() if d["id"] == identifier)
                print(device.get("code", "none"), flush=True)
                continue
            else:
                raise ValueError("Unknown fixture action")
            print("ok", flush=True)
    finally:
        if relay is not None:
            relay["runner"].cancel()
            await relay["connector"].close()
            relay["listener"].close()
            await relay["listener"].wait_closed()
            relay["store"].close()
        if secondary is not None:
            secondary.close()
            await secondary.wait_closed()
        await bridge.close()
        history.purge_test_sessions()
        history.close()


async def start_relay(root: Path, bridge: Bridge, config: dict) -> dict:
    """The account service and relay on loopback, with this Mac signed in and connected."""
    import base64
    import hashlib

    from duckterm.cloud import tickets
    from duckterm.cloud.__main__ import tls_context
    from duckterm.cloud.service import AccountService, serve
    from duckterm.cloud.store import Store
    from duckterm.helpers.private_files import private_write
    from duckterm.mobile import account
    from duckterm.mobile.relay import Connector

    cloud = root / "cloud"
    cloud.mkdir()
    configure(cloud, "127.0.0.1", 4430)
    store = Store(root / "accounts.sqlite")
    owner = store.account(7, "octo")
    mac_id, mac_token = store.add_device(owner, "mac", "Fixture Mac")
    phone_id, phone_token = store.add_device(owner, "phone", "Fixture iPhone")
    with bridge.grants.locked() as state:
        host_id = state["host_id"]
    pin = hashlib.sha256(
        ssl.PEM_cert_to_DER_cert((root / "ducky-cert.pem").read_text())
    ).hexdigest()
    secret = store.register_mac(
        mac_id,
        {
            "host_id": host_id,
            "certificate_sha256": pin,
            "tls_name": None,
            "url": f"https://127.0.0.1:{config['port']}",
        },
    )
    service = AccountService(store, None, "https://cloud.invalid")  # type: ignore[arg-type]
    listener = await serve(
        service,
        "127.0.0.1",
        0,
        tls_context(
            {
                "DUCKY_CLOUD_CERT": str(cloud / "ducky-cert.pem"),
                "DUCKY_CLOUD_KEY": str(cloud / "ducky-key.pem"),
            }
        ),
    )
    port = listener.sockets[0].getsockname()[1]
    private_write(
        root / account.ACCOUNT_FILE,
        json.dumps(
            {
                "cloud_url": f"https://127.0.0.1:{port}",
                "session_token": mac_token,
                "host_id": host_id,
                "ticket_secret": base64.urlsafe_b64encode(secret).decode(),
            }
        ),
    )
    ticket = tickets.mint(
        secret,
        {
            "account_id": owner,
            "login": "octo",
            "phone_id": phone_id,
            "phone_name": "Fixture iPhone",
            "host_id": host_id,
        },
    )
    trusted = ssl.create_default_context(cafile=str(cloud / "ducky-cert.pem"))
    connector = Connector(bridge, root, trusted)
    runner = asyncio.create_task(connector.run())
    async with asyncio.timeout(10):
        while not service.relay.links:
            await asyncio.sleep(0.02)
    relay_pin = hashlib.sha256(
        ssl.PEM_cert_to_DER_cert((cloud / "ducky-cert.pem").read_text())
    ).hexdigest()
    return {
        "store": store,
        "listener": listener,
        "connector": connector,
        "runner": runner,
        "phone": {
            "port": port,
            "device_id": phone_id,
            "token": phone_token,
            "pin": relay_pin,
            "ticket": ticket,
        },
    }


if __name__ == "__main__":
    fixture_mode = sys.argv[1] if len(sys.argv) > 1 else "literal"
    if fixture_mode not in {"literal", "local", "legacy-local", "v1", "conversations", "relay"}:
        raise ValueError("Unknown fixture mode")
    with tempfile.TemporaryDirectory(prefix="ducky-native-test-") as directory:
        asyncio.run(run(Path(directory).resolve(), fixture_mode))
