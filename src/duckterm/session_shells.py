"""Owner-only sibling shells. Never register an agent supervisor or capture pipe."""

from __future__ import annotations

import asyncio
import os
import pwd
import re
import shlex
import subprocess
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.agents import tmux, tmux_stream
from duckterm.core.session_api import APIError
from duckterm.helpers.runtime import module_command

if TYPE_CHECKING:
    from duckterm.server import Server


def target_for(key: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", key) or key in {".", ".."} or key.endswith("-sh"):
        raise APIError(400, "Invalid or reserved session key")
    return tmux.target_for(key) + "-sh"


def _missing(error: str) -> bool:
    return any(
        text in error
        for text in (
            "can't find session",
            "can't find pane",
            "can't find window",
            "no server running",
            "no current target",
            "No such file or directory",
        )
    )


MAX_SHELLS = 8


def inspect_shell(key: str, shell_id: str | None = None) -> dict[str, Any]:
    target = target_for(key)
    if shell_id is not None and not re.fullmatch(r"[0-9]{1,10}", shell_id):
        raise APIError(400, "Invalid shell identifier")
    ok, error = tmux._tmux("has-session", "-t", "=" + target)
    if not ok:
        if _missing(error):
            return {"open": False, "confirmation_required": False, "foreground": None}
        raise APIError(503, "Shell host unavailable: " + error.strip())
    ok, result = tmux._tmux(
        "display-message",
        "-p",
        "-t",
        "=" + target + (":@" + shell_id if shell_id is not None else ":^"),
        "#{pane_id}\t#{pane_pid}\t#{pane_tty}\t#{pane_current_command}\t#{@duckterm_owner_shell}"
        "\t#{window_id}\t#{pane_current_path}\t#{@duckterm_shell_label}\t#{session_name}",
    )
    if not ok:
        if _missing(result):
            return {"open": False, "confirmation_required": False, "foreground": None}
        raise APIError(503, "Shell host unavailable: " + result.strip())
    fields = result.rstrip("\n").split("\t")
    if len(fields) != 9 or fields[4] != key or fields[8] != target:
        raise APIError(409, "The shell target is occupied by an unrecognized terminal")
    pane, pid, _tty, command, _, window, cwd, label, _session = fields
    if not re.fullmatch(r"@\d+", window) or (shell_id is not None and window != "@" + shell_id):
        raise APIError(503, "Cannot determine shell window identity")
    if not re.fullmatch(r"%\d+", pane):
        raise APIError(503, "Cannot determine shell pane identity")
    ok, shell = tmux._tmux(
        "show-option", "-wqv", "-t", "=" + target + ":" + window, "@duckterm_owner_shell_binary"
    )
    if not ok or not shell.strip():
        ok, shell = tmux._tmux(
            "show-option", "-qv", "-t", "=" + target + ":^", "@duckterm_owner_shell_binary"
        )
    foreground_group = None
    busy = True  # unknown foreground state requires confirmation
    if ok:
        try:
            # macOS tcgetpgrp rejects a tty that is not our controlling tty.
            # ps exposes the shell and foreground groups on both Darwin/Linux.
            groups = subprocess.run(
                ["ps", "-o", "pgid=", "-o", "tpgid=", "-p", pid],
                capture_output=True,
                text=True,
                timeout=2,
                check=True,
            ).stdout.split()
            shell_group, foreground_group = map(int, groups)
            shell_name = Path(shell.strip()).name
            names = {shell_name, "-" + shell_name}
            if shell_name == "sh":
                names.update({"bash", "dash", "ksh"})
            busy = foreground_group <= 0 or foreground_group != shell_group or command not in names
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return {
        "open": True,
        "pane_id": pane,
        "id": window[1:],
        "name": label,
        "cwd": cwd,
        "foreground": command or "unknown process",
        "confirmation_required": busy,
        "confirmation_token": f"{pane}:{foreground_group}:{command}",
    }


def _shell_command() -> tuple[str, str]:
    shell = os.environ.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
    if not os.path.isabs(shell) or not os.access(shell, os.X_OK):
        raise APIError(503, "The owner's configured shell is unavailable")
    return shell, "exec " + shlex.join(module_command("duckterm.helpers.owner_shell", shell))


def _spawn(key: str, cwd: str) -> None:
    shell, command = _shell_command()
    tmux.spawn(
        key + "-sh",
        command,
        cwd,
        session_options={"@duckterm_owner_shell": key, "@duckterm_owner_shell_binary": shell},
    )


def inspect_shells(key: str) -> dict[str, Any]:
    first = inspect_shell(key)
    if not first["open"]:
        return {**first, "shells": []}
    ok, result = tmux._tmux("list-windows", "-t", "=" + target_for(key), "-F", "#{window_id}")
    if not ok:
        raise APIError(503, "Could not list companion shells")
    shells: list[dict[str, Any]] = []
    for window in result.splitlines():
        if not re.fullmatch(r"@\d+", window):
            raise APIError(503, "Invalid companion shell identity")
        row = inspect_shell(key, window[1:])
        if row["open"]:
            if not row["name"]:
                row["name"] = "Shell " + str(len(shells) + 1)
            shells.append(row)
    return {
        **(
            shells[0]
            if shells
            else {"open": False, "confirmation_required": False, "foreground": None}
        ),
        "shells": shells,
    }


def _spawn_window(key: str, cwd: str, names: set[str]) -> str:
    shell, command = _shell_command()
    number = next(n for n in range(1, MAX_SHELLS + 2) if f"Shell {n}" not in names)
    # Detached windows never steal the foreground agent/shell viewer.
    ok, result = tmux._tmux(
        "new-window",
        "-d",
        "-P",
        "-F",
        "#{window_id}",
        "-t",
        "=" + target_for(key) + ":",
        "-c",
        cwd,
        command,
    )
    window = result.strip()
    if not ok or not re.fullmatch(r"@\d+", window):
        raise APIError(503, "Could not create companion shell")
    target = "=" + target_for(key) + ":" + window
    for option, value in [
        ("@duckterm_shell_label", f"Shell {number}"),
        ("@duckterm_owner_shell_binary", shell),
    ]:
        if not tmux._tmux("set-window-option", "-t", target, option, value)[0]:
            tmux._tmux("kill-window", "-t", target)
            raise APIError(503, "Could not configure companion shell")
    return window[1:]


class ShellTerminal:
    def __init__(self, pane: str) -> None:
        self.pane = pane

    def subscribe_bytes(self) -> AsyncGenerator[bytes, None]:
        return tmux_stream.stream(self.pane)

    async def write(self, data: bytes) -> None:
        if len(data) > 64 * 1024:
            raise ValueError("Shell input frame exceeds 64 KiB")
        if not await asyncio.to_thread(tmux.send_raw, self.pane, data):
            raise ValueError("Shell is closed")

    def resize(self, cols: int, rows: int) -> bool:
        return tmux.resize_window(self.pane, min(500, max(1, cols)), min(300, max(1, rows)))


class SessionShells:
    def __init__(self, server: Server) -> None:
        self.server = server
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, key: str) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def eligible(self, key: str) -> dict[str, Any]:
        target_for(key)
        row = self.server.history.session(key)
        if row is None:
            raise APIError(404, "Session is unavailable on this host")
        if not row.get("launched") or row.get("heartbeat"):
            raise APIError(409, "Shells require a DuckTerm-owned terminal")
        if row.get("state") in {"archived", "merged"} or self.server.archives.pending(key):
            raise APIError(409, "Session is archived, merged or awaiting archive")
        return row

    async def status(self, key: str) -> dict[str, Any]:
        self.eligible(key)
        if not await asyncio.to_thread(tmux.has_tmux):
            raise APIError(503, "Shell unavailable: tmux is not installed on this host")
        return await asyncio.to_thread(inspect_shells, key)

    async def open(self, key: str, *, create: bool = False) -> dict[str, Any]:
        async with self.lock(key):
            row = self.eligible(key)
            status = await self.status(key)
            if status["open"] and not create:
                return status
            if len(status.get("shells", [])) >= MAX_SHELLS:
                raise APIError(409, "Each agent can have up to eight companion shells")
            cwd = str(row.get("worktree_path") or row.get("cwd") or "")
            if not cwd or not await asyncio.to_thread(Path(cwd).is_dir):
                raise APIError(409, "The session's project folder is unavailable")
            self.eligible(key)

            # Finish a spawn even if the requesting HTTP task is cancelled.
            # Archive/delete share this lock, so they cannot miss an in-flight shell.
            async def spawn() -> str | None:
                if status["open"]:
                    return await asyncio.to_thread(
                        _spawn_window, key, cwd, {s["name"] for s in status["shells"]}
                    )
                await asyncio.to_thread(_spawn, key, cwd)
                return None

            task = asyncio.create_task(spawn())
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            result = await self.status(key)
            created = task.result()
            if created is not None:
                result["selected_id"] = created
            elif result.get("id"):
                result["selected_id"] = result["id"]
            return result

    async def rename(self, key: str, shell_id: str, name: str) -> dict[str, Any]:
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 32
            or any(ord(c) < 32 or ord(c) == 127 for c in name)
        ):
            raise APIError(400, "Shell names must contain 1–32 printable characters")
        async with self.lock(key):
            self.eligible(key)
            status = await asyncio.to_thread(inspect_shell, key, shell_id)
            if not status["open"]:
                raise APIError(404, "Shell is closed")
            name = name.strip()
            siblings = (await self.status(key))["shells"]
            if any(s["id"] != shell_id and s["name"] == name for s in siblings):
                raise APIError(409, "Another shell already uses this name")
            ok, _ = await asyncio.to_thread(
                tmux._tmux,
                "set-window-option",
                "-t",
                "=" + target_for(key) + ":@" + shell_id,
                "@duckterm_shell_label",
                name.strip(),
            )
            if not ok:
                raise APIError(503, "Could not rename shell")
            return await self.status(key)

    async def close(
        self,
        key: str,
        *,
        shell_id: str | None = None,
        force: bool = False,
        expected: str | None = None,
    ) -> dict[str, Any]:
        async with self.lock(key):
            self.eligible(key)
            status = await asyncio.to_thread(inspect_shell, key, shell_id)
            if (
                status["open"]
                and status["confirmation_required"]
                and (not force or expected != status["confirmation_token"])
            ):
                return {**status, "closed": False, "confirmation_required": True}
            if status["open"]:
                ok, _ = await asyncio.to_thread(
                    tmux._tmux, "kill-window", "-t", "=" + target_for(key) + ":@" + status["id"]
                )
                if not ok:
                    raise APIError(503, "Could not close companion shell")
            return {**(await self.status(key)), "closed": True}

    async def destroy(self, key: str) -> None:
        """Caller holds the lifecycle lock; only archive/delete bypass confirmation."""
        try:
            target_for(key)
        except APIError:
            # Keys predating this API may not qualify for a sibling shell.
            # They still need ordinary agent archive/delete cleanup.
            return
        if not await asyncio.to_thread(tmux.has_tmux):
            return
        try:
            status = await asyncio.to_thread(inspect_shell, key)
        except APIError as exc:
            if exc.status == 409:
                # A legacy agent can occupy the derived name. Shell cleanup
                # must neither kill it nor prevent the parent agent's deletion.
                return
            raise
        if status["open"] and not await asyncio.to_thread(tmux.kill_session, "=" + target_for(key)):
            raise APIError(503, "Could not close the session shell")

    async def terminal(self, key: str, shell_id: str | None = None) -> ShellTerminal:
        async with self.lock(key):
            self.eligible(key)
            status = await asyncio.to_thread(inspect_shell, key, shell_id)
            if not status["open"]:
                raise APIError(404, "Shell is closed; open it before attaching")
            return ShellTerminal(status["pane_id"])
