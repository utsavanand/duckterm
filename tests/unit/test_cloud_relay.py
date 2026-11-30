"""Relay: a phone reaches its own Mac's listener through the account service, over real TLS."""

import asyncio
import base64
import contextlib
import json
import ssl
from pathlib import Path

import pytest
from tests.unit.test_cloud_accounts import HOST, FakeGitHub, mac_session, phone_session, register

import duckterm.cloud.relay as relay_module
import duckterm.cloud.service as service_module
from duckterm.cloud.__main__ import tls_context
from duckterm.cloud.github import GitHubUser
from duckterm.cloud.service import AccountService, serve
from duckterm.cloud.store import Store
from duckterm.helpers.private_files import private_write
from duckterm.mobile import account
from duckterm.mobile.cli import configure
from duckterm.mobile.relay import Connector


class FakeBridge:
    """Stands in for the Ducky listener: answers each request with the peer label it was given."""

    def __init__(self, directory: Path) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(directory / "ducky-cert.pem", directory / "ducky-key.pem")
        self.peers: list[str] = []

    async def handle(self, reader, writer, peer=None):
        self.peers.append(peer)
        try:
            while line := await reader.readline():
                while (await reader.readline()) not in (b"\r\n", b""):
                    pass
                body = json.dumps({"line": line.decode().strip(), "peer": peer}).encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
                await writer.drain()
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()


@pytest.fixture
def world(tmp_path):
    cloud_dir, mac_dir = tmp_path / "cloud", tmp_path / "mac"
    cloud_dir.mkdir()
    mac_dir.mkdir()
    configure(cloud_dir, "127.0.0.1", 4430)
    configure(mac_dir, "127.0.0.1", 4430)
    github = FakeGitHub()
    store = Store(tmp_path / "accounts.sqlite")
    service = AccountService(store, github, "https://cloud.example")
    mac = mac_session(service, github)
    register(service, mac)
    phone = phone_session(service, github)
    stranger = phone_session(service, github, GitHubUser(8, "someone-else"))
    yield service, mac, phone, stranger, cloud_dir, mac_dir
    store.close()


def trusting(directory: Path) -> ssl.SSLContext:
    """A client that accepts only this directory's certificate, as Ducky's pin does."""
    return ssl.create_default_context(cafile=str(directory / "ducky-cert.pem"))


async def connect(port, cloud_dir, session=None, host=HOST, extra=""):
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", port, ssl=trusting(cloud_dir), server_hostname="127.0.0.1"
    )
    authorization = ""
    if session is not None:
        credential = f"{session['device_id']}:{session['session_token']}".encode()
        authorization = f"Proxy-Authorization: Basic {base64.b64encode(credential).decode()}\r\n"
    writer.write(
        f"CONNECT {host}.ducky.invalid:4430 HTTP/1.1\r\n"
        f"Host: {host}.ducky.invalid:4430\r\n{authorization}{extra}\r\n".encode()
    )
    head = await reader.readuntil(b"\r\n\r\n")
    return head, reader, writer


