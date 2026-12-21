"""File events must wake tails without losing writes or leaking registrations."""

import asyncio
import select

import pytest

from duckterm.helpers.file_wakeup import FileWakeup


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="requires vnode notifications")
def test_write_before_wait_and_rotated_inode_notify(tmp_path):
    async def scenario():
        path = tmp_path / "pane.log"
        path.write_bytes(b"")
        with path.open("rb") as reader:
            wakeup = FileWakeup(reader.fileno())
            try:
                assert wakeup.queue is not None
                wakeup.reset()
                assert reader.read() == b""
                path.write_bytes(b"first")
                # The callback can run while the tail awaits its liveness probe.
                await asyncio.sleep(0.02)
                await asyncio.wait_for(wakeup.wait(10, 0.2), 0.5)
                assert reader.read() == b"first"
                wakeup.reset()
                path.rename(tmp_path / "old.log")
                await asyncio.wait_for(wakeup.wait(10, 0.2), 0.5)
            finally:
                descriptor = wakeup.queue.fileno()
                wakeup.close()
                assert not asyncio.get_running_loop().remove_reader(descriptor)
                wakeup.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("unavailable", [True, False])
def test_unavailable_or_failed_registration_uses_fallback(tmp_path, monkeypatch, unavailable):
    def fail():
        raise OSError("descriptor limit")

    async def scenario():
        monkeypatch.setattr(select, "kqueue", None if unavailable else fail, raising=False)
        path = tmp_path / "pane.log"
        path.touch()
        delays = []

        async def sleep(delay):
            delays.append(delay)

        monkeypatch.setattr(asyncio, "sleep", sleep)
        with path.open("rb") as reader:
            wakeup = FileWakeup(reader.fileno())
            assert wakeup.queue is None
            await wakeup.wait(1.0, 0.2)
            await wakeup.wait(0.01, 0.2)
            wakeup.close()
        assert delays == [0.2, 0.01]

    asyncio.run(scenario())


@pytest.mark.skipif(not hasattr(select, "kqueue"), reason="requires kqueue descriptors")
def test_failed_loop_registration_closes_queue(tmp_path, monkeypatch):
    async def scenario():
        path = tmp_path / "pane.log"
        path.touch()
        queue = select.kqueue()
        monkeypatch.setattr(select, "kqueue", lambda: queue)

        def unsupported(*args):
            raise NotImplementedError

        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "add_reader", unsupported)
        monkeypatch.setattr(loop, "remove_reader", unsupported)
        with path.open("rb") as reader:
            wakeup = FileWakeup(reader.fileno())
            assert wakeup.queue is None
            assert queue.closed

    asyncio.run(scenario())
