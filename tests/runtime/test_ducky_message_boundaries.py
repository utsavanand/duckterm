"""Phone replies against a real tmux pane: menus before and after the paste.

From main-qa-2's #602 probe. The pane runs a raw terminal that draws whatever
screen.txt holds and records every byte it receives.
"""

import asyncio
import time

import pytest
from tests.runtime import test_ducky_message_integration as f

from duckterm.mobile import delivery
from duckterm.mobile.messages import menu_visible, pasted_into_prompt
from duckterm.runtimes.claude_code import ClaudeCodeRuntime
from duckterm.runtimes.codex import CodexRuntime

CODEX_MENU = (
    "Would you like to run the following command?\n"
    "  $ echo synthetic\n› 1. Yes, proceed (y)\n  2. No (esc)\n"
)
CLAUDE_MENU = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n"
CODEX_CHOICE = "? 1 question\nshift + ← to answer\n› \n"
# Draws screen.txt; a bracketed paste shows on an empty input line ("❯"/"›"),
# as a real agent's input box does, until screen.txt changes.
TERMINAL = """import os, sys, tty, threading, time
from pathlib import Path
tty.setraw(0)
capture = os.open(sys.argv[1], os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
control = Path(sys.argv[1]).parent / 'screen.txt'
typed = ''
def render(text):
    lines = text.split('\\n')
    for i, line in enumerate(lines):
        if typed and line.strip() in ('❯', '›'):
            lines[i] = line.rstrip() + ' ' + typed
    return '\\r\\n'.join(lines)
def draw():
    last = None
    while True:
        text = control.read_text() if control.exists() else '› '
        if (text, typed) != last:
            os.write(1, ('\\x1b[2J\\x1b[H' + render(text)).encode()); last = (text, typed)
        time.sleep(0.005)
threading.Thread(target=draw,daemon=True).start()
Path(sys.argv[2]).touch()
received = b''
while True:
    data = os.read(0,8192)
    if not data: break
    os.write(capture,data)
    received += data
    if b'\\x1b[201~' in received:
        typed = received.split(b'\\x1b[200~')[-1].split(b'\\x1b[201~')[0].decode()
"""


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
                f.wait_until,
                lambda: app["capture"].read_bytes() == b"\x1b[200~Synthetic reply\x1b[201~\r",
            )
        else:
            assert app["capture"].read_bytes() == b""

    asyncio.run(f.with_bridge(app, exercise))


@pytest.mark.parametrize("text", ["Synthetic reply", "1. Yes", "2. No"])
@pytest.mark.parametrize("runtime", ["codex", "claude"])
@pytest.mark.parametrize("initial_state", ["idle", "waiting"])
def test_permission_appearing_after_paste_never_gets_enter(
    app, monkeypatch, runtime, initial_state, text
):
    """QA's #602 races: a menu drawn after the paste, including when the reply is the
    text of one of its options."""

    async def exercise(request):
        payload, row = await f.accepted(app, request, text=text)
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
        assert app["capture"].read_bytes() == b"\x1b[200~" + text.encode() + b"\x1b[201~"
        receipt = await app["service"].lookup(app["device"], payload["request_id"])
        assert receipt["status"] == "unknown"

    asyncio.run(f.with_bridge(app, exercise))


@pytest.mark.parametrize("text", ["Synthetic reply", "1. Yes"])
@pytest.mark.parametrize("runtime", ["codex", "claude"])
def test_reply_at_a_still_prompt_is_submitted(app, runtime, text):
    async def exercise(request):
        payload, row = await f.accepted(app, request, text=text)
        app["server"].history.set_state("phone-test", "idle", now=int(time.time() * 1000))
        show(app, "› " if runtime == "codex" else "❯ ", runtime_for(runtime))
        await app["service"].attempt(row)
        receipt = await app["service"].lookup(app["device"], payload["request_id"])
        assert receipt["status"] == "delivered"

    asyncio.run(f.with_bridge(app, exercise))


@pytest.mark.parametrize(
    "screen,expected",
    [
        (CLAUDE_MENU, True),
        (CODEX_MENU, True),
        ("❯ 1. Yes\n", False),  # one numbered line is not a menu
        ("❯ Synthetic reply\n", False),
        ("❯ \n", False),
    ],
)
def test_menu_visible(screen, expected):
    assert menu_visible(screen) is expected


@pytest.mark.parametrize(
    "before,after,text,expected",
    [
        ("history\n❯ \n", "history\n❯ Synthetic reply\n", "Synthetic reply", True),
        # A long reply wraps; the box grows and the history scrolls up one line.
        ("one\ntwo\n❯ \n", "two\n❯ a long reply that\n  wraps\n", "a long reply that wraps", True),
        ("❯ \n", "❯ [Pasted text #1 +4 lines]\n", "a\nb\nc\nd\ne", True),
        ("history\n❯ \n", "history\n❯ \n", "Synthetic reply", False),  # nothing landed
        ("history\n❯ \n", "history\n❯ something else\n", "Synthetic reply", False),
        # A menu whose option equals the reply: new lines above, input line moved.
        ("history\n❯ \n", "history\nDo you want to proceed?\n❯ 1. Yes\n  2. No\n", "1. Yes", False),
        ("❯ \n", "Do you want to proceed?\n❯ 1. Yes\n  2. No\n", "1. Yes", False),
    ],
)
def test_pasted_into_prompt(before, after, text, expected):
    assert pasted_into_prompt("❯", before, after, text) is expected
