"""Opt-in idle stopping. Unknown activity keeps the process running.

Preferences survive a server restart; deadlines deliberately do not. Routine
polls read only a small session row; expensive probes run after the deadline.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.agents import tmux
from duckterm.core import events, fleet_pulse
from duckterm.core.session_api import APIError
from duckterm.helpers import paths
from duckterm.helpers.private_files import private_write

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


class Notices:
    """A bounded index of server-created events, avoiding a global event scan."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: list[dict[str, Any]] = []
        self.error = False
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise ValueError("Notices too large")
            value = json.loads(raw)
            if not isinstance(value, list) or len(value) > fleet_pulse.LIMIT:
                raise ValueError("Invalid notices")
            for row in value:
                if (
                    not isinstance(row, dict)
                    or set(row) != {"id", "key", "at", "native_id"}
                    or type(row["at"]) is not int
                    or any(
                        not isinstance(row[k], str) or not 1 <= len(row[k]) <= 200
                        for k in ("id", "key", "native_id")
                    )
                ):
                    raise ValueError("Invalid notice")
            self.records = value
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.error = True

    async def add(self, event: dict[str, Any], native_id: str) -> None:
        record = {
            "id": event["_id"],
            "at": event["_ts"],
            "key": event["session_key"],
            "native_id": native_id,
        }
        cutoff = record["at"] - fleet_pulse.WINDOW_MS
        records = [r for r in self.records if r["at"] >= cutoff]
        records = [*records, record][-fleet_pulse.LIMIT :]
        await asyncio.to_thread(private_write, self.path, json.dumps(records))
        self.records = records


@dataclass
class Clock:
    supervisor: Any
    stamp: tuple[float, int, float]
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
        if native_process:
            return not children
        if len(children) != 1 or name not in {"sh", "bash", "zsh", "node"}:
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


def scheduled_work_clear(path: Path, key: str) -> bool:
    """A Stop hook's background snapshot does not cover native timers.

    There is no authoritative completion/cancellation snapshot for those timers.
    Conservatively keep any session that has used scheduling running, even after
    cancellation or Resume. Old, oversized or incomplete history is unknown.
    Read with a separate connection off the event loop and bound the work.
    """
    deadline = time.monotonic() + 1
    try:
        with contextlib.closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
        ) as conn:
            conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            row = conn.execute(
                "SELECT started_at FROM sessions WHERE session_key=?", (key,)
            ).fetchone()
            # Startup retention can remove events after 30 days. An old session
            # cannot prove that its retained history contains every timer request.
            if not row or row[0] < (time.time() - 30 * 86400) * 1000:
                return False
            rows = conn.execute(
                "SELECT CASE WHEN length(CAST(payload_json AS BLOB))<=65536 THEN payload_json END "
                "FROM events WHERE session_key=? "
                "AND event_type IN ('PreToolUse','PostToolUse','UserPromptSubmit') "
                "ORDER BY ts DESC LIMIT 4097",
                (key,),
            )
            size = 0
            for index, (raw,) in enumerate(rows):
                if raw is None or index == 4096 or time.monotonic() > deadline:
                    return False
                size += len(raw.encode("utf-8"))
                if size > 8 * 1024 * 1024:
                    return False
                event = json.loads(raw)
                tool = event.get("tool_name", "")
                prompt = event.get("prompt", "")
                if not isinstance(tool, str) or not isinstance(prompt, str):
                    return False
                if tool.lower() in {"schedulewakeup", "croncreate"} or re.match(
                    r"^/loop(?:\s|$)", prompt.lstrip(), re.IGNORECASE
                ):
                    return False
            return True
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return False


class IdleStops:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.preferences = Preferences(paths.home() / "idle-stopping.json")
        self.notices = Notices(paths.home() / "idle-stop-notices.json")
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

    @property
    def available(self) -> bool:
        return self.server.edition.includes("idle_stopping")

    def describe(self, key: str) -> dict[str, Any]:
        if not self.available:
            raise APIError(403, "Idle stopping is not enabled in this installation")
        if self.preferences.error:
            raise APIError(409, "Idle stopping settings could not be read")
        return {
            "enabled": self.preferences.values.get(key, False),
            "minutes": 30,
            "reason": self.reasons.get(key),
        }

    def configure(self, key: str, body: Any) -> dict[str, Any]:
        self.describe(key)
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

    def _notice_current(self, record: dict[str, Any]) -> dict[str, Any] | None:
        conn = self.server.history._conn
        row = conn.execute(
            "SELECT state, name FROM sessions WHERE session_key=?", (record["key"],)
        ).fetchone()
        if row is None:
            return None
        latest = None
        if row["state"] == "stopped":
            latest = conn.execute(
                "SELECT id FROM events WHERE session_key=? AND ts>=? AND event_type='Notification' "
                "AND json_extract(payload_json, '$.lifecycle') IS NOT NULL "
                "ORDER BY ts DESC, rowid DESC LIMIT 1",
                (record["key"], record["at"]),
            ).fetchone()
        return {
            "name": row["name"] or record["key"],
            "can_resume": bool(row["state"] == "stopped" and latest and latest[0] == record["id"]),
        }

    def pulse(self, now: int) -> list[dict[str, Any]]:
        if not self.available:
            return []
        result = []
        for record in self.notices.records:
            if record["at"] < now - fleet_pulse.WINDOW_MS:
                continue
            current = self._notice_current(record)
            if current is not None:
                result.append(
                    {
                        "kind": "idle_stop",
                        "at": record["at"],
                        "title": "Stopped after 30 minutes idle",
                        "session_key": record["key"],
                        "notice_id": record["id"],
                        **current,
                    }
                )
        return result

    def validate_resume(self, key: str, notice_id: Any) -> None:
        record = next(
            (r for r in self.notices.records if r["key"] == key and r["id"] == notice_id), None
        )
        current = self._notice_current(record) if record else None
        if not record or not current or not current["can_resume"]:
            raise APIError(409, "This idle-stop update is no longer current. Check the session.")
        if self.server.history.session_id_for(key) != record["native_id"]:
            raise APIError(409, "The conversation changed. Check the session before resuming.")

    @staticmethod
    def stamp(sup: Any) -> tuple[float, int, float]:
        return (sup._last_input, sup.last_owner_input_ms, sup._last_output)

    def blocked(self, key: str, sup: Any, *, full: bool = False) -> str | None:
        s = self.server
        if not self.available:
            return "Idle stopping is not enabled in this installation"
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
        if self.notices.error:
            return "Idle-stop updates could not be read; kept running"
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
            if not await asyncio.to_thread(scheduled_work_clear, s.history.path, key):
                self.clocks.pop(key, None)
                self.reasons[key] = "Scheduled work may still be pending; kept running"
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
            if not stopped or await asyncio.to_thread(getattr, sup, "running"):
                return False
            event = s.bus.publish(
                {
                    "event_type": events.NOTIFICATION,
                    "session_key": key,
                    "lifecycle": "stopped",
                    "notification_type": "idle_stop",
                },
                require_persistence=True,
            )
            await self.notices.add(event, identity["native_id"])
            self.reasons[key] = "Stopped after 30 minutes idle; use Resume to continue"
            return True

    async def loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            if not self.available:
                self.clocks.clear()
                continue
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
