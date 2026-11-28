"""Opt-in idle stopping. Unknown activity keeps the process running.

Preferences survive a server restart; deadlines deliberately do not. Routine
polls read only a small session row; expensive probes run after the deadline.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.agents import tmux
from duckterm.core import events
from duckterm.core.session_api import APIError
from duckterm.helpers import paths

if TYPE_CHECKING:
    from duckterm.server import Server

IDLE_SECONDS = 30 * 60
MAX_POLICIES = 2000
MAX_FILE_BYTES = 256 * 1024
ACTIVITY = (set(events.ALL) - {events.NOTIFICATION}) | {events.ATTENDED}


class Preferences:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.values: dict[str, bool] = {}
        self.error = False
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise ValueError("Settings too large")
            value = json.loads(raw)
            if (
                not isinstance(value, dict)
                or len(value) > MAX_POLICIES
                or any(
                    not isinstance(k, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", k)
                    or type(v) is not bool
                    for k, v in value.items()
                )
            ):
                raise ValueError("Invalid settings")
            self.values = value
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.error = True

    def save(self, key: str, enabled: bool) -> None:
        # Keep false entries: once opted in, Resume must never silently fall
        # back to a different conversation, even if the owner disables the timer.
        if self.error:
            raise APIError(409, "Idle stopping settings could not be read")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", key):
            raise APIError(400, "Invalid session key")
        if not enabled and key not in self.values:
            return
        value = {**self.values, key: enabled}
        raw = json.dumps(value).encode()
        if len(value) > MAX_POLICIES or len(raw) > MAX_FILE_BYTES:
            raise APIError(409, "Idle stopping settings limit reached")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".idle-stopping-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            self.values = value
        finally:
            if os.path.exists(name):
                os.unlink(name)


@dataclass
class Clock:
    supervisor: Any
    stamp: tuple[float, int]
    since: float


def simple_process_tree(
    output: str, root: int, runtime: str, executable: str | None = None
) -> bool:
    """Only a known harness and its linear launch wrappers are proven safe.

    Persistent MCP/JS helpers are deliberately NOT allowlisted by executable
    name: they can own background work. Unknown descendants keep the agent up.
    """
    processes: dict[int, tuple[int, str]] = {}
    for line in output.splitlines():
        fields = line.strip().split(None, 2)
        if len(fields) != 3:
            return False
        try:
            processes[int(fields[0])] = (int(fields[1]), fields[2])
        except ValueError:
            return False
    native = "claude" if runtime == "claude-code" else "codex"
    seen: set[int] = set()
    while root in processes and root not in seen and len(seen) < 8:
        seen.add(root)
        command = processes[root][1]
        name = Path(command).name
        native_process = name == native or command == executable
        children = [pid for pid, (parent, _) in processes.items() if parent == root]
        if not children:
            return native_process
        if len(children) != 1 or (not native_process and name not in {"sh", "bash", "zsh", "node"}):
            return False
        root = children[0]
    return False


async def process_tree_clear(sup: Any) -> bool:
    if not sup._tmux_target:
        return False
    root = await asyncio.to_thread(tmux.pane_pid, sup._tmux_target)
    native = "claude" if sup.runtime.name == "claude-code" else "codex"
    binary = shutil.which(native)
    # Claude's native launcher can resolve to a version-number filename.
    executable = str(await asyncio.to_thread(Path(binary).resolve)) if binary else None
    proc = await asyncio.create_subprocess_exec(
        "ps",
        "-axo",
        "pid=,ppid=,comm=",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        assert proc.stdout is not None
        async with asyncio.timeout(3):
            output = bytearray()
            while len(output) <= 2 * 1024 * 1024:
                chunk = await proc.stdout.read(65536)
                if not chunk:
                    break
                output.extend(chunk)
            if len(output) > 2 * 1024 * 1024:
                return False
            await proc.wait()
        if proc.returncode or len(output) > 2 * 1024 * 1024:
            return False
        return simple_process_tree(
            output.decode(errors="replace"), root, sup.runtime.name, executable
        )
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


class IdleStops:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.preferences = Preferences(paths.home() / "idle-stopping.json")
        self.clocks: dict[str, Clock] = {}
        self.reasons: dict[str, str] = {}
        self._cursor = 0

    def observe(self, event: dict[str, Any]) -> None:
        key = str(event.get("session_key") or event.get("session_id") or "")
        if (
            event.get("event_type") in ACTIVITY
            or (
                event.get("event_type") == events.NATIVE_STATUS
                and event.get("native_state") != "idle"
            )
            or event.get("lifecycle")
        ):
            self.clocks.pop(key, None)

    def describe(self, key: str) -> dict[str, Any]:
        if self.preferences.error:
            raise APIError(409, "Idle stopping settings could not be read")
        return {
            "enabled": self.preferences.values.get(key, False),
            "minutes": 30,
            "reason": self.reasons.get(key),
        }

    def configure(self, key: str, body: Any) -> dict[str, Any]:
        if (
            not isinstance(body, dict)
            or set(body) != {"enabled"}
            or type(body["enabled"]) is not bool
        ):
            raise APIError(400, "enabled must be a boolean")
        row = self.server.history.session(key)
        if row is None:
            raise APIError(404, "Session not found")
        if body["enabled"] and (
            not row.get("launched") or row.get("runtime") not in {"codex", "claude-code"}
        ):
            raise APIError(
                409, "Idle stopping requires a DuckTerm-launched Claude Code or Codex session"
            )
        self.preferences.save(key, body["enabled"])
        self.clocks.pop(key, None)
        return self.describe(key)

    @staticmethod
    def stamp(sup: Any) -> tuple[float, int]:
        return (sup._last_input, sup.last_owner_input_ms)

    def blocked(self, key: str, sup: Any, *, full: bool = False) -> str | None:
        s = self.server
        fetched = s.history._conn.execute(
            "SELECT state, launched, runtime FROM sessions WHERE session_key=?", (key,)
        ).fetchone()
        row = dict(fetched) if fetched else None
        if not row or row["state"] != "idle" or not row.get("launched"):
            return "Session is not idle"
        if row.get("runtime") not in {"codex", "claude-code"} or sup.runtime.name != row["runtime"]:
            return "Harness cannot be verified"
        if sup._preparing or sup._byte_subs or sup._idle_stopping:
            return "Terminal is open or changing"
        if not full:
            return None
        # Existing lifecycle helpers decode restart metadata. Keep this optional
        # worker from materializing oversized saved handoffs on the event loop.
        size = s.history._conn.execute(
            "SELECT length(restart_json), length(archive_json) FROM sessions WHERE session_key=?",
            (key,),
        ).fetchone()
        if size and any((n or 0) > 1024 * 1024 for n in size):
            return "Session metadata is too large to check automatically"
        if s.archives.pending(key) or s.restarts.pending(key) or s.history.fork_merges.closing(key):
            return "Session lifecycle work is pending"
        if key in s._transfer_sources or key in s._transfer_launches:
            return "Transfer is pending"
        if any(a.session_key == key for a in s.approvals.pending()) or s._owner_question_pending(
            key
        ):
            return "Waiting for an answer or approval"
        if key in s.auto_checkpoints.running or any(
            k == key and not t.done() for (k, _), t in s.checkpoint_requests.tasks.items()
        ):
            return "Checkpoint is running"
        if any(
            j["key"] == key and not s.memory_preparation.tasks[i].done()
            for i, j in s.memory_preparation.jobs.items()
            if i in s.memory_preparation.tasks
        ):
            return "Memory preparation is running"
        conn = s.history._conn
        if conn.execute(
            "SELECT 1 FROM subagents WHERE session_key=? AND state='running' LIMIT 1", (key,)
        ).fetchone():
            return "Subagent is running"
        if conn.execute(
            "SELECT 1 FROM session_questions WHERE (sender=? OR recipient=?) "
            "AND (status IN ('queued','accepted') OR (priority=1 AND status='read')) "
            "AND (expires_at=0 OR expires_at>?) LIMIT 1",
            (key, key, int(time.time() * 1000)),
        ).fetchone():
            return "Inbox work is pending"
        if not s.restarts.turn_finished(key) or s.history.background_tasks(key):
            return "No confirmed completed turn without background tasks"
        if s.history.native_identity(key)["status"] != "recorded":
            return "Exact conversation identity is unavailable"
        return None

    async def check(self, key: str, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        s = self.server
        sup = s.orchestrator.get(key)
        if not self.preferences.values.get(key) or sup is None:
            self.clocks.pop(key, None)
            return False
        reason = self.blocked(key, sup)
        if reason:
            self.reasons[key] = reason
            self.clocks.pop(key, None)
            return False
        clock = self.clocks.get(key)
        stamp = self.stamp(sup)
        if clock is None or clock.supervisor is not sup or clock.stamp != stamp:
            self.clocks[key] = Clock(sup, stamp, now)
            self.reasons[key] = "Waiting for 30 minutes idle"
            return False
        if now - clock.since < IDLE_SECONDS:
            return False
        async with s._lifecycle_locks.setdefault(key, asyncio.Lock()):
            reason = self.blocked(key, sup, full=True)
            if reason:
                self.clocks.pop(key, None)
                self.reasons[key] = reason
                return False
            identity = s.history.native_identity(key)
            cwd = Path(sup.cwd)
            resumable = await asyncio.to_thread(
                sup.runtime.can_resume_unambiguously, cwd=cwd, recorded=identity["native_id"]
            )
            clear = resumable and await s.restarts.draft_free(sup, sup.runtime)
            clear = clear and await process_tree_clear(sup)
            # Probes yield. A new event, input, supervisor, setting or identity
            # invalidates their result, including disable/re-enable during a probe.
            if (
                not clear
                or self.clocks.get(key) is not clock
                or not self.preferences.values.get(key)
                or s.orchestrator.get(key) is not sup
                or s.history.native_identity(key) != identity
                or self.blocked(key, sup, full=True)
                or self.stamp(sup) != stamp
            ):
                self.clocks.pop(key, None)
                self.reasons[key] = "Activity, unsent input, or unverified child processes"
                return False
            if not sup.claim_idle_stop(stamp):
                self.clocks.pop(key, None)
                return False
            self.clocks.pop(key, None)
            try:
                stopped = await s._stop_supervised(key)
            finally:
                sup._idle_stopping = False
            if not stopped:
                return False
            self.reasons[key] = "Stopped after 30 minutes idle; use Resume to continue"
            return True

    async def loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            keys = [k for k, enabled in self.preferences.values.items() if enabled]
            if not keys:
                continue
            # At most one candidate per tick; no startup or mass-stop wave.
            key = keys[self._cursor % len(keys)]
            self._cursor += 1
            try:
                await self.check(key)
            except (OSError, ValueError, RuntimeError, TimeoutError):
                self.clocks.pop(key, None)
                self.reasons[key] = "Could not verify idle state; kept running"