async def ask(reader, writer, path):
    writer.write(f"GET {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    head = await reader.readuntil(b"\r\n\r\n")
    length = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
    return json.loads(await reader.readexactly(length))


def relay_test(world, body):
    service, mac, phone, stranger, cloud_dir, mac_dir = world
    context = tls_context(
        {
            "DUCKY_CLOUD_CERT": str(cloud_dir / "ducky-cert.pem"),
            "DUCKY_CLOUD_KEY": str(cloud_dir / "ducky-key.pem"),
        }
    )
    bridge = FakeBridge(mac_dir)

    async def run():
        listener = await serve(service, "127.0.0.1", 0, context)
        port = listener.sockets[0].getsockname()[1]
        private_write(
            mac_dir / account.ACCOUNT_FILE,
            json.dumps(
                {
                    "cloud_url": f"https://127.0.0.1:{port}",
                    "session_token": mac["session_token"],
                    "host_id": HOST,
                }
            ),
        )
        connector = Connector(bridge, mac_dir, trusting(cloud_dir))  # type: ignore[arg-type]
        runner = asyncio.create_task(connector.run())
        try:
            async with asyncio.timeout(5):
                while not service.relay.links:
                    await asyncio.sleep(0.02)
            await body(port, bridge)
        finally:
            runner.cancel()
            await connector.close()
            listener.close()
            await listener.wait_closed()

    asyncio.run(run())


@pytest.mark.parametrize("initial_account", ["missing", "refused"])
def test_a_mac_links_to_the_relay_within_seconds_of_signing_in(world, initial_account):
    # Before, a Mac running signed out, or refused by the service, looked again only
    # after 30 s, so a phone that signed in right after it couldn't reach the Mac.
    service, mac, _, _, cloud_dir, mac_dir = world
    context = tls_context(
        {
            "DUCKY_CLOUD_CERT": str(cloud_dir / "ducky-cert.pem"),
            "DUCKY_CLOUD_KEY": str(cloud_dir / "ducky-key.pem"),
        }
    )

    async def run():
        listener = await serve(service, "127.0.0.1", 0, context)
        port = listener.sockets[0].getsockname()[1]
        connector = Connector(FakeBridge(mac_dir), mac_dir, trusting(cloud_dir))  # type: ignore[arg-type]
        runner = asyncio.create_task(connector.run())
        try:
            # Signed out on the service first (its account deleted, say), then signed in again.
            refused = {
                "cloud_url": f"https://127.0.0.1:{port}",
                "session_token": "x" * 43,
                "host_id": HOST,
            }
            if initial_account == "refused":
                private_write(mac_dir / account.ACCOUNT_FILE, json.dumps(refused))
            await asyncio.sleep(0.5)
            assert not service.relay.links
            signed_in = {
                "cloud_url": f"https://127.0.0.1:{port}",
                "session_token": mac["session_token"],
                "host_id": HOST,
            }
            private_write(mac_dir / account.ACCOUNT_FILE, json.dumps(signed_in))
            async with asyncio.timeout(3):
                while not service.relay.links:
                    await asyncio.sleep(0.02)
        finally:
            runner.cancel()
            await connector.close()
            listener.close()
            await listener.wait_closed()

    asyncio.run(run())


def test_a_phone_reaches_its_mac_through_the_relay_with_tls_ending_on_the_mac(world):
    _, _, phone, _, cloud_dir, mac_dir = world

    async def body(port, bridge):
        head, reader, writer = await connect(port, cloud_dir, phone)
        assert head.startswith(b"HTTP/1.1 200 ")
        # The inner session is pinned to the Mac's own certificate, not the relay's.
        await writer.start_tls(trusting(mac_dir), server_hostname="127.0.0.1")
        first = await ask(reader, writer, "/v1/pair/status")
        second = await ask(reader, writer, "/v2/snapshot")
        assert first == {
            "line": "GET /v1/pair/status HTTP/1.1",
            "peer": f"relay:{phone['device_id']}",
        }
        assert second["line"] == "GET /v2/snapshot HTTP/1.1"
        # Both requests rode one kept-alive splice.
        assert bridge.peers == [f"relay:{phone['device_id']}"]
        writer.close()

    relay_test(world, body)


def test_the_relay_refuses_unauthenticated_cross_account_offline_and_browser_requests(world):
    service, _, phone, stranger, cloud_dir, _ = world

    async def body(port, bridge):
        head, _, writer = await connect(port, cloud_dir)
        assert head.startswith(b"HTTP/1.1 407 ") and b"Proxy-Authenticate: Basic" in head
        writer.close()
        # Another account's phone can't find this Mac, even knowing its host id.
        head, _, writer = await connect(port, cloud_dir, stranger)
        assert head.startswith(b"HTTP/1.1 502 ") and b"mac_offline" in head
        writer.close()
        head, _, writer = await connect(port, cloud_dir, phone, host="c" * 32)
        assert head.startswith(b"HTTP/1.1 502 ")
        writer.close()
        head, _, writer = await connect(port, cloud_dir, phone, extra="Origin: https://x.test\r\n")
        assert head.startswith(b"HTTP/1.1 403 ")
        writer.close()
        # A phone's credential can't stand in for the Mac's control link.
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", port, ssl=trusting(cloud_dir), server_hostname="127.0.0.1"
        )
        writer.write(
            f"GET /v1/relay/mac HTTP/1.1\r\nAuthorization: Bearer {phone['session_token']}"
            "\r\n\r\n".encode()
        )
        assert (await reader.readline()).startswith(b"HTTP/1.1 401 ")
        writer.close()
        assert bridge.peers == []

    relay_test(world, body)


