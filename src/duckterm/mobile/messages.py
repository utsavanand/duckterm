"""Optional phone conversations: scoped, durable, target-bound terminal delivery."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import re
import secrets
import time
import unicodedata
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.mobile import delivery
from duckterm.mobile.grants import Denied, Grants
from duckterm.mobile.message_store import TTL_MS, MessageError, MessageStore, payload_hash, receipt
from duckterm.runtimes.base import plain_screen

if TYPE_CHECKING:
    from duckterm.core.orchestrator import SessionSupervisor
    from duckterm.server import Server

CONTEXT_SECONDS = 60
QUIET_MS = 120000
PASTE_ECHO_S = 1.0


_MENU_FIRST = re.compile(r"^\s*[❯›]\s*1\.\s+\S")
_MENU_NEXT = re.compile(r"^\s*2\.\s+\S")


def menu_visible(screen: str) -> bool:
    """Whether the screen shows a numbered choice with its first option selected: a
    permission or question menu. Claude Code's permission menu isn't reported by
    approval_prompt_visible."""
    lines = plain_screen(screen).splitlines()
    return any(
        _MENU_FIRST.match(line) and any(_MENU_NEXT.match(rest) for rest in lines[i + 1 :])
        for i, line in enumerate(lines)
    )


def _input_row(lines: list[str], marker: str) -> int | None:
    return next(
        (i for i in reversed(range(len(lines))) if lines[i].lstrip().startswith(marker)), None
    )


def pasted_into_prompt(marker: str | None, before: str, after: str, text: str) -> bool:
    """Positive evidence that the paste landed in the input box seen before it, and
    nothing else changed: the input line now starts with the reply (or the harness's
    "[Pasted …]" stand-in), and every line above it is the pre-paste screen, at most
    scrolled up by a growing box. A menu drawn after the paste moves or replaces the
    input line and adds its own lines above, whatever its options say."""
    if marker is None:
        return False
    old, new = plain_screen(before).splitlines(), plain_screen(after).splitlines()
    old_row, new_row = _input_row(old, marker), _input_row(new, marker)
    if old_row is None or new_row is None or new_row > old_row:
        return False
    if new[:new_row] != old[old_row - new_row : old_row]:
        return False
    typed = " ".join(new[new_row].lstrip()[len(marker) :].split())
    first = " ".join(text.strip().splitlines()[0].split()) if text.strip() else ""
    return bool(typed) and (first.startswith(typed) or typed.startswith("[Pasted"))


def local_command(text: str) -> bool:
    # Invisible leading format characters must not hide a harness shortcut.
    for char in text:
        if not char.isspace() and unicodedata.category(char) != "Cf":
            return char in "!/#"
    return False


def validate(request: object) -> dict[str, str]:
    if (
        not isinstance(request, dict)
        or set(request) != {"session_id", "send_context", "request_id", "text"}
        or not all(isinstance(value, str) for value in request.values())
    ):
        raise MessageError(400, "invalid_message")
    if len(request["session_id"]) > 256 or not request["session_id"]:
        raise MessageError(400, "invalid_session")
    if len(request["send_context"]) > 256:
        raise MessageError(400, "invalid_context")
    try:
        if str(uuid.UUID(request["request_id"])) != request["request_id"]:
            raise ValueError()
    except ValueError as exc:
        raise MessageError(400, "invalid_request_id") from exc
    text = validate_text(request["text"])
    if local_command(text):
        raise MessageError(400, "local_command_unavailable")
    return {**request, "text": text}


def validate_text(raw: str) -> str:
    """A phone's message text: no control characters but newline and tab, at most 4096 bytes."""
    text = raw.replace("\r\n", "\n")
    try:
        length = len(text.encode())
    except UnicodeEncodeError as exc:
        raise MessageError(400, "invalid_text") from exc
    if not text.strip() or any(
        (ord(char) < 32 and char not in "\n\t") or 127 <= ord(char) < 160 for char in text
    ):
        raise MessageError(400, "invalid_text")
    if length > 4096:
        raise MessageError(413, "message_too_large")
    return text


