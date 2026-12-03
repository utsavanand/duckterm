"""Disposable account service, Mac and relay for Ducky's joined sign-in journey.

Runs the real account service (TLS on 127.0.0.1:<port>, named localhost), a real
Ducky bridge with its relay link, and the Mac app's own `duckterm ducky claim`
command. Only two things are replaced: GitHub and Apple sign-in (a provider
that approves at once), and Touch ID (a software P-256 key bound as this Mac's
approval key). The Mac advertises a closed port, so the iPhone reaches it
only through the relay.

    python tests/fixtures/ducky_journey.py <port> <directory>

writes <directory>/ca.pem for the simulator to trust, then prints a loopback
control URL. scripts/ducky_journey.sh runs it with the simulator UI test.
"""

import asyncio
import base64
import json
import os
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from tests.fixtures.ducky_bridge import ordinary_fixture_view

from duckterm.cloud.apple import AppleError, AppleUser
from duckterm.cloud.github import GitHubError, GitHubUser
from duckterm.cloud.service import AccountService, serve
from duckterm.cloud.store import Store
from duckterm.editions import LITE, EditionConfig
from duckterm.helpers.private_files import private_write
from duckterm.mobile import account
from duckterm.mobile.bridge import start
from duckterm.mobile.cli import configure
from duckterm.mobile.relay import Connector
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

BUNDLE_ID = "com.rubberduckhq.ducky"
SERVICES_ID = "com.rubberduckhq.ducky.signin"
MAC_NAME = "Journey Mac"
# ducky_bridge.ordinary_fixture_view shows this one test:true session to the phone.
AGENT = "test-agent"
SCOPES = ["conversation:read", "status:read"]


class FakeGitHub:
    """Approves at once: the authorize page sends the browser straight back with a code."""

    user_record = GitHubUser(424242, "journey-octo")

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}
        self.tokens: set[str] = set()

    def token(self) -> str:
        token = "gho_" + secrets.token_hex(16)
        self.tokens.add(token)
        return token

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        code = secrets.token_hex(10)
        self.codes[code] = self.token()
        return redirect_uri + "?" + urllib.parse.urlencode({"code": code, "state": state})

    def exchange(self, code: str, redirect_uri: str) -> str:
        if code not in self.codes:
            raise GitHubError("bad code")
        return self.codes.pop(code)

    def user(self, token: str) -> GitHubUser:
        if token not in self.tokens:
            raise GitHubError("not this app's token")
        return self.user_record

    def revoke(self, token: str) -> None:
        self.tokens.discard(token)


class FakeApple:
    """One Apple user; each code is single use and bound to the client it was issued to."""

    bundle_id, services_id = BUNDLE_ID, SERVICES_ID
    sub = "001234.journey"

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}
        self.revoked: list[str] = []

    def code(self, client_id: str) -> str:
        code = "c" + secrets.token_hex(16)
        self.codes[code] = client_id
        return code

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        query = {"code": self.code(self.services_id), "state": state}
        return redirect_uri + "?" + urllib.parse.urlencode(query)

    def redeem(self, code: str, client_id: str, redirect_uri: str | None = None) -> AppleUser:
        if self.codes.pop(code, None) != client_id:
            raise AppleError("bad code")
        return AppleUser(self.sub, "refresh-" + secrets.token_hex(8))

    def revoke(self, client_id: str, token: str) -> bool:
        self.revoked.append(client_id)
        return True


def certificates(directory: Path) -> None:
    """A test CA and a localhost certificate it signed."""

    def openssl(*args: str) -> None:
        subprocess.run(["/usr/bin/openssl", *args], check=True, capture_output=True)

    ca, key = directory / "ca.pem", directory / "ca-key.pem"
    openssl(
        *("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1"),
        *("-pkeyopt", "ec_param_enc:named_curve"),
        *("-sha256", "-nodes", "-days", "2", "-subj", "/CN=Ducky journey test CA"),
        *(
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign",
        ),
        *("-addext", "subjectKeyIdentifier=hash", "-addext", "authorityKeyIdentifier=keyid:always"),
        *("-keyout", str(key), "-out", str(ca)),
    )
    openssl(
        "ecparam",
        "-name",
        "prime256v1",
        "-param_enc",
        "named_curve",
        "-genkey",
        "-noout",
        "-out",
        str(directory / "tls-key.pem"),
    )
    openssl(
        *("req", "-new", "-key", str(directory / "tls-key.pem"), "-subj", "/CN=localhost"),
        *("-out", str(directory / "tls.csr")),
    )
    (directory / "tls.ext").write_text(
        "subjectAltName=DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"
        # Python 3.13 verifies strictly and refuses a certificate without key identifiers.
        "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n"
    )
    openssl(
        *("x509", "-req", "-in", str(directory / "tls.csr"), "-CA", str(ca), "-CAkey", str(key)),
        *("-sha256", "-CAcreateserial", "-days", "2", "-extfile", str(directory / "tls.ext")),
        *("-out", str(directory / "tls.pem")),
    )