def test_removing_the_phone_on_the_account_page_cuts_its_open_relay_connection(world):
    service, mac, phone, _, cloud_dir, mac_dir = world

    async def body(port, bridge):
        head, reader, writer = await connect(port, cloud_dir, phone)
        await writer.start_tls(trusting(mac_dir), server_hostname="127.0.0.1")
        assert (await ask(reader, writer, "/v2/snapshot"))["peer"].startswith("relay:")
        status, _, _ = await service.dispatch(
            "DELETE",
            f"/v1/devices/{phone['device_id']}",
            {"authorization": "Bearer " + mac["session_token"]},
            b"",
            "198.51.100.1",
        )
        assert status == 200
        async with asyncio.timeout(2):
            with contextlib.suppress(ConnectionError, ssl.SSLError):
                assert await reader.read() == b""
        assert not service.relay.phones
        writer.close()

    relay_test(world, body)


async def raw_mac_link(port, cloud_dir, token):
    """A second control link for the same Mac, as after a network change."""
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", port, ssl=trusting(cloud_dir), server_hostname="127.0.0.1"
    )
    writer.write(f"GET /v1/relay/mac HTTP/1.1\r\nAuthorization: Bearer {token}\r\n\r\n".encode())
    assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200 ")
    return reader, writer


def test_a_reconnected_mac_keeps_its_splices_capped_and_removable(world, monkeypatch):
    service, mac, phone, _, cloud_dir, mac_dir = world
    monkeypatch.setattr(relay_module, "SPLICES_PER_MAC", 1)

    async def body(port, bridge):
        _, reader, writer = await connect(port, cloud_dir, phone)
        await writer.start_tls(trusting(mac_dir), server_hostname="127.0.0.1")
        assert (await ask(reader, writer, "/v2/snapshot"))["peer"].startswith("relay:")
        # The Mac reconnects: its old splice still counts against its cap.
        _, control = await raw_mac_link(port, cloud_dir, mac["session_token"])
        head, _, second = await connect(port, cloud_dir, phone)
        assert head.startswith(b"HTTP/1.1 429 ")
        second.close()
        # Removing the Mac cuts the splice that began on its earlier link.
        status, _, _ = await service.dispatch(
            "DELETE",
            f"/v1/devices/{mac['device_id']}",
            {"authorization": "Bearer " + phone["session_token"]},
            b"",
            "198.51.100.1",
        )
        assert status == 200
        async with asyncio.timeout(2):
            with contextlib.suppress(ConnectionError, ssl.SSLError):
                assert await reader.read() == b""
        assert not service.relay.macs
        control.close()
        writer.close()

    relay_test(world, body)


def test_relay_connections_have_their_own_budget_apart_from_sign_in(world, monkeypatch):
    service, mac, phone, _, cloud_dir, mac_dir = world
    # Two API connections per address, but the relay holds three sockets from it.
    monkeypatch.setattr(service_module, "CONNECTIONS_PER_PEER", 2)
    monkeypatch.setattr(relay_module, "RELAY_PER_ACCOUNT", 3)

    async def body(port, bridge):
        _, reader, writer = await connect(port, cloud_dir, phone)
        await writer.start_tls(trusting(mac_dir), server_hostname="127.0.0.1")
        await ask(reader, writer, "/v2/snapshot")
        # Control link (1) + splice (2): the account's relay budget is full.
        assert service.relay.accounts[mac["account_id"]] == 3
        head, _, extra = await connect(port, cloud_dir, phone)
        assert head.startswith(b"HTTP/1.1 429 ") and b"busy" in head
        extra.close()
        # Sign-in and the API still answer from the same address.
        api_reader, api_writer = await asyncio.open_connection(
            "127.0.0.1", port, ssl=trusting(cloud_dir), server_hostname="127.0.0.1"
        )
        api_writer.write(b"GET /v1/me HTTP/1.1\r\nHost: x\r\n\r\n")
        assert (await api_reader.readline()).startswith(b"HTTP/1.1 401 ")
        api_writer.close()
        writer.close()

    relay_test(world, body)


def test_a_silent_splice_is_closed_but_a_busy_one_is_not(world, monkeypatch):
    service, _, phone, _, cloud_dir, mac_dir = world
    monkeypatch.setattr(relay_module, "SPLICE_IDLE_SECONDS", 0.5)

    async def body(port, bridge):
        _, reader, writer = await connect(port, cloud_dir, phone)
        await writer.start_tls(trusting(mac_dir), server_hostname="127.0.0.1")
        # Traffic every 0.2 s for 1.2 s keeps it open past the idle limit.
        for _ in range(6):
            await ask(reader, writer, "/v2/snapshot")
            await asyncio.sleep(0.2)
        # Then silence: the relay closes it.
        async with asyncio.timeout(2):
            with contextlib.suppress(ConnectionError, ssl.SSLError):
                assert await reader.read() == b""
        assert not service.relay.phones
        writer.close()

    relay_test(world, body)
