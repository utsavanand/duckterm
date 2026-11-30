"""Phone replies against a real tmux pane: menus before and after the paste.

From main-qa-2's #602 probe. The pane runs a raw terminal that draws whatever
screen.txt holds and records every byte it receives.
"""

import asyncio
import time

import pytest
from tests.runtime import test_ducky_message_integration as f

from duckterm.mobile import delivery
from duckterm.mobile.messages import menu_visible
from duckterm.runtimes.claude_code import ClaudeCodeRuntime
from duckterm.runtimes.codex import CodexRuntime

CODEX_MENU = (
    "Would you like to run the following command?\n"
    "  $ echo synthetic\n› 1. Yes, proceed (y)\n  2. No (esc)\n"
)
CLAUDE_MENU = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n"
CODEX_CHOICE = "? 1 question\nshift + ← to answer\n› \n"
TERMINAL = """import os, sys, tty, threading, time
from pathlib import Path
tty.setraw(0)
capture = os.open(sys.argv[1], os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
control = Path(sys.argv[1]).parent / 'screen.txt'
def draw():
    last = None
    while True:
        text = control.read_text() if control.exists() else '› '
        if text != last:
            os.write(1, ('\\x1b[2J\\x1b[H'+text).encode()); last = text
        time.sleep(0.005)
threading.Thread(target=draw,daemon=True).start()
Path(sys.argv[2]).touch()
while True:
    data = os.read(0,8192)
    if not data: break
    os.write(capture,data)
"""
PASTE = b"\x1b[200~Synthetic reply\x1b[201~"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(f, "TERMINAL", TERMINAL)
    yield from f.app.__wrapped__(tmp_path, monkeypatch)


def runtime_for(name):
    return CodexRuntime() if name == "codex" else ClaudeCodeRuntime()


def show(app, text, runtime):
    app["supervisor"].runtime = runtime
    (app["root"] / "screen.txt").write_text(text)
    f.wait_until(lambda: text.splitlines()[0].rstrip() in delivery.screen(app["target"]))


@pytest.mark.parametrize(
    "runtime,display,kind,state,expected",
    [
        ("codex", CODEX_MENU, "question", "waiting", "queued"),
        ("claude", CLAUDE_MENU, "question", "waiting", "queued"),
        ("codex", CODEX_CHOICE, "question", "waiting", "queued"),
        ("codex", "› ", "choice", "waiting", "queued"),
        ("codex", "› ", None, "waiting", "queued"),
        ("codex", "› ", "question", "waiting", "delivered"),
        ("claude", "❯ ", "question", "waiting", "delivered"),
        ("codex", "› ", None, "idle", "delivered"),
        ("claude", "❯ ", None, "idle", "delivered"),
    ],
)
def test_real_terminal_before_paste(app, runtime, display, kind, state, expected):
    async def exercise(request):
        payload, row = await f.accepted(app, request, text="Synthetic reply")
        if kind:
            app["server"].relay.add(
                {"session_key": "phone-test", "kind": kind, "question": "Proceed?"}
            )
        app["server"].history.set_state("phone-test", state, now=int(time.time() * 1000))
        show(app, display, runtime_for(runtime))
        await app["service"].attempt(row)
        receipt = await app["service"].lookup(app["device"], payload["request_id"])
        assert receipt["status"] == expected
        if expected == "delivered":
            await asyncio.to_thread(
                f.wait_until, lambda: app["capture"].read_bytes() == PASTE + b"\r"
            )
        else:
            assert app["capture"].read_bytes() == b""

    asyncio.run(f.with_bridge(app, exercise))


@pytest.mark.parametrize("runtime", ["codex", "claude"])
@pytest.mark.parametrize("initial_state", ["idle", "waiting"])
def test_permission_appearing_after_paste_never_gets_enter(
    app, monkeypatch, runtime, initial_state
):
    async def exercise(request):
        payload, row = await f.accepted(app, request, text="Synthetic reply")
        app["server"].relay.add(
            {"session_key": "phone-test", "kind": "question", "question": "Proceed?"}
        )
        app["server"].history.set_state("phone-test", initial_state, now=int(time.time() * 1000))
        codex = runtime == "codex"
        show(app, "› " if codex else "❯ ", runtime_for(runtime))
        original = delivery.write
        loop = asyncio.get_running_loop()

        async def waiting():
            app["server"].history.set_state("phone-test", "waiting", now=int(time.time() * 1000))

        def write(target, data):
            original(target, data)
            if data.startswith(b"\x1b[200~"):
                asyncio.run_coroutine_threadsafe(waiting(), loop).result(timeout=1)
                show(app, CODEX_MENU if codex else CLAUDE_MENU, app["supervisor"].runtime)

        monkeypatch.setattr(delivery, "write", write)
        await app["service"].attempt(row)
        await asyncio.sleep(0.05)
        assert app["capture"].read_bytes() == PASTE
        receipt = await app["service"].lookup(app["device"], payload["request_id"])
        assert receipt["status"] == "unknown"

    asyncio.run(f.with_bridge(app, exercise))


@pytest.mark.parametrize(
    "screen,text,expected",
    [
        (CLAUDE_MENU, "yes", True),
        (CODEX_MENU, "yes", True),
        ("❯ 1. Yes\n", "yes", False),  # one option is not a menu
        ("❯ 1. ship it\n  2. then tag\n", "1. ship it\n2. then tag", False),
        ("❯ Synthetic reply\n", "Synthetic reply", False),
        ("❯ \n", "Synthetic reply", False),
    ],
)
def test_menu_visible(screen, text, expected):
    assert menu_visible(screen, text) is expected
