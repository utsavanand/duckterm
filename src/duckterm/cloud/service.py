"""HTTP routes of the account service.

Macs sign in with GitHub's device flow and hand the service the token; phones
use the web flow with PKCE, so a one-time code only works in the app that
started it. Either way the service keeps only the GitHub user id and login.

Sign in with Apple: the phone sends the code from Apple's native sheet; a Mac
opens the browser with a PKCE challenge and polls with the verifier until the
browser comes back. The service keeps Apple's stable user id and a refresh
token, only to revoke it when the account is deleted.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import functools
import ipaddress
import json
import re
import secrets
import ssl
import time
from collections import Counter, defaultdict, deque
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

from duckterm.cloud import tickets
from duckterm.cloud.apns import TEXT, APNs
from duckterm.cloud.apple import Apple, AppleError
from duckterm.cloud.github import GitHub, GitHubError
from duckterm.cloud.plans import Plans
from duckterm.cloud.relay import Relay
from duckterm.cloud.store import Store, TooManyDevices
from duckterm.transport.httpio import parse_request_line, read_body, read_headers, write_response

APP_REDIRECT = "ducky://signed-in"
REQUESTS_PER_MINUTE = 120
SIGN_INS_PER_MINUTE = 10
# A Mac polls every 3 s while the owner finishes Apple's page in the browser.
POLLS_PER_MINUTE = 30
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
PUSH_TOKEN = re.compile(r"[0-9a-f]{64,200}")
# Pushes are coalesced on the Mac; this only stops a runaway one.
NOTIFIES_PER_MINUTE = 10
NOTIFY_PHONES = 8
# A sealed push message (base64url) and the opaque per-agent tag that groups it.
SEALED = re.compile(r"[A-Za-z0-9_-]{66,2048}")
THREAD = re.compile(r"[0-9a-f]{16}")
# Pushes run curl, each up to 15 s; their own few threads keep a burst from
# taking the default pool that other blocking calls share.
PUSH_THREADS = 4
BASE64URL = re.compile(r"[A-Za-z0-9_-]{43,128}")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")  # RFC 7636 section 4.1
# The VM terminates TLS itself, so the socket's peer address is the client.
CONNECTIONS = 512
CONNECTIONS_PER_PEER = 16
# Request line, headers and body; the GitHub calls in dispatch get the rest.
HEADER_SECONDS = 5
# Rate windows kept at once. A scan from many addresses is refused past this
# rather than growing memory.
RECENT_KEYS = 20000
REQUEST_SECONDS = 40

# A str payload is a page for the browser; everything else is JSON.
Reply = tuple[int, dict[str, Any] | str, dict[str, str]]
PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "X-Frame-Options": "DENY",
}


def _page(title: str, text: str) -> str:
    return (
        '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<title>{title}</title><body style="font:16px -apple-system,sans-serif;max-width:32em;'
        f'margin:4em auto;padding:0 1em"><h1 style="font-size:20px">{title}</h1><p>{text}</p>'
    )


def client(address: str) -> str:
    """One budget per IPv4 address, and per /64 for IPv6, where one host can
    rotate through its whole /64."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