def bind_approval_key(home: Path, directory: Path) -> Path:
    """Stands in for the Mac app's Secure Enclave key: the same file, a software key."""
    private = directory / "approval-private.pem"
    subprocess.run(
        [
            "/usr/bin/openssl",
            "ecparam",
            "-name",
            "prime256v1",
            "-param_enc",
            "named_curve",
            "-genkey",
            "-noout",
        ]
        + ["-out", str(private)],
        check=True,
        capture_output=True,
    )
    public = subprocess.run(
        ["/usr/bin/openssl", "ec", "-in", str(private), "-pubout"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    private_write(home / "approval-key.pem", public)
    return private


def touch_id(private: Path, payload: str) -> str:
    signature = subprocess.run(
        ["/usr/bin/openssl", "dgst", "-sha256", "-sign", str(private)],
        input=payload.encode(),
        check=True,
        capture_output=True,
    ).stdout
    return base64.b64encode(signature).decode()


def mac_command(home: Path, *args: str) -> subprocess.Popen[str]:
    """The command the Mac app runs for its account window, in this test's home."""
    environ = {key: value for key, value in os.environ.items() if not key.startswith("DUCKTERM")}
    environ["DUCKTERM_HOME"] = str(home)
    return subprocess.Popen(
        [sys.executable, "-c", "import sys; from duckterm.cli import main; sys.exit(main())"]
        + ["ducky", *args, "--json"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=environ,
    )


def waiting_claims(home: Path) -> dict[str, Any]:
    """The first frame the Mac's account window shows."""
    process = mac_command(home, "claims")
    assert process.stdout is not None and process.stdin is not None
    frame = json.loads(process.stdout.readline())
    process.stdin.write(json.dumps({"action": "cancel"}) + "\n")
    process.stdin.close()
    process.wait(10)
    return frame


def allow(home: Path, private: Path, device_id: str) -> dict[str, Any]:
    """Allow one phone the way the Mac app does: sign the window's challenge, send it."""
    process = mac_command(home, "claim", device_id)
    assert process.stdout is not None and process.stdin is not None
    frame = json.loads(process.stdout.readline())
    if frame.get("state") != "pending":
        process.wait(10)
        return frame
    payload = frame["device"]["challenge"] + "\ncapabilities=" + ",".join(sorted(SCOPES))
    command = {
        "action": "approve",
        "device_id": device_id,
        "capabilities": SCOPES,
        "signature": touch_id(private, payload),
    }
    process.stdin.write(json.dumps(command) + "\n")
    process.stdin.flush()
    answer = json.loads(process.stdout.readline())
    process.stdin.close()
    process.wait(10)
    return answer


async def run(port: int, directory: Path) -> None:
    home = directory / "home"
    home.mkdir(mode=0o700)
    os.environ["DUCKTERM_HOME"] = str(home)
    certificates(directory)
    # The Mac's calls to the account service and its relay link trust the test CA.
    os.environ["SSL_CERT_FILE"] = str(directory / "ca.pem")
    cloud_url = f"https://localhost:{port}"
    os.environ["DUCKY_CLOUD_URL"] = cloud_url
    private_write(home / "flags.json", json.dumps({"enabled": ["ducky_remote"]}))
    private = bind_approval_key(home, directory)

    github, apple = FakeGitHub(), FakeApple()
    store = Store(directory / "accounts.sqlite")
    service = AccountService(store, github, cloud_url, None, apple)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / "tls.pem", directory / "tls-key.pem")
    cloud = await serve(service, "127.0.0.1", port, context)

    configure(home, "127.0.0.1", 4430)
    config_file = home / "ducky-bridge.json"
    config = json.loads(config_file.read_text())
    config["port"] = 0
    private_write(config_file, json.dumps(config))
    history = HistoryStore(home / "state.sqlite", edition=LITE)
    server = Server(
        history=history, edition=EditionConfig("lite", LITE.features | {"ducky_remote"})
    )
    now = int(time.time() * 1000)
    history.record(
        {
            "_id": "journey-start",
            "_ts": now,
            "event_type": "SessionStart",
            "session_key": AGENT,
            "runtime": "claude-code",
            "test": True,
        }
    )
    history.set_meta(AGENT, name=AGENT, group="Journey")
    history.set_state(AGENT, "waiting", now=now)
    ordinary_fixture_view(history)
    bridge = await start(server, directory=home)
    assert bridge is not None
    # The relay hands connections to the bridge directly; the LAN address it
    # publishes is a port nothing listens on, so the phone can't bypass the relay.
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    config["port"] = closed.getsockname()[1]
    closed.close()
    private_write(config_file, json.dumps(config))
    connector = Connector(bridge, home)
    linked = asyncio.create_task(connector.run())

    def mac_sign_in(provider: str) -> str:
        if provider == "github":

            def call(method: str, url: str, body: Any, headers: dict[str, str]) -> Any:
                if url == "https://github.com/login/device/code":
                    return {
                        "device_code": "journey",
                        "user_code": "JRNY-0001",
                        "verification_uri": "https://github.com/login/device",
                    }
                if url == "https://github.com/login/oauth/access_token":
                    return {"access_token": github.token()}
                return account.fetch(method, url, body, headers)

            signed_in = account.sign_in(
                home, MAC_NAME, say=lambda *_: None, call=call, sleep=lambda _: None
            )
        else:

            def browser(url: str) -> None:
                # The browser follows Apple's page back to the service's callback.
                with urllib.request.urlopen(url, timeout=10) as page:
                    if b"Signed in" not in page.read():
                        raise RuntimeError("Apple sign-in page did not finish")

            signed_in = account.sign_in_apple(
                home, MAC_NAME, say=browser, sleep=lambda _: time.sleep(0.2)
            )
        return str(signed_in.get("login") or account.load(home)["login"])

    def state() -> dict[str, Any]:
        rows = store.db.execute("SELECT COUNT(*) FROM accounts").fetchone()
        return {
            "accounts": rows[0],
            "apple_revoked": sorted(apple.revoked),
            "mac": waiting_claims(home),
            "relay_links": len(service.relay.links),
        }

    stopped = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stopped.set)

    async def control(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status, result = 200, ""
        try:
            request = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
            target = urllib.parse.urlsplit(request.split(b" ")[1].decode("ascii"))
            query = dict(urllib.parse.parse_qsl(target.query))
            if target.path == "/mac/signin":
                result = await asyncio.to_thread(mac_sign_in, query["provider"])
            elif target.path == "/apple/code":
                # What Apple's sheet would hand the iPhone app.
                result = apple.code(apple.bundle_id)
            elif target.path == "/state":
                result = json.dumps(await asyncio.to_thread(state))
            elif target.path == "/mac/allow":
                # The owner compares the code on both screens, then allows with Touch ID.
                frame = await asyncio.to_thread(waiting_claims, home)
                match = [d for d in frame["devices"] if d["code"] == query["code"]]
                if len(match) != 1:
                    status, result = 409, json.dumps(frame)
                else:
                    answer = await asyncio.to_thread(allow, home, private, match[0]["id"])
                    result = json.dumps(answer)
                    if answer.get("state") != "approved":
                        status = 409
            elif target.path == "/quit":
                stopped.set()
            else:
                status, result = 404, "unknown fixture command"
        except Exception as exc:  # noqa: BLE001 - the UI test reads the failure
            status, result = 500, f"{type(exc).__name__}: {exc}"
        body = result.encode()
        writer.write(
            f"HTTP/1.1 {status} X\r\nCache-Control: no-store\r\nConnection: close\r\n".encode()
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    listener = await asyncio.start_server(control, "127.0.0.1", 0, limit=8192)
    print(f"http://127.0.0.1:{listener.sockets[0].getsockname()[1]}", flush=True)
    try:
        await stopped.wait()
    finally:
        listener.close()
        linked.cancel()
        await connector.close()
        await bridge.close()
        cloud.close()
        history.purge_test_sessions()
        history.close()
        store.close()


if __name__ == "__main__":
    asyncio.run(run(int(sys.argv[1]), Path(sys.argv[2])))
