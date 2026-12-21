"""Optional macOS/BSD file notifications; callers retain a polling fallback."""

import asyncio
import contextlib
import select
from typing import Any


class FileWakeup:
    """Watch an open inode before reading it, so EOF cannot race the next write."""

    def __init__(self, fd: int) -> None:
        self.loop = asyncio.get_running_loop()
        self.ready = asyncio.Event()
        self.queue: Any = None
        factory = getattr(select, "kqueue", None)
        if factory is None:
            return
        try:
            self.queue = factory()
            # These APIs exist only on the platforms offering kqueue.
            vnode: Any = select
            self.queue.control(
                [
                    vnode.kevent(
                        fd,
                        filter=vnode.KQ_FILTER_VNODE,
                        flags=vnode.KQ_EV_ADD | vnode.KQ_EV_CLEAR,
                        fflags=(
                            vnode.KQ_NOTE_WRITE
                            | vnode.KQ_NOTE_EXTEND
                            | vnode.KQ_NOTE_RENAME
                            | vnode.KQ_NOTE_DELETE
                            | vnode.KQ_NOTE_REVOKE
                        ),
                    )
                ],
                0,
                0,
            )
            self.loop.add_reader(self.queue.fileno(), self._notify)
        except (OSError, ValueError, NotImplementedError):
            self.close()

    def _notify(self) -> None:
        try:
            self.queue.control(None, 8, 0)
        except OSError:
            self.close()
        self.ready.set()

    def reset(self) -> None:
        # Clear BEFORE the caller reads, never after EOF or an awaited probe.
        self.ready.clear()

    async def wait(self, timeout: float, fallback: float) -> None:
        if self.queue is None:
            await asyncio.sleep(min(timeout, fallback))
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.ready.wait(), timeout)

    def close(self) -> None:
        if self.queue is not None:
            with contextlib.suppress(OSError, NotImplementedError):
                self.loop.remove_reader(self.queue.fileno())
            self.queue.close()
            self.queue = None