class Refused(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _name(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 80
        or any(ord(c) < 32 for c in value)
    ):
        raise Refused(400, "invalid_name")
    return value


def _json(body: bytes, fields: set[str]) -> dict[str, Any]:
    try:
        value = json.loads(body)
    except ValueError as exc:
        raise Refused(400, "invalid_request") from exc
    if not isinstance(value, dict) or set(value) != fields:
        raise Refused(400, "invalid_request")
    return value


class AccountService:
    def __init__(
        self,
        store: Store,
        github: GitHub,
        public_url: str,
        apns: APNs | None = None,
        apple: Apple | None = None,
        plans: Plans | None = None,
    ) -> None:
        self.store = store
        self.plans = plans or Plans()
        self.github = github
        self.apns = apns
        self.apple = apple
        self.pushes = concurrent.futures.ThreadPoolExecutor(PUSH_THREADS, "push")
        self.public_url = public_url.rstrip("/")
        self.recent: defaultdict[tuple[str, str], deque[float]] = defaultdict(deque)
        self.open: Counter[str] = Counter()
        self.relay = Relay(store)

    def limited(self, peer: str, bucket: str, limit: int) -> bool:
        now = time.monotonic()
        if (peer, bucket) not in self.recent and len(self.recent) >= RECENT_KEYS:
            for key in [
                key for key, value in self.recent.items() if not value or value[-1] <= now - 60
            ]:
                del self.recent[key]
            if len(self.recent) >= RECENT_KEYS:
                return True
        window = self.recent[(peer, bucket)]
        while window and window[0] <= now - 60:
            window.popleft()
        if len(window) >= limit:
            return True
        window.append(now)
        return False

    async def dispatch(
        self, method: str, target: str, headers: dict[str, str], body: bytes, peer: str
    ) -> Reply:
        parsed = urlsplit(target)
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        path = parsed.path
        try:
            if path == "/v1/session/apple/poll":
                if self.limited(peer, "poll", POLLS_PER_MINUTE):
                    raise Refused(429, "rate_limited")
            elif path.startswith(("/v1/auth/", "/v1/session/")) and self.limited(
                peer, "sign-in", SIGN_INS_PER_MINUTE
            ):
                raise Refused(429, "rate_limited")
            if (method, path) == ("GET", "/v1/auth/github/start"):
                return self.start(query)
            if (method, path) == ("GET", "/v1/auth/github/callback"):
                return await self.callback(query)
            if (method, path) == ("POST", "/v1/session/redeem"):
                request = _json(body, {"code", "verifier", "name"})
                if not VERIFIER.fullmatch(str(request["verifier"])):
                    raise Refused(400, "invalid_verifier")
                account = self.store.redeem_sign_in(str(request["code"]), str(request["verifier"]))
                if account is None:
                    raise Refused(403, "sign_in_expired")
                return self.signed_in(account, "phone", _name(request["name"]))
            if (method, path) == ("POST", "/v1/session/github"):
                request = _json(body, {"github_token", "name"})
                name = _name(request["name"])
                token = request["github_token"]
                if not isinstance(token, str) or not 0 < len(token) <= 256:
                    raise Refused(400, "invalid_request")
                try:
                    user = await asyncio.to_thread(self.github.user, token)
                finally:
                    await asyncio.to_thread(self.github.revoke, token)
                return self.signed_in(self.store.account(user.id, user.login), "mac", name)
            if path.startswith(("/v1/auth/apple/", "/v1/session/apple")):
                return await self.apple_route(method, path, query, body)
            if (method, path) == ("POST", "/v1/notify"):
                return await self.notify(headers, body)
            if (method, path) == ("DELETE", "/v1/account"):
                return await self.delete_account(headers)
            return self.authenticated(method, path, headers, body)
        except Refused as exc:
            return exc.status, {"error": exc.reason}, {}
        except GitHubError:
            return 502, {"error": "github_unavailable"}, {}
        except AppleError:
            return 502, {"error": "apple_unavailable"}, {}
        except TooManyDevices:
            return 409, {"error": "too_many_devices"}, {}
        except ValueError:
            # Fixed text: exception messages never reach the client.
            return 400, {"error": "invalid_request"}, {}

    def start(self, query: dict[str, str]) -> Reply:
        challenge = query.get("challenge", "")
        if not BASE64URL.fullmatch(challenge) or len(challenge) != 43:
            raise Refused(400, "invalid_challenge")
        state = secrets.token_urlsafe(32)
        if not self.store.start_sign_in(state, challenge):
            raise Refused(409, "challenge_in_use")
        redirect = self.github.authorize_url(self.public_url + "/v1/auth/github/callback", state)
        return 302, {}, {"Location": redirect}

    async def callback(self, query: dict[str, str]) -> Reply:
        def back(**fields: str) -> Reply:
            return 302, {}, {"Location": APP_REDIRECT + "?" + urlencode(fields)}

        code, state = query.get("code", ""), query.get("state", "")
        if not code or not state:
            return back(error="cancelled")
        # A dead state never reaches GitHub, so it creates no account.
        if not self.store.sign_in_open(state):
            return back(error="expired")
        redirect_uri = self.public_url + "/v1/auth/github/callback"
        try:
            token = await asyncio.to_thread(self.github.exchange, code, redirect_uri)
            try:
                user = await asyncio.to_thread(self.github.user, token)
            finally:
                await asyncio.to_thread(self.github.revoke, token)
        except GitHubError:
            # The browser lands back in the app, never on a bare JSON error.
            return back(error="github_unavailable")
        one_time = self.store.finish_sign_in(state, self.store.account(user.id, user.login))
        return back(code=one_time) if one_time else back(error="expired")

    async def apple_route(
        self, method: str, path: str, query: dict[str, str], body: bytes
    ) -> Reply:
        apple = self.apple
        if apple is None:
            raise Refused(503, "apple_unavailable")
        redirect_uri = self.public_url + "/v1/auth/apple/callback"
        if (method, path) == ("POST", "/v1/session/apple"):
            # The phone: a code from Apple's native sheet, issued to the app's bundle id.
            request = _json(body, {"code", "name"})
            name, code = _name(request["name"]), request["code"]
            if not isinstance(code, str) or not 0 < len(code) <= 512:
                raise Refused(400, "invalid_request")
            user = await asyncio.to_thread(apple.redeem, code, apple.bundle_id)
            account = self.store.apple_account(user.sub, apple.bundle_id, user.refresh_token)
            return self.signed_in(account, "phone", name)
        if (method, path) == ("GET", "/v1/auth/apple/start"):
            # A Mac opened this in the browser; it keeps the verifier and polls with it.
            challenge = query.get("challenge", "")
            if not BASE64URL.fullmatch(challenge) or len(challenge) != 43:
                raise Refused(400, "invalid_challenge")
            state = secrets.token_urlsafe(32)
            if not self.store.start_sign_in(state, challenge):
                raise Refused(409, "challenge_in_use")
            return 302, {}, {"Location": apple.authorize_url(redirect_uri, state)}
        if (method, path) == ("GET", "/v1/auth/apple/callback"):
            code, state = query.get("code", ""), query.get("state", "")
            failed = _page("Sign-in didn’t finish", "Go back to DuckTerm and try again.")
            # A dead state never reaches Apple, so it creates no account.
            if not code or not state or len(code) > 512 or not self.store.sign_in_open(state):
                return 200, failed, PAGE_HEADERS
            try:
                user = await asyncio.to_thread(apple.redeem, code, apple.services_id, redirect_uri)
            except AppleError:
                return 200, failed, PAGE_HEADERS
            account = self.store.apple_account(user.sub, apple.services_id, user.refresh_token)
            if self.store.finish_sign_in(state, account) is None:
                return 200, failed, PAGE_HEADERS
            done = _page("Signed in", "Go back to DuckTerm. You can close this tab.")
            return 200, done, PAGE_HEADERS
        if (method, path) == ("POST", "/v1/session/apple/poll"):
            request = _json(body, {"verifier", "name"})
            if not VERIFIER.fullmatch(str(request["verifier"])):
                raise Refused(400, "invalid_verifier")
            name = _name(request["name"])
            finished = self.store.poll_sign_in(str(request["verifier"]))
            if finished is None:
                return 202, {"pending": True}, {}
            return self.signed_in(finished, "mac", name)
        raise Refused(404, "not_found")

    async def delete_account(self, headers: dict[str, str]) -> Reply:
        """App Review's in-app deletion: the account, its devices and push tokens, and
        Apple's grant to this app, so the next Sign in with Apple starts fresh."""
        account = self.device(headers)["account_id"]
        devices = {row["id"] for row in self.store.devices(account)}
        apple_tokens = self.store.apple_tokens(account)
        self.store.remove_account(account)
        self.relay.drop(devices)
        if self.apple is not None:
            # The account is gone either way; an unrevoked grant only means Apple
            # lists DuckTerm under the user's Apple ID until they remove it there.
            await asyncio.gather(
                *(asyncio.to_thread(self.apple.revoke, *token) for token in apple_tokens)
            )
        return 200, {"removed": True}, {}

    def signed_in(self, account: str, kind: str, name: str) -> Reply:
        device, token = self.store.add_device(account, kind, name)
        login = self.store.login(account)
        return (
            200,
            {"account_id": account, "login": login, "device_id": device, "session_token": token},
            {},
        )

    def device(self, headers: dict[str, str]) -> dict[str, Any]:
        authorization = headers.get("authorization", "")
        device = (
            self.store.authenticate(authorization.removeprefix("Bearer "))
            if authorization.startswith("Bearer ")
            else None
        )
        if device is None:
            raise Refused(401, "signed_out")
        return device

    async def notify(self, headers: dict[str, str], body: bytes) -> Reply:
        """A Mac asks for a push to the phones it has allowed. The kind picks fixed words;
        anything about the agent is sealed per phone, and this service only forwards it."""
        device = self.device(headers)
        if device["kind"] != "mac":
            raise Refused(403, "mac_only")
        try:
            request = _json(body, {"phones", "kind", "messages"})
        except Refused:
            request = {**_json(body, {"phones", "kind"}), "messages": {}}
        phones, kind, messages = request["phones"], request["kind"], request["messages"]
        if (
            kind not in TEXT
            or not isinstance(phones, list)
            or not 0 < len(phones) <= NOTIFY_PHONES
            or not all(isinstance(phone, str) and HEX32.fullmatch(phone) for phone in phones)
        ):
            raise Refused(400, "invalid_request")
        # Its own error: a Mac drops to the fixed words only for a service that
        # doesn't know sealed messages (invalid_request), never for a bad one.
        if (
            not isinstance(messages, dict)
            or not set(messages) <= set(phones)
            or not all(
                isinstance(message, dict)
                and set(message) == {"sealed", "thread"}
                and isinstance(message["sealed"], str)
                and SEALED.fullmatch(message["sealed"])
                and isinstance(message["thread"], str)
                and THREAD.fullmatch(message["thread"])
                for message in messages.values()
            )
        ):
            raise Refused(400, "invalid_messages")
        if self.apns is None:
            raise Refused(503, "push_unavailable")
        if self.limited(device["id"], "notify", NOTIFIES_PER_MINUTE):
            raise Refused(429, "rate_limited")
        rows = self.store.push_tokens(device["account_id"], phones)
        # Side by side, so a few phones still fit well inside REQUEST_SECONDS.
        loop = asyncio.get_running_loop()
        outcomes = await asyncio.gather(
            *(
                loop.run_in_executor(
                    self.pushes,
                    self.apns.send,
                    row["token"],
                    row["environment"],
                    kind,
                    messages.get(row["device_id"]),
                )
                for row in rows
            )
        )
        for row, outcome in zip(rows, outcomes, strict=True):
            if outcome == "gone":
                self.store.forget_push_token(row["device_id"], row["token"])
        return 200, {"sent": outcomes.count("sent")}, {}

    def authenticated(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        device = self.device(headers)
        account = device["account_id"]
        if (method, path) == ("GET", "/v1/me"):
            return (
                200,
                {
                    "account_id": account,
                    "login": device["login"],
                    "device": {key: device[key] for key in ("id", "kind", "name")},
                    "plan": self.plans.current(self.store.plan(account), int(time.time())),
                },
                {},
            )
        if (method, path) == ("PUT", "/v1/mac"):
            if device["kind"] != "mac":
                raise Refused(403, "mac_only")
            request = _json(body, {"host_id", "certificate_sha256", "tls_name", "url", "name"})
            url = urlsplit(str(request["url"]))
            if (
                not HEX32.fullmatch(str(request["host_id"]))
                or not HEX64.fullmatch(str(request["certificate_sha256"]))
                or not (
                    request["tls_name"] is None
                    or (isinstance(request["tls_name"], str) and len(request["tls_name"]) <= 253)
                )
                or url.scheme != "https"
                or not url.hostname
                or len(str(request["url"])) > 256
            ):
                raise Refused(400, "invalid_mac")
            self.store.db.execute(
                "UPDATE devices SET name = ? WHERE id = ?", (_name(request["name"]), device["id"])
            )
            secret = self.store.register_mac(device["id"], request)
            return 200, {"ticket_secret": base64.urlsafe_b64encode(secret).decode()}, {}
        if (method, path) == ("PUT", "/v1/push"):
            if device["kind"] != "phone":
                raise Refused(403, "phone_only")
            request = _json(body, {"token", "environment"})
            if not PUSH_TOKEN.fullmatch(str(request["token"])) or request["environment"] not in {
                "development",
                "production",
            }:
                raise Refused(400, "invalid_push_token")
            self.store.set_push_token(device["id"], request["token"], request["environment"])
            return 200, {"registered": True}, {}
        if (method, path) == ("GET", "/v1/macs"):
            return 200, {"macs": self.store.macs(account)}, {}
        if (method, path) == ("POST", "/v1/tickets"):
            if device["kind"] != "phone":
                raise Refused(403, "phone_only")
            host_id = str(_json(body, {"host_id"})["host_id"])
            signing = self.store.ticket_secret(account, host_id)
            if signing is None:
                raise Refused(404, "mac_not_on_account")
            claims = {
                "account_id": account,
                "login": device["login"],
                "phone_id": device["id"],
                "phone_name": device["name"],
                "host_id": host_id,
            }
            return 200, {"ticket": tickets.mint(signing, claims)}, {}
        if (method, path) == ("GET", "/v1/devices"):
            return 200, {"devices": self.store.devices(account)}, {}
        if method == "DELETE" and path.startswith("/v1/devices/"):
            removed = path.removeprefix("/v1/devices/")
            if not self.store.remove_device(account, removed):
                raise Refused(404, "no_such_device")
            self.relay.drop({removed})
            return 200, {"removed": True}, {}
        if (method, path) == ("POST", "/v1/session/sign-out"):
            self.store.remove_device(account, device["id"])
            self.relay.drop({device["id"]})
            return 200, {"removed": True}, {}
        raise Refused(404, "not_found")

    def release(self, address: str) -> None:
        self.open[address] -= 1
        if not self.open[address]:
            del self.open[address]

    async def handle(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        peer = writer.get_extra_info("peername")
        address = client(peer[0]) if peer else "-"
        # Counted when accepted, so connections that never finish their headers
        # still spend the address's budget, and so do ones over its own cap. A full
        # server is checked first: it adds nothing to the rate table.
        if (
            sum(self.open.values()) >= CONNECTIONS
            or self.limited(address, "all", REQUESTS_PER_MINUTE)
            or self.open[address] >= CONNECTIONS_PER_PEER
        ):
            writer.close()
            return
        self.open[address] += 1
        counted = True
        try:
            async with asyncio.timeout(HEADER_SECONDS):
                # The handshake runs here, after the caps and inside the header
                # budget: a socket that never sends a ClientHello is still counted.
                if tls is not None:
                    await writer.start_tls(tls)
                method, target = parse_request_line(await reader.readline())
                if not (target.startswith("/") or method == "CONNECT") or len(target) > 4096:
                    raise ValueError("Invalid target")
                headers = await read_headers(reader)
                relayed = method == "CONNECT" or target.startswith("/v1/relay/")
                body = b"" if relayed else await read_body(reader, headers, max_bytes=8192)
            if relayed:
                # Long-lived, so it leaves the API's caps (which guard sign-in) for the
                # relay's own budget, which it joins once authenticated.
                self.release(address)
                counted = False
                await self.relay.serve(method, target, headers, reader, writer)
                return
            async with asyncio.timeout(REQUEST_SECONDS):
                status, payload, extra = await self.dispatch(method, target, headers, body, address)
                page = isinstance(payload, str)
                await write_response(
                    writer,
                    status,
                    payload if isinstance(payload, str) else json.dumps(payload),
                    {"Cache-Control": "no-store", **extra},
                    "text/html; charset=utf-8" if page else "application/json",
                )
        except (TimeoutError, ValueError, asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if counted:
                self.release(address)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()


async def serve(
    service: AccountService,
    host: str,
    port: int,
    context: ssl.SSLContext | None = None,
) -> asyncio.Server:
    # Plain TCP accept: asyncio's own TLS handshake would run before handle() and
    # its caps, with a 60 s default timeout.
    return await asyncio.start_server(
        functools.partial(service.handle, tls=context), host, port, limit=16384
    )
