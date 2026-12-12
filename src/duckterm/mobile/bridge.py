"""An opt-in TLS listener with its own credentials and explicitly scoped conversation APIs."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import os
import re
import secrets
import ssl
import stat
import time
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from duckterm.core.session_api import APIError
from duckterm.helpers import instance
from duckterm.helpers.private_files import private_read
from duckterm.mobile import account, home
from duckterm.mobile.analysis import Analysis, AnalysisError
from duckterm.mobile.conversation import (
    ConversationNotFound,
    ConversationUnavailable,
    conversation_available,
    read_conversation,
)
from duckterm.mobile.grants import ClaimGone, Denied, Grants
from duckterm.mobile.message_store import MessageError
from duckterm.mobile.messages import Messages, local_command, validate_text
from duckterm.mobile.push import valid_notify
from duckterm.mobile.sealed import decode_key
from duckterm.mobile.snapshot import snapshot
from duckterm.transport.httpio import parse_request_line, read_body, read_headers, write_response

if TYPE_CHECKING:
    from duckterm.server import Server


LOG_LIMIT = 256 * 1024
ACCOUNT_CLAIMS_PER_PEER = 10
# A phone keeps one connection open instead of a TLS handshake per request.
# Only successful requests that ask for keep-alive keep it, so unauthenticated
# clients still get one request per connection; idle or long-reused ones close.
IDLE_SECONDS = 20
REQUESTS_PER_CONNECTION = 100
# /v2/events answers as soon as anything changes, or after this long. The pause
# after the first event folds a busy agent's burst of hook events into one
# refresh, so a phone reads the snapshot at most about once a second.
EVENTS_WAIT_SECONDS = 25
EVENTS_COALESCE_SECONDS = 1.0
# A phone keeps one /v2/events request open; two covers a retry overlapping it.
EVENTS_PER_DEVICE = 2
CONNECTIONS = 32
# Before authentication a client gets this long for its request line, headers and body.
HEADER_SECONDS = 5
HEX32 = re.compile(r"[0-9a-f]{32}")
HEX64 = re.compile(r"[0-9a-f]{64}")
CONNECTIONS_PER_PEER = 8
# Revocation runs in the CLI's process, so open connections notice it by polling.
REVOCATION_CHECK_SECONDS = 2.0
# Request lines are unauthenticated text: only these fixed labels reach the log,
# anything else is "unknown" (path) or "?" (method).
LOGGED_ROUTES = frozenset(
    {
        "/v1/pair",
        "/v1/pair/account",
        "/v1/pair/account/reveal",
        "/v1/pair/status",
        "/v1/snapshot",
        "/v2/snapshot",
        "/v2/conversation",
        "/v2/events",
        "/v2/messages",
        "/v2/analysis/context",
        "/v2/analysis/questions",
        "/v2/push-key",
        "/v2/home",
        "/v2/oracle-chat",
        "/v2/oracle-chat/clear",
    }
)


def _open_log(path: Path) -> int | None:
    # Same stance as private_read: no symlinks, never block on a FIFO, only a
    # regular single-link file this user owns, and owner-only permissions.
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            os.close(fd)
            return None
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd


def record(directory: Path, line: str) -> None:
    """Append one request line to a private log of at most LOG_LIMIT bytes.

    The log exists to diagnose phone disconnects.
    """
    data = (line + "\n").encode()
    path = directory / "ducky-bridge.log"
    with contextlib.suppress(OSError):
        fd = _open_log(path)
        if fd is None:
            return
        try:
            info = os.fstat(fd)
            if info.st_size + len(data) > LOG_LIMIT:
                # Rotate only the file just validated, never something swapped in at that name.
                current = os.lstat(path)
                if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                    return
                os.replace(path, directory / "ducky-bridge.log.1")
                os.close(fd)
                fd = None
                fd = _open_log(path)
                if fd is None:
                    return
            os.write(fd, data)
        finally:
            if fd is not None:
                os.close(fd)


def _chat_entry(entry: dict[str, Any], index: int, *, readable: bool) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": str(entry.get("key") or f"at-{entry.get('at')}-{index}"),
        "q": str(entry.get("q") or ""),
        "a": str(entry.get("a") or ""),
        "at": int(entry.get("at") or 0),
    }
    if entry.get("to"):
        result["to"] = str(entry["to"])
        if not readable:
            # A message to an agent is conversation content: who it went to, not what it said.
            result["q"] = "@" + result["to"]
            result["a"] = None
    reply = entry.get("reply")
    if isinstance(reply, dict):
        result["reply"] = {
            "status": str(reply.get("status") or ""),
            "answer": str(reply["answer"]) if readable and reply.get("answer") else None,
        }
    return result


def _spent(window: deque[float], limit: int) -> bool:
    """Count one attempt in a one-minute window; True when the window was already full."""
    now = time.monotonic()
    while window and window[0] < now - 60:
        window.popleft()
    if len(window) >= limit:
        return True
    window.append(now)
    return False


class Bridge:
    def __init__(
        self,
        server: Server,
        directory: Path,
        messages: Messages | None = None,
        analysis: Analysis | None = None,
    ) -> None:
        self.server = server
        self.directory = directory
        self.grants = Grants(directory)
        self.messages = messages or Messages(server, directory)
        self.owns_messages = messages is None
        self.analysis = analysis or Analysis(server, directory)
        self.owns_analysis = analysis is None
        self.listener: asyncio.Server | None = None
        # The listener's TLS identity, which relayed phones are served with too.
        self.context: ssl.SSLContext | None = None
        self.connections: set[asyncio.StreamWriter] = set()
        self.handlers: set[asyncio.Task[None]] = set()
        self.peers: Counter[str] = Counter()
        self.waiting: Counter[str] = Counter()
        # Authenticated device per connection, so revoking a phone closes its sockets.
        self.owners: dict[asyncio.StreamWriter, tuple[str, asyncio.Task[None] | None]] = {}
        self.watcher: asyncio.Task[None] | None = None
        self.claims: deque[float] = deque()
        # Account claims spend their own budgets: every attempt counts per address,
        # and only verified tickets count against the Mac-wide one.
        self.account_claims: deque[float] = deque()
        self.account_claims_by_peer: defaultdict[str, deque[float]] = defaultdict(deque)
        self.initial_cursor = secrets.token_hex(16)

    async def dispatch(
        self,
        method: str,
        target: str,
        headers: dict[str, str],
        body: bytes,
        writer: asyncio.StreamWriter | None = None,
        *,
        peer: str = "-",
    ) -> tuple[int, dict[str, Any]]:
        # Never accept browser-origin requests, owner tokens, session grants,
        # arbitrary forwarding paths, or unscoped desktop operations.
        if "origin" in headers or "referer" in headers:
            return 403, {"error": "Browser access is unavailable"}
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or parsed.fragment:
            return 400, {"error": "Invalid request target"}
        if not (self.directory / "ducky-bridge.json").is_file():
            return 503, {"error": "Ducky access is disabled"}
        try:
            if method == "POST" and target == "/v1/pair/account":
                if not self.server.edition.includes("ducky_remote"):
                    return 404, {"error": "Endpoint unavailable"}
                if len(self.account_claims_by_peer) > 1000:
                    for key in [k for k, v in self.account_claims_by_peer.items() if not v]:
                        del self.account_claims_by_peer[key]
                if _spent(self.account_claims_by_peer[peer], ACCOUNT_CLAIMS_PER_PEER):
                    return 429, {"error": "Too many pairing attempts; try again shortly"}
                request = json.loads(body)
                if (
                    not isinstance(request, dict)
                    or set(request) - {"retry"} != {"ticket", "token", "commit"}
                    or request.get("retry", True) is not True
                    or not all(
                        isinstance(request[key], str) for key in ("ticket", "token", "commit")
                    )
                    or not HEX64.fullmatch(request["commit"])
                ):
                    raise ValueError("Expected account ticket, device credential and commitment")
                claims = await asyncio.to_thread(self.verify_ticket, request["ticket"])
                if _spent(self.account_claims, 20):
                    return 429, {"error": "Too many pairing attempts; try again shortly"}
                return 202, await asyncio.to_thread(
                    functools.partial(
                        self.grants.claim_account,
                        request["token"],
                        claims,
                        request["commit"],
                        retry="retry" in request,
                    )
                )
            if method == "POST" and target == "/v1/pair/account/reveal":
                if not self.server.edition.includes("ducky_remote"):
                    return 404, {"error": "Endpoint unavailable"}
                if _spent(self.account_claims_by_peer[peer], ACCOUNT_CLAIMS_PER_PEER):
                    return 429, {"error": "Too many pairing attempts; try again shortly"}
                request = json.loads(body)
                if (
                    not isinstance(request, dict)
                    or set(request) != {"token", "nonce"}
                    or not all(isinstance(value, str) for value in request.values())
                    or not HEX32.fullmatch(request["nonce"])
                ):
                    raise ValueError("Expected device credential and nonce")
                await asyncio.to_thread(self.reveal_account, request["token"], request["nonce"])
                return 200, {"status": "pending"}
            if method == "POST" and target == "/v1/pair":
                if _spent(self.claims, 20):
                    return 429, {"error": "Too many pairing attempts; try again shortly"}
                request = json.loads(body)
                if (
                    not isinstance(request, dict)
                    or set(request) != {"invite", "token", "name"}
                    or not all(isinstance(value, str) for value in request.values())
                ):
                    raise ValueError("Expected invitation, device credential and name")
                result = await asyncio.to_thread(
                    self.grants.claim, request["invite"], request["token"], request["name"]
                )
                return 202, result
            reads = {
                "/v1/snapshot",
                "/v1/pair/status",
                "/v2/snapshot",
                "/v2/conversation",
                "/v2/events",
                "/v2/messages",
                "/v2/analysis/questions",
                "/v2/home",
                "/v2/oracle-chat",
            }
            if not (
                (method == "GET" and parsed.path in reads)
                or (
                    method == "POST"
                    and target
                    in {
                        "/v2/messages",
                        "/v2/analysis/context",
                        "/v2/analysis/questions",
                        "/v2/push-key",
                        "/v2/oracle-chat",
                        "/v2/oracle-chat/clear",
                    }
                )
            ):
                return 404, {"error": "Endpoint unavailable"}
            authorization = headers.get("authorization", "")
            if not authorization.startswith("Ducky "):
                raise Denied("Ducky device credential required")
            device = await asyncio.to_thread(
                self.grants.authenticate,
                authorization.removeprefix("Ducky "),
                pending=parsed.path == "/v1/pair/status",
            )
            if writer is not None and device["status"] == "active":
                self.owners[writer] = (device["id"], asyncio.current_task())
                if self.watcher is None or self.watcher.done():
                    self.watcher = asyncio.create_task(self.watch_revocations())
            if parsed.path == "/v1/pair/status":
                if parsed.query:
                    raise ValueError("Unexpected query")
                return 200, device
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
            if any(len(values) != 1 for values in query.values()):
                raise ValueError("Duplicate query")
            if parsed.path == "/v2/events":
                if set(query) != {"cursor"}:
                    raise ValueError("Invalid events query")
                seen = query["cursor"][0]
                if not seen.isalnum() or len(seen) > 64:
                    raise ValueError("Invalid event cursor")
                if self.waiting[device["id"]] >= EVENTS_PER_DEVICE:
                    return 429, {"error": "Too many waiting requests"}
                self.waiting[device["id"]] += 1
                try:
                    changed = await self.wait_for_change(seen)
                finally:
                    self.waiting[device["id"]] -= 1
                    if not self.waiting[device["id"]]:
                        del self.waiting[device["id"]]
                # Revocation while waiting wins over the answer.
                await self.recheck(device, "status:read")
                return 200, {
                    "version": 1,
                    "host_id": device["host_id"],
                    "changed": changed,
                    "cursor": self.latest_cursor(),
                }
            if parsed.path in {"/v2/analysis/context", "/v2/analysis/questions"}:
                if method == "POST":
                    if len(body) > 32768:
                        raise AnalysisError(413, "request_too_large")
                    request = json.loads(body)
                    if parsed.path == "/v2/analysis/context":
                        return 200, await self.analysis.context(device, request)
                    return 202, await self.analysis.accept(device, request)
                if set(query) != {"request_id"} or len(query["request_id"][0]) > 64:
                    raise ValueError("Invalid analysis receipt query")
                return 200, await self.analysis.lookup(device, query["request_id"][0])
            if parsed.path == "/v2/home":
                # The same feature as the dashboard's Home (editions: /home/pulse).
                if not self.server.edition.includes("home"):
                    return 404, {"error": "Endpoint unavailable"}
                if "status:read" not in device["capabilities"]:
                    raise Denied("Mac status permission required")
                if query:
                    raise ValueError("Unexpected query")
                pulse = await self.server.pulse_events()
                # Questions and commands are conversation content; status alone
                # shows only who is waiting and for what kind of answer.
                readable = "conversation:read" in device["capabilities"]
                result = {
                    "version": 1,
                    "host_id": device["host_id"],
                    "needs": home.needs(self.server, readable=readable),
                    "merged": home.merged(self.server, pulse, int(time.time() * 1000)),
                }
                await self.recheck(device, "status:read")
                if readable:
                    await self.recheck(device, "conversation:read")
                return 200, result
            if parsed.path in {"/v2/oracle-chat", "/v2/oracle-chat/clear"}:
                return 200, await self.oracle_chat(device, method, parsed.path, query, body)
            if parsed.path == "/v2/push-key":
                # Any allowed account phone may receive pushes; what each push says
                # still depends on its capabilities (push.py).
                if "status:read" not in device["capabilities"]:
                    raise Denied("Mac status permission required")
                if len(body) > 512:
                    raise ValueError("Push key too large")
                request = json.loads(body)
                if not isinstance(request, dict) or set(request) - {"notify"} != {"key"}:
                    raise ValueError("Expected a push key")
                decode_key(request["key"])
                notify = request.get("notify")
                if notify is not None and not valid_notify(notify):
                    raise ValueError("Expected On, Quiet or Off for each kind of notification")
                await asyncio.to_thread(
                    self.grants.set_push_key, device["id"], request["key"], notify
                )
                return 200, {"version": 1, "host_id": device["host_id"], "push": True}
            if parsed.path == "/v2/messages":
                if "session:send" not in device["capabilities"]:
                    raise Denied("Mac conversation permission required")
                if method == "POST":
                    if len(body) > 32768:
                        raise MessageError(413, "message_too_large")
                    result = await self.messages.accept(device, json.loads(body))
                    status = 202
                else:
                    if set(query) != {"request_id"} or len(query["request_id"][0]) > 64:
                        raise ValueError("Invalid receipt query")
                    result = await self.messages.lookup(device, query["request_id"][0])
                    status = 200
                if method == "GET":
                    await self.recheck(device, "session:send")
                # POST authorization and acceptance commit together. A later
                # opt-out must not turn accepted work into a rejection/retry.
                return status, {"version": 1, "host_id": device["host_id"], "receipt": result}
            if parsed.path == "/v2/conversation":
                if "conversation:read" not in device["capabilities"]:
                    raise Denied("Mac conversation permission required")
                if set(query) != {"session_id"} or not 0 < len(query["session_id"][0]) <= 256:
                    raise ValueError("Invalid conversation query")
                key = query["session_id"][0]
                row = self.server.history.session(key)
                if row is None or row.get("test") or row["state"] in {"archived", "merged"}:
                    raise ConversationNotFound()
                result = await read_conversation(self.server, key)
                receipts = await self.messages.receipts(device, key)
                await self.recheck(device, "conversation:read")
                current = self.server.history.session(key)
                if (
                    current is None
                    or current.get("test")
                    or current["state"] in {"archived", "merged"}
                ):
                    raise ConversationNotFound()
                return 200, {
                    "version": 1,
                    "host_id": device["host_id"],
                    "session_id": key,
                    **result,
                    "receipts": receipts,
                    **self.messages.fields(key, device),
                }
            if set(query) - {"cursor"}:
                raise ValueError("Invalid snapshot query")
            cursor = query.get("cursor", [None])[0]
            if cursor is not None and (not cursor.isalnum() or len(cursor) > 64):
                raise ValueError("Invalid event cursor")
            expanded = parsed.path == "/v2/snapshot"
            result = snapshot(
                self.server,
                device["host_id"],
                int(time.time() * 1000),
                cursor,
                initial_cursor=self.initial_cursor,
                include_inactive=expanded,
            )
            if expanded:
                result.update(
                    version=2,
                    features=["conversations", "analysis_jobs"],
                    capabilities=device["capabilities"],
                    authorization_revision=device.get("authorization_revision", 0),
                    analysis=self.analysis.effective_access(device),
                )
                for session in result["sessions"]:
                    session.update(self.messages.fields(session["id"], device))
                    session["can_read"] = "conversation:read" in device[
                        "capabilities"
                    ] and conversation_available(self.server, session["id"])
            return 200, result
        except ConversationNotFound as exc:
            return 404, {"error": exc.reason}
        except ConversationUnavailable as exc:
            return 503, {"error": exc.reason}
        except MessageError as exc:
            return exc.status, {"error": exc.reason}
        except AnalysisError as exc:
            return exc.status, {"error": exc.reason}
        except TimeoutError:
            return 503, {"error": "Ducky access temporarily unavailable"}
        except ClaimGone as exc:
            return 410, {"error": str(exc)}
        except Denied as exc:
            return 403, {"error": str(exc)}
        except (ValueError, TypeError):
            return 400, {"error": "Invalid Ducky request"}

    def verify_ticket(self, ticket: str) -> dict[str, Any]:
        with self.grants.locked() as state:
            host_id = state["host_id"]
        try:
            return account.verify_ticket(self.directory, ticket, host_id)
        except ValueError as exc:
            raise Denied(str(exc)) from exc

    def reveal_account(self, token: str, nonce: str) -> None:
        certificate = ssl.PEM_cert_to_DER_cert((self.directory / "ducky-cert.pem").read_text())
        self.grants.reveal_account(token, nonce, hashlib.sha256(certificate).hexdigest())

    def latest_cursor(self) -> str:
        recent = self.server.bus.recent(1)
        return recent[-1]["_id"] if recent else self.initial_cursor

    async def wait_for_change(self, cursor: str) -> bool:
        """True once an event follows the phone's snapshot cursor; False after the wait."""
        with self.server.bus.subscribe() as feed:
            if cursor != self.latest_cursor():
                return True
            try:
                async with asyncio.timeout(EVENTS_WAIT_SECONDS):
                    await feed.next()
            except TimeoutError:
                return False
        await asyncio.sleep(EVENTS_COALESCE_SECONDS)
        return True

    async def oracle_chat(
        self,
        device: dict[str, Any],
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: bytes,
    ) -> dict[str, Any]:
        """Ask DuckTerm's shared history, the same one the dashboard's Ask Oracle shows:
        read it, clear it, or send "@agent text" into that agent's inbox, where the
        agent's answer is filled in later. Oracle access covers the history; an agent's
        answer is conversation content, and sending needs session:send."""
        if not self.analysis.effective_access(device)["oracle_questions"]:
            raise Denied("Oracle questions are off for this iPhone")
        if query:
            raise ValueError("Unexpected query")
        if path == "/v2/oracle-chat/clear":
            if body.strip() not in (b"", b"{}"):
                raise ValueError("Unexpected body")
            await self.recheck(device, "analysis:oracle")
            messages = self.server.oracle_chat(clear=True)
        elif method == "POST":
            if "session:send" not in device["capabilities"]:
                raise Denied("Mac conversation permission required")
            if not self.server.edition.includes("oracle_messages"):
                raise MessageError(404, "unavailable")
            if len(body) > 32768:
                raise MessageError(413, "message_too_large")
            request = json.loads(body)
            if (
                not isinstance(request, dict)
                or set(request) != {"session_id", "text", "request_id"}
                or not all(isinstance(value, str) for value in request.values())
                or not HEX32.fullmatch(request["request_id"].replace("-", ""))
            ):
                raise ValueError("Expected session, text and request id")
            text = validate_text(request["text"])
            if local_command(text):
                raise MessageError(400, "local_command_unavailable")
            # Its own namespace: a phone's key can't match a dashboard send's.
            request_key = f"ducky:{device['id']}:{request['request_id'].replace('-', '')}"
            row = self.server.history.session(request["session_id"])
            if row is None or row.get("test") or row["state"] in {"archived", "merged"}:
                raise ConversationNotFound()
            name = str(row.get("name") or row["session_key"])
            # The send happens while this phone's grant is held, as messages.accept
            # does, so a revoke can't land between the check and the write. The
            # grant file lock is only tried: the loop never waits on it.
            try:
                with self.grants.authorized_device(
                    device["id"], "session:send", host_id=device["host_id"], lock_timeout=0
                ) as live:
                    if "analysis:oracle" not in live["capabilities"]:
                        raise Denied("Oracle questions are off for this iPhone")
                    self.server.inbox_message(
                        request["session_id"],
                        text,
                        request_key=request_key,
                        asked=f"@{name} {text}",
                    )
            except TimeoutError as exc:
                raise MessageError(503, "busy") from exc
            except APIError as exc:
                raise MessageError(exc.status, str(exc)) from exc
            messages = self.server.oracle_chat()
        else:
            # On the loop thread, like the dashboard's read: it reads the server's SQLite.
            messages = self.server.oracle_chat()
        # Decided by the grant after the read, so access dropped meanwhile (a re-pair
        # without conversation:read) can't let the read return the owner's messages.
        live = await self.recheck(device, "analysis:oracle")
        readable = "conversation:read" in live["capabilities"]
        return {
            "version": 1,
            "host_id": device["host_id"],
            "messages": [
                _chat_entry(entry, i, readable=readable) for i, entry in enumerate(messages)
            ],
        }

    async def recheck(self, device: dict[str, Any], required: str) -> dict[str, Any]:
        """The device's grant as it stands now; Denied if `required` is gone."""
        live = await asyncio.to_thread(
            self.grants.authenticated_by_id, device["id"], required, host_id=device["host_id"]
        )
        if not (self.directory / "ducky-bridge.json").is_file():
            raise MessageError(503, "disabled")
        return live

    async def watch_revocations(self) -> None:
        stamp = None
        while self.owners:
            with contextlib.suppress(OSError):
                current = self.grants.path.stat().st_mtime_ns
                if current != stamp:
                    stamp = current
                    active = {
                        device["id"]
                        for device in await asyncio.to_thread(self.grants.devices)
                        if device["status"] == "active"
                    }
                    for writer, (identifier, handler) in tuple(self.owners.items()):
                        if identifier not in active:
                            self.owners.pop(writer, None)
                            writer.close()
                            if handler is not None:
                                handler.cancel()
            await asyncio.sleep(REVOCATION_CHECK_SECONDS)

    async def handle(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        peer: str | None = None,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        if peer is None:
            peername = writer.get_extra_info("peername")
            peer = peername[0] if peername else "-"
        if len(self.connections) >= CONNECTIONS or self.peers[peer] >= CONNECTIONS_PER_PEER:
            writer.close()
            return
        self.connections.add(writer)
        self.peers[peer] += 1
        handler = asyncio.current_task()
        if handler is not None:
            self.handlers.add(handler)
        try:
            if tls is not None:
                # The handshake runs here, after the caps and inside the header budget,
                # so a socket that never sends a ClientHello still holds a counted slot.
                try:
                    async with asyncio.timeout(HEADER_SECONDS):
                        await writer.start_tls(tls)
                except (TimeoutError, OSError):
                    return
            for served in range(REQUESTS_PER_CONNECTION):
                if not await self.serve_one(reader, writer, first=served == 0, peer=peer):
                    break
        finally:
            self.connections.discard(writer)
            self.owners.pop(writer, None)
            self.peers[peer] -= 1
            if not self.peers[peer]:
                del self.peers[peer]
            if handler is not None:
                self.handlers.discard(handler)
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    async def serve_one(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, first: bool, peer: str
    ) -> bool:
        """Serve one request; True when the connection may carry another."""
        started = time.monotonic()
        # Route names only: queries carry session and request ids.
        logged_method, logged_path, outcome = "-", "-", "closed"
        keep = False
        try:
            # The first request must arrive promptly; a kept connection may idle.
            async with asyncio.timeout(HEADER_SECONDS if first else IDLE_SECONDS):
                line = await reader.readline()
            if not line and not first:
                return False
            started = time.monotonic()
            method, target = parse_request_line(line)
            path = urlsplit(target).path
            logged_path = path if path in LOGGED_ROUTES else "unknown"
            logged_method = method if method in {"GET", "POST"} else "?"
            if not target.startswith("/") or len(target) > 2048:
                raise ValueError("Invalid target")
            # Only an authenticated /v2/events request may outlast HEADER_SECONDS.
            async with asyncio.timeout(HEADER_SECONDS):
                headers = await read_headers(reader)
                if method == "POST" and target in {"/v1/pair/account", "/v1/pair/account/reveal"}:
                    limit = 4096
                elif method == "POST" and target in {
                    "/v2/messages",
                    "/v2/analysis/context",
                    "/v2/analysis/questions",
                }:
                    limit = 32768
                else:
                    limit = 2048
                if int(headers.get("content-length", "0")) > limit:
                    outcome = "413"
                    await write_response(
                        writer,
                        413,
                        '{"error":"Request too large"}',
                        {"Cache-Control": "no-store"},
                        "application/json",
                    )
                    return False
                body = await read_body(reader, headers, max_bytes=limit)
            # wait_for_change bounds /v2/events by itself.
            async with asyncio.timeout(None if path == "/v2/events" else 5):
                status, response = await self.dispatch(
                    method, target, headers, body, writer, peer=peer
                )
                outcome = str(status)
                # Opt-in: Apple's URL loading asks for keep-alive; one-shot clients don't.
                keep = status < 400 and headers.get("connection", "").lower() == "keep-alive"
                await write_response(
                    writer,
                    status,
                    json.dumps(response),
                    {"Cache-Control": "no-store"},
                    "application/json",
                    keep_alive=keep,
                )
        except (
            TimeoutError,
            ValueError,
            asyncio.IncompleteReadError,
            ConnectionError,
            OSError,
        ) as exc:
            if not first and logged_method == "-":
                return False  # A kept connection went idle or closed between requests.
            outcome = type(exc).__name__
            keep = False
        except Exception:
            outcome = "500"
            keep = False
            # A damaged optional grant store must not expose traceback details or
            # terminate the desktop server's accept loop.
            with contextlib.suppress(ConnectionError, OSError):
                await write_response(
                    writer,
                    500,
                    '{"error":"Ducky access unavailable"}',
                    {"Cache-Control": "no-store"},
                    "application/json",
                )
        finally:
            if first or logged_method != "-":
                record(
                    self.directory,
                    f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {peer} "
                    f"{logged_method} {logged_path} {outcome} "
                    f"{round((time.monotonic() - started) * 1000)}ms",
                )
        return keep

    async def close(self) -> None:
        if self.owns_messages:
            await self.messages.close()
        if self.owns_analysis:
            await self.analysis.close()
        if self.listener is not None:
            self.listener.close()
        for writer in tuple(self.connections):
            writer.close()
        # A waiting /v2/events request would otherwise hold shutdown for its full wait.
        for handler in tuple(self.handlers):
            handler.cancel()
        if self.watcher is not None:
            self.watcher.cancel()
        if self.listener is not None:
            await self.listener.wait_closed()


async def start(
    server: Server,
    *,
    directory: Path | None = None,
    bind_address: str | None = None,
    messages: Messages | None = None,
    analysis: Analysis | None = None,
) -> Bridge | None:
    directory = directory or instance.home()
    raw = private_read(directory / "ducky-bridge.json")
    if not raw:
        return None
    config = json.loads(raw)
    if config.get("version") != 1:
        raise ValueError("Unsupported Ducky bridge configuration")
    # No plaintext fallback. The CLI records an explicit private network IP.
    from duckterm.mobile.cli import address

    host = address(bind_address if bind_address is not None else config["address"])
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(directory / "ducky-cert.pem", directory / "ducky-key.pem")
    bridge = Bridge(server, directory, messages, analysis)
    bridge.context = context
    # Plain TCP accept: asyncio's own handshake would run before handle() and its caps.
    bridge.listener = await asyncio.start_server(
        functools.partial(bridge.handle, tls=context), host, config["port"], limit=8192
    )
    return bridge
