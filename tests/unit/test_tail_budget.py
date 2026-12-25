"""Continuous terminal output must leave room for other sessions and requests."""

import asyncio
import os
import select
from pathlib import Path
from types import SimpleNamespace

import pytest

from duckterm.agents import tmux
from duckterm.core import events
from duckterm.core.eventbus import EventBus
from duckterm.core.orchestrator import _TAIL_TICK_BYTES, SessionSupervisor
from duckterm.runtimes.claude_code import ClaudeCodeRuntime
from duckterm.runtimes.generic import GenericRuntime


def supervisor(tmp_path, runtime=None):
    sup = SessionSupervisor(
        bus=EventBus(),
        runtime=runtime or GenericRuntime("cat"),
        session_key="test-budget",
        cwd=str(tmp_path),
        extra={"test": True},
    )
    sup._tmux_target = "rd_test-budget"
    sup._pipe_path = str(tmp_path / "pane.log")
    return sup


def test_large_output_yields_between_bounded_ticks_without_losing_bytes(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        data = b"line\r\n" * (_TAIL_TICK_BYTES // 2)
        Path(sup._pipe_path).write_bytes(data)
        delivered = []
        sleeps = []
        monkeypatch.setattr(sup, "_record_bytes", delivered.append)
        monkeypatch.setattr(tmux, "session_exists", lambda target: False)
        original_sleep = asyncio.sleep

        async def sleep(delay):
            sleeps.append((delay, sum(map(len, delivered))))
            await original_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", sleep)
        await sup._tail_pipe()
        assert b"".join(delivered) == data
        assert sleeps[0] == (0, _TAIL_TICK_BYTES)
        assert len(sleeps) >= 2
        assert all(
            b[1] - a[1] <= _TAIL_TICK_BYTES for a, b in zip(sleeps, sleeps[1:], strict=False)
        )

    asyncio.run(scenario())


def test_liveness_is_not_spawned_on_every_empty_poll(tmp_path, monkeypatch):
    async def scenario():
        # Exercise the portable fallback after constructing the real event loop.
        monkeypatch.setattr("duckterm.helpers.file_wakeup.select.kqueue", None, raising=False)
        sup = supervisor(tmp_path)
        Path(sup._pipe_path).write_bytes(b"")
        loop = asyncio.get_running_loop()
        clock = [100.0]
        monkeypatch.setattr(loop, "time", lambda: clock[0])
        sup._last_input = clock[0]
        probes = []
        sleeps = []

        def exists(target):
            probes.append(clock[0])
            return len(probes) < 3

        original_sleep = asyncio.sleep

        async def sleep(delay):
            sleeps.append(delay)
            clock[0] += delay
            await original_sleep(0)

        monkeypatch.setattr(tmux, "session_exists", exists)
        monkeypatch.setattr(asyncio, "sleep", sleep)
        await sup._tail_pipe()
        assert len(sleeps) >= 80
        assert len(probes) == 3
        assert all(b - a >= 1.0 for a, b in zip(probes, probes[1:], strict=False))

    asyncio.run(scenario())


def test_rotation_follows_new_inode_and_keeps_raw_byte_order(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.write_bytes(b"old\r\n")
        probes = []

        def exists(target):
            probes.append(target)
            if len(probes) == 1:
                path.rename(tmp_path / "previous.log")
                path.write_bytes(b"new\r\n")
                return True
            return False

        monkeypatch.setattr(tmux, "session_exists", exists)
        await sup._tail_pipe()
        assert b"".join(sup._byte_tail) == b"old\r\nnew\r\n"

    asyncio.run(scenario())


def test_hook_screen_scans_are_bounded_but_last_prompt_is_not_lost(tmp_path, monkeypatch):
    sup = supervisor(tmp_path, ClaudeCodeRuntime())
    scans = []
    monkeypatch.setattr(sup.runtime, "detect_state", lambda output: scans.append(output))
    for tick in range(100):
        for _ in range(200):
            sup._observe_output("spinner repaint\n")
        sup._scan_pending_output(tick * 0.025)
    assert len(scans) <= 10
    assert all(len(screen) <= 32 * 2048 for screen in scans)
    sup._observe_output("❯ final waiting prompt\n")
    sup._scan_pending_output(2.75)
    assert "final waiting prompt" in scans[-1]
    assert len(sup._output) == 2000


def test_generic_protocol_preserves_each_tool_and_state(tmp_path, monkeypatch):
    sup = supervisor(tmp_path)
    emitted = []
    monkeypatch.setattr(sup, "_emit", lambda event, **fields: emitted.append((event, fields)))
    for line in ["[tool] Read\n", "[idle]\n", "[waiting] question\n", "[busy]\n"]:
        sup._observe_output(line)
    assert emitted == [
        (events.PRE_TOOL_USE, {"tool_name": "Read"}),
        (events.STOP, {}),
        (events.NOTIFICATION, {}),
        (events.PRE_TOOL_USE, {}),
    ]


def test_pty_pending_prompt_is_scanned_without_more_output(tmp_path, monkeypatch):
    import os

    async def scenario():
        sup = supervisor(tmp_path, ClaudeCodeRuntime())
        read_fd, write_fd = os.pipe()

        async def finish():
            pass

        monkeypatch.setattr(sup, "_finish", finish)
        task = asyncio.create_task(sup._pump(read_fd))
        try:
            os.write(write_fd, b"initial output\n")
            await asyncio.sleep(0.03)
            # An actual dialog drives Waiting; the ordinary input arrow does not.
            dialog = "│ Do you want to proceed?\n│ ❯ 1. Yes\n".encode()
            os.write(write_fd, dialog)
            async with asyncio.timeout(1):
                while sup._state != "waiting":
                    await asyncio.sleep(0.01)
            assert b"".join(sup._byte_tail) == b"initial output\n" + dialog
        finally:
            os.close(write_fd)
            await task

    asyncio.run(scenario())


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="requires vnode notifications")
def test_idle_tail_waits_for_write_and_cleans_up_on_cancel(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.touch()
        reads = []
        opened = []
        original_open = Path.open

        class Reader:
            def __init__(self, fh):
                self.fh = fh

            def read(self, size):
                reads.append(size)
                return self.fh.read(size)

            def fileno(self):
                return self.fh.fileno()

            def close(self):
                self.fh.close()

        def open_file(file, *args, **kwargs):
            fh = original_open(file, *args, **kwargs)
            if file == path and args == ("rb",):
                opened.append(fh)
                return Reader(fh)
            return fh

        monkeypatch.setattr(Path, "open", open_file)
        monkeypatch.setattr(tmux, "session_exists", lambda target: True)
        # Keep periodic liveness out of this observation window.
        monkeypatch.setattr("duckterm.core.orchestrator._TAIL_LIVENESS_INTERVAL", 10)
        task = asyncio.create_task(sup._tail_pipe())
        try:
            async with asyncio.timeout(2):
                while not reads:
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.3)
            assert len(reads) == 1
            with original_open(path, "ab") as output:
                output.write(b"woke on output\r\n")
            async with asyncio.timeout(0.5):
                while not sup._byte_tail:
                    await asyncio.sleep(0.01)
            assert b"".join(sup._byte_tail) == b"woke on output\r\n"
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert all(fh.closed for fh in opened)

    asyncio.run(scenario())


def test_tail_pending_prompt_is_scanned_without_more_output(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path, ClaudeCodeRuntime())
        path = Path(sup._pipe_path)
        path.write_bytes(b"initial output\n")
        monkeypatch.setattr(tmux, "session_exists", lambda target: True)
        task = asyncio.create_task(sup._tail_pipe())
        try:
            await asyncio.sleep(0.03)
            with path.open("ab") as output:
                output.write("│ Do you want to proceed?\n│ ❯ 1. Yes\n".encode())
            async with asyncio.timeout(0.7):
                while sup._state != "waiting":
                    await asyncio.sleep(0.01)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="requires vnode notifications")
def test_rotation_replacement_created_after_notification_is_not_delayed(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.write_bytes(b"old\r\n")
        monkeypatch.setattr(tmux, "session_exists", lambda target: True)
        monkeypatch.setattr("duckterm.core.orchestrator._TAIL_LIVENESS_INTERVAL", 10)
        task = asyncio.create_task(sup._tail_pipe())
        try:
            async with asyncio.timeout(2):
                while not sup._byte_tail:
                    await asyncio.sleep(0.01)
            path.rename(tmp_path / "previous.log")
            await asyncio.sleep(0.05)
            path.write_bytes(b"new\r\n")
            async with asyncio.timeout(0.5):
                while b"new\r\n" not in b"".join(sup._byte_tail):
                    await asyncio.sleep(0.01)
            assert b"".join(sup._byte_tail) == b"old\r\nnew\r\n"
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())


def test_two_rotations_drain_previous_before_current(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.write_bytes(b"first\r\n")
        delivered = []

        def record(chunk):
            delivered.append(chunk)
            if len(delivered) == 1:
                path.replace(path.with_suffix(".previous"))
                path.write_bytes(b"middle\r\n")
                path.replace(path.with_suffix(".previous"))
                path.write_bytes(b"last\r\n")

        monkeypatch.setattr(sup, "_record_bytes", record)
        monkeypatch.setattr(tmux, "session_exists", lambda target: False)
        await sup._tail_pipe()
        assert b"".join(delivered) == b"first\r\nmiddle\r\nlast\r\n"

    asyncio.run(scenario())


@pytest.mark.parametrize("rotations", [0, 1, 2])
def test_recreated_log_does_not_replay_stale_previous(tmp_path, monkeypatch, rotations):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        previous = path.with_suffix(".previous")
        previous.write_bytes(b"stale\r\n")
        path.write_bytes(b"first\r\n")
        delivered = []
        middle = [b"middle-1\r\n", b"middle-2\r\n"][:rotations]

        def record(chunk):
            delivered.append(chunk)
            if len(delivered) == 1 and rotations:
                for data in middle:
                    path.replace(previous)
                    path.write_bytes(data)
            elif chunk == (middle[-1] if middle else b"first\r\n"):
                # Like a same-key relaunch: replace current without rotating it.
                replacement = tmp_path / "replacement"
                replacement.write_bytes(b"last\r\n")
                replacement.replace(path)
            elif chunk == b"last\r\n":
                # Bound the old implementation's alternating stale replay.
                previous.unlink(missing_ok=True)

        monkeypatch.setattr(sup, "_record_bytes", record)
        monkeypatch.setattr(tmux, "session_exists", lambda target: False)
        await sup._tail_pipe()
        assert b"".join(delivered) == b"first\r\n" + b"".join(middle) + b"last\r\n"

    asyncio.run(scenario())


@pytest.mark.parametrize("observed_rotation", [False, True])
def test_reused_retained_inode_does_not_skip_new_output(tmp_path, monkeypatch, observed_rotation):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        previous = path.with_suffix(".previous")
        previous.write_bytes(b"stale\r\n")
        path.write_bytes(b"first\r\n")
        old = (path if observed_rotation else previous).stat()
        real_fstat = os.fstat
        reused = None
        delivered = []

        def fstat(fd):
            stat = real_fstat(fd)
            if stat.st_ino == reused:
                # Model ext4/tmpfs reusing an inode after an older retained
                # generation was unlinked. The new generation has a new ctime.
                return SimpleNamespace(
                    st_dev=old.st_dev, st_ino=old.st_ino, st_ctime_ns=old.st_ctime_ns + 1
                )
            return stat

        def record(chunk):
            nonlocal reused
            delivered.append(chunk)
            if observed_rotation and chunk == b"first\r\n":
                path.replace(previous)
                path.write_bytes(b"second\r\n")
            elif chunk == (b"second\r\n" if observed_rotation else b"first\r\n"):
                path.replace(previous)
                path.write_bytes(b"middle\r\n")
                reused = path.stat().st_ino
                path.replace(previous)
                path.write_bytes(b"last\r\n")

        monkeypatch.setattr(os, "fstat", fstat)
        monkeypatch.setattr(sup, "_record_bytes", record)
        monkeypatch.setattr(tmux, "session_exists", lambda target: False)
        await sup._tail_pipe()
        prefix = b"first\r\nsecond\r\n" if observed_rotation else b"first\r\n"
        assert b"".join(delivered) == prefix + b"middle\r\nlast\r\n"

    asyncio.run(scenario())


def test_replacement_disappearing_during_open_does_not_end_capture(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.write_bytes(b"first\r\n")
        delivered = []
        real_open = Path.open
        opens = 0

        def open_file(file, *args, **kwargs):
            nonlocal opens
            if file == path and args == ("rb",):
                opens += 1
                if opens == 2:
                    raise FileNotFoundError("replacement rotated between stat and open")
            return real_open(file, *args, **kwargs)

        def record(chunk):
            delivered.append(chunk)
            if len(delivered) == 1:
                path.replace(path.with_suffix(".previous"))
                path.write_bytes(b"last\r\n")

        monkeypatch.setattr(Path, "open", open_file)
        monkeypatch.setattr(sup, "_record_bytes", record)
        monkeypatch.setattr(tmux, "session_exists", lambda target: False)
        await sup._tail_pipe()
        assert b"".join(delivered) == b"first\r\nlast\r\n"

    asyncio.run(scenario())


def test_missing_path_backs_off_after_short_rotation_grace(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.write_bytes(b"")
        loop = asyncio.get_running_loop()
        clock = [100.0]
        monkeypatch.setattr(loop, "time", lambda: clock[0])
        waits = []
        real_sleep = asyncio.sleep

        class Wakeup:
            def __init__(self, fd):
                pass

            def reset(self):
                pass

            def close(self):
                pass

            async def wait(self, timeout, fallback):
                waits.append((clock[0], min(timeout, fallback)))
                clock[0] += min(timeout, fallback)
                await real_sleep(0)

        def exists(target):
            if path.exists():
                path.rename(path.with_suffix(".previous"))
            return clock[0] < 104.0

        monkeypatch.setattr("duckterm.core.orchestrator.FileWakeup", Wakeup)
        monkeypatch.setattr(tmux, "session_exists", exists)
        await sup._tail_pipe()
        steady = [delay for at, delay in waits if 102.0 <= at < 104.0]
        assert steady and max(steady) >= 0.19
        assert len(steady) <= 14

    asyncio.run(scenario())


def test_portable_reader_polls_promptly_before_its_first_output(tmp_path, monkeypatch):
    async def scenario():
        sup = supervisor(tmp_path)
        path = Path(sup._pipe_path)
        path.write_bytes(b"")
        waits = []
        original_sleep = asyncio.sleep
        monkeypatch.setattr("duckterm.helpers.file_wakeup.select.kqueue", None, raising=False)
        monkeypatch.setattr(tmux, "session_exists", lambda target: True)

        async def sleep(delay):
            waits.append(delay)
            await original_sleep(0)
            raise asyncio.CancelledError

        monkeypatch.setattr(asyncio, "sleep", sleep)
        with pytest.raises(asyncio.CancelledError):
            await sup._tail_pipe()
        assert waits == [0.025]

    asyncio.run(scenario())