class Messages:
    def __init__(self, server: Server, directory: Path) -> None:
        self.server = server
        self.directory = directory
        self.grants = Grants(directory)
        self.store = MessageStore(directory)
        self.secret = secrets.token_bytes(32)
        self.bindings: dict[str, tuple[object, str, str]] = {}
        self.delivered_at: dict[str, float] = {}
        self.initialized = False
        self.initialize_lock = asyncio.Lock()
        self.task: asyncio.Task[None] | None = None
        self.closed = False

    def enabled(self) -> bool:
        return not self.closed and (self.directory / "ducky-bridge.json").is_file()

    def target(self, key: str) -> tuple[SessionSupervisor | None, str | None]:
        row = self.server.history.session(key)
        if row is None or row.get("test") or row.get("state") in {"archived", "merged"}:
            return None, "session_unavailable"
        if row.get("state") not in {"idle", "busy", "waiting"}:
            return None, "session_finished"
        if row.get("runtime") not in {"claude-code", "codex"}:
            return None, "unsupported_harness"
        sup = self.server.orchestrator.get(key)
        if (
            sup is None
            or not sup._tmux_target
            or sup._preparing
            or (sup._preparation is not None and not sup._preparation.allow_automation)
        ):
            return None, "terminal_unavailable"
        if self.server.restarts.pending(key):
            return None, "restart_pending"
        return sup, None

    def configuration(self) -> tuple[int, int] | None:
        try:
            info = (self.directory / "ducky-bridge.json").stat()
            return info.st_ino, info.st_mtime_ns
        except OSError:
            return None

    def binding(self, key: str, sup: SessionSupervisor) -> str:
        # Hold the supervisor itself so Python object-ID reuse cannot revive a
        # previous terminal's authorization. Re-adoption/restart rotates this.
        signature = repr(
            (
                sup._tmux_target,
                sup._primary_fd,
                id(sup._proc),
                self.server.history.native_identity(key),
                self.configuration(),
            )
        )
        old = self.bindings.get(key)
        if old is None or old[0] is not sup or old[1] != signature:
            self.bindings[key] = (sup, signature, secrets.token_hex(16))
        return self.bindings[key][2]

    def context(self, key: str, binding: str, timestamp: int) -> str:
        digest = hmac.new(self.secret, f"{key}:{binding}:{timestamp}".encode(), hashlib.sha256)
        return f"{timestamp}.{digest.hexdigest()}"

    def fields(self, key: str, device: dict[str, Any]) -> dict[str, Any]:
        if "session:send" not in device.get("capabilities", []):
            return {"can_send": False, "send_context": None, "send_reason": "permission_required"}
        sup, reason = self.target(key)
        if sup is None or not self.enabled():
            return {"can_send": False, "send_context": None, "send_reason": reason or "disabled"}
        return {
            "can_send": True,
            "send_context": self.context(key, self.binding(key, sup), int(time.time())),
            "send_reason": None,
        }

    async def ensure_store(self) -> None:
        async with self.initialize_lock:
            if not self.initialized:
                await asyncio.to_thread(self.store.initialize)
                self.initialized = True

    async def start(self) -> None:
        if self.store.path.exists():
            await self.ensure_store()
            self.ensure_worker()

    def ensure_worker(self) -> None:
        if not self.closed and (self.task is None or self.task.done()):
            self.task = asyncio.create_task(self.run())

    async def accept(self, device: dict[str, Any], raw: object) -> dict[str, Any]:
        request = validate(raw)
        if self.hidden_test_session(request["session_id"]):
            raise MessageError(404, "session_unavailable")
        await self.ensure_store()
        existing = await asyncio.to_thread(self.store.find, device["id"], request["request_id"])
        digest = payload_hash(request)
        if existing is not None:
            if self.hidden_test_session(existing["session_id"]):
                raise MessageError(404, "session_unavailable")
            if existing["payload_hash"] != digest:
                raise MessageError(409, "request_conflict")
            return self.describe_receipt(existing)
        key = request["session_id"]
        sup, reason = self.target(key)
        if sup is None:
            raise MessageError(409, reason or "session_unavailable")
        binding = self.binding(key, sup)
        try:
            timestamp = int(request["send_context"].split(".", 1)[0])
        except ValueError as exc:
            raise MessageError(409, "stale_context") from exc
        if not 0 <= time.time() - timestamp <= CONTEXT_SECONDS or not hmac.compare_digest(
            request["send_context"], self.context(key, binding, timestamp)
        ):
            raise MessageError(409, "stale_context")
        try:
            pane = await asyncio.to_thread(delivery.identity, sup._tmux_target or "")
        except Exception as exc:
            raise MessageError(409, "terminal_unavailable") from exc
        current, _ = self.target(key)
        if current is not sup or self.binding(key, sup) != binding:
            raise MessageError(409, "stale_context")
        now = int(time.time() * 1000)
        row = dict(
            device=device["id"],
            request_id=request["request_id"],
            host=device["host_id"],
            session_id=key,
            payload_hash=digest,
            binding=binding,
            pane=pane,
            text=request["text"],
            status="queued",
            reason=None,
            created_at=now,
            updated_at=now,
        )

        def commit() -> dict[str, Any]:
            with self.grants.authorized_device(
                device["id"], "session:send", host_id=device["host_id"]
            ):
                if not self.enabled():
                    raise MessageError(503, "disabled")
                return self.store.insert(row)

        saved = await asyncio.to_thread(commit)
        self.ensure_worker()
        return self.describe_receipt(saved)

    def hidden_test_session(self, key: str) -> bool:
        row = self.server.history.session(key)
        return bool(row and row.get("test"))

    async def lookup(self, device: dict[str, Any], request_id: str) -> dict[str, Any]:
        if not self.initialized and not self.store.path.exists():
            raise MessageError(404, "request_not_found")
        await self.ensure_store()
        row = await asyncio.to_thread(self.store.find, device["id"], request_id)
        if (
            row is None
            or row["host"] != device["host_id"]
            or self.hidden_test_session(row["session_id"])
        ):
            raise MessageError(404, "request_not_found")
        return self.describe_receipt(row)

    async def receipts(self, device: dict[str, Any], key: str) -> list[dict[str, Any]]:
        if self.hidden_test_session(key):
            return []
        if not self.initialized and not self.store.path.exists():
            return []
        await self.ensure_store()
        rows = await asyncio.to_thread(self.store.for_session, device["id"], key)
        return [self.describe_receipt(row) for row in rows]

    def describe_receipt(
        self, row: dict[str, Any], *, include_desktop_activity: bool = False
    ) -> dict[str, Any]:
        result = receipt(row)
        if row["status"] == "queued":
            # Advisory enrichment must never turn a durably accepted POST
            # into a rejection if the session is closing concurrently.
            with contextlib.suppress(Exception):
                result["wait_reason"] = self.wait_reason(row["session_id"])
            if not include_desktop_activity and result["wait_reason"] == "desktop_input":
                result["wait_reason"] = "safe_prompt"
        return result

    def wait_reason(self, key: str) -> str:
        session = self.server.history.session(key)
        sup = self.server.orchestrator.get(key)
        # Only already-observed state is evidence. Never inspect a terminal
        # (or infer a harness approval from a generic waiting state) here.
        if any(a.session_key == key for a in self.server.approvals.pending()):
            return "approval_pending"
        if session and session["state"] == "busy":
            return "agent_busy"
        if sup and time.time() * 1000 - sup.last_owner_input_ms < QUIET_MS:
            return "desktop_input"
        return "safe_prompt"

    async def pending_for_desktop(self, key: str) -> list[dict[str, Any]]:
        """Project the live queue without creating it or acquiring delivery authority."""
        if not self.initialized or not self.enabled():
            return []
        sup, _ = self.target(key)
        if sup is None:
            return []
        binding = self.binding(key, sup)
        rows = await asyncio.to_thread(self.store.pending_for_session, key, int(time.time() * 1000))
        current, _ = self.target(key)
        if not self.enabled() or current is not sup or self.binding(key, sup) != binding:
            return []
        result = []
        for row in rows:
            if row["binding"] != binding or row["created_at"] + TTL_MS <= time.time() * 1000:
                continue
            try:
                # Serialize this short publication against device revocation.
                # Target/config checks stay on the owning event-loop thread.
                # Contention must propagate as 503, never sleep this loop.
                with self.grants.authorized_device(
                    row["device"], "session:send", host_id=row["host"], lock_timeout=0
                ):
                    current, _ = self.target(key)
                    if (
                        not self.enabled()
                        or current is not sup
                        or self.binding(key, sup) != binding
                    ):
                        return []
                    if row["created_at"] + TTL_MS <= time.time() * 1000:
                        continue
                    item = self.describe_receipt(row, include_desktop_activity=True)
                    del item["reason"]
                    result.append(item)
            except Denied:
                continue
        return result

    def asked_owner(self, key: str, session: dict[str, Any]) -> bool:
        """An agent that ended its turn with a question for the owner is "waiting" at an
        empty prompt, and the owner's answer is exactly what it waits for. A permission
        or menu wait has no open question note, so it stays undeliverable."""
        return session["state"] == "waiting" and any(
            n["session_key"] == key and n["kind"] == "question"
            for n in self.server.relay.open_notes()
        )

    def ready(self, row: dict[str, Any], sup: SessionSupervisor) -> bool:
        current, _ = self.target(row["session_id"])
        session = self.server.history.session(row["session_id"])
        return bool(
            self.enabled()
            and current is sup
            and self.binding(row["session_id"], sup) == row["binding"]
            and session
            and (session["state"] == "idle" or self.asked_owner(row["session_id"], session))
            and time.monotonic() - self.delivered_at.get(row["session_id"], 0) >= 2
            and time.time() * 1000 - sup.last_owner_input_ms >= QUIET_MS
            and not any(a.session_key == row["session_id"] for a in self.server.approvals.pending())
        )

    async def attempt(self, row: dict[str, Any]) -> None:
        if local_command(row["text"]):
            await asyncio.to_thread(
                self.store.transition, row, "cancelled", "local_command_unavailable"
            )
            return
        key = row["session_id"]
        candidate, reason = self.target(key)
        if candidate is None or self.binding(key, candidate) != row["binding"]:
            await asyncio.to_thread(
                self.store.transition, row, "cancelled", reason or "target_changed"
            )
            return
        sup: SessionSupervisor = candidate
        try:
            await asyncio.to_thread(
                self.grants.authenticated_by_id, row["device"], "session:send", host_id=row["host"]
            )
        except Denied:
            await asyncio.to_thread(self.store.transition, row, "cancelled", "permission_revoked")
            return
        if not self.ready(row, sup):
            return
        target = sup._tmux_target or ""
        last_input = sup.last_owner_input_ms
        # A session that changes state between the paste and the Enter (an idle
        # agent starting a permission wait) is no longer the one that was ready.
        state = (self.server.history.session(key) or {}).get("state")
        configuration = self.configuration()
        loop = asyncio.get_running_loop()

        async def ready_now() -> bool:
            return (
                self.ready(row, sup)
                and sup.last_owner_input_ms == last_input
                and (self.server.history.session(key) or {}).get("state") == state
            )

        def confirm_ready() -> bool:
            check = asyncio.run_coroutine_threadsafe(ready_now(), loop)
            try:
                return check.result(timeout=1)
            finally:
                if not check.done():
                    check.cancel()

        def write() -> bool:
            with self.grants.authorized_device(row["device"], "session:send", host_id=row["host"]):
                if (
                    not self.enabled()
                    or self.configuration() != configuration
                    or sup._preparing
                    or sup._tmux_target != target
                    or sup.last_owner_input_ms != last_input
                    or delivery.identity(target) != row["pane"]
                ):
                    return False
                before = delivery.screen(target)
                if (
                    not sup.runtime.prompt_is_empty(before)
                    or sup.runtime.approval_prompt_visible(before)
                    or menu_visible(before)
                    or sup.last_owner_input_ms != last_input
                    or not confirm_ready()
                ):
                    return False
                if not self.store.transition(row, "delivering"):
                    return False
                outcome = {**row, "status": "delivering"}
                try:
                    if (
                        not self.enabled()
                        or self.configuration() != configuration
                        or sup.last_owner_input_ms != last_input
                    ):
                        self.store.transition(outcome, "cancelled", "target_changed")
                        return False
                    delivery.write(
                        row["pane"].split(":", 1)[0],
                        b"\x1b[200~" + row["text"].encode() + b"\x1b[201~",
                    )
                    # Preserve the desktop gap proven against Claude Code swallowing Enter.
                    time.sleep(self.server._SUBMIT_GAP_S)
                    marker = getattr(sup.runtime, "prompt_marker", None)
                    # The agent draws the paste a moment later; wait briefly for it.
                    deadline = time.monotonic() + PASTE_ECHO_S
                    after = delivery.screen(target)
                    while (
                        not pasted_into_prompt(marker, before, after, row["text"])
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.02)
                        after = delivery.screen(target)
                    if (
                        not self.enabled()
                        or self.configuration() != configuration
                        or sup._preparing
                        or delivery.identity(target) != row["pane"]
                        or sup.last_owner_input_ms != last_input
                        or sup.runtime.approval_prompt_visible(after)
                        or not pasted_into_prompt(marker, before, after, row["text"])
                        or not confirm_ready()
                    ):
                        raise OSError("Target changed")
                    delivery.write(row["pane"].split(":", 1)[0], b"\r")
                except Exception:
                    self.store.transition(outcome, "unknown", "delivery_uncertain")
                    return False
                self.store.transition(outcome, "delivered")
                # Give hooks/state observation time to report the new agent turn.
                self.delivered_at[key] = time.monotonic()
                return True

        await sup.write_queued_action(write, lambda: self.ready(row, sup))

    async def run(self) -> None:
        while not self.closed:
            try:
                if not self.enabled():
                    await asyncio.to_thread(self.store.cancel, "disabled")
                else:
                    seen: set[str] = set()
                    for row in await asyncio.to_thread(self.store.pending):
                        if row["session_id"] in seen:
                            continue
                        seen.add(row["session_id"])
                        try:
                            await self.attempt(row)
                        except Exception:
                            # One unavailable terminal must not starve other agents.
                            continue
            except Exception:
                # Journal/lock errors defer work; never retry an uncertain write.
                pass
            await asyncio.sleep(1)

    async def disable(self) -> None:
        if self.initialized:
            await asyncio.to_thread(self.store.cancel, "disabled")

    async def close(self) -> None:
        self.closed = True
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.initialized:
            await asyncio.to_thread(self.store.cancel, "server_stopped")
