"""Tell this Mac's account phones when an agent needs the owner.

The relay sees only the kind of moment ("attention" or "finished"), which picks
its fixed fallback words. Which agent and why travel sealed under each phone's
own push key (sealed.py), so only that phone can read them; a phone that
hasn't sent a key yet gets the fixed words.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm.core import events
from duckterm.core.approvals import request_detail
from duckterm.core.relay import choices_from
from duckterm.memory_summary_input import redact
from duckterm.mobile import account, sealed
from duckterm.mobile.grants import Grants

if TYPE_CHECKING:
    from duckterm.server import Server

KINDS = {
    events.PERMISSION_REQUEST: "attention",
    events.NOTIFICATION: "attention",
    events.STOP: "finished",
}
# Claude's idle notice comes a minute after Stop already pushed "finished".
SILENT_NOTICES = {"idle_prompt"}
# Agents that finish within this window make one quiet push, sent when it closes.
# Each agent that needs the owner still gets its own, once per window.
QUIET_SECONDS = 30
# What a lock screen shows without cutting: a one-line title, a two-line body.
TITLE_CHARS = 30
REASON_CHARS = 90
CHOICE_CHARS = 40
CHOICES = 3
# How each moment arrives on the phone: an approval stops the agent, so it breaks
# through Focus; a finished turn waits quietly in Notification Center.
LEVELS = {"Approve": "time-sensitive", "Finished": "passive"}
# The sealed plaintext in UTF-8 bytes, name included: inside the relay's 2048-character
# sealed limit and well inside APNs' 4 KB payload whatever the script.
PLAINTEXT_BYTES = 1400
NAME_CHARS = 80

Send = Callable[[Path, list[str], str, dict[str, dict[str, str]]], None]


def _short(text: str, limit: int = REASON_CHARS) -> str:
    # Agent text can hold lone surrogates (a JSON "\ud800" in a tool input), which UTF-8
    # can't encode; they become "?" here, before anything is sealed.
    text = " ".join(text.encode("utf-8", "replace").decode().split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    # End on a whole word when one ends nearby; CJK text has no spaces to find.
    space = cut.rfind(" ", limit - 20)
    return (cut[:space] if space > 0 else cut).rstrip(" ,;:") + "…"


def _title(label: str, name: str) -> str:
    """ "Approve · ui-dev", cutting the agent's name so the title never wraps."""
    room = TITLE_CHARS - len(label) - 3
    if room < 4:
        return _short(label, TITLE_CHARS)
    return f"{label} · {_short(name, room)}"


_LANGUAGES = {
    "python": "Python",
    "python3": "Python",
    "node": "Node",
    "bash": "shell",
    "sh": "shell",
    "zsh": "shell",
    "ruby": "Ruby",
    "swift": "Swift",
}
_FILE = re.compile(
    r"[\w./-]*\w\.(?:md|py|swift|json|ts|tsx|js|yml|yaml|toml|sh|html|css|txt|sql)\b"
)


def _command(command: str) -> str:
    """A shell command as one short line: as typed when it fits, else what runs and on what."""
    lines = [line for line in command.strip().splitlines() if line.strip()]
    if len(lines) <= 1:
        # A lock screen is no place for a token the command carries.
        return _short("Run " + " ".join(redact(command).split()))
    program = command.split()[0].rsplit("/", 1)[-1]
    kind = f"{_LANGUAGES[program]} script" if program in _LANGUAGES else f"{program} command"
    files = list(dict.fromkeys(m.rsplit("/", 1)[-1] for m in _FILE.findall(command)))[:2]
    on = f" on {' and '.join(files)}" if files else ""
    return _short(f"Run a {len(lines)}-line {kind}{on}")


def _approval(tool_name: str, tool_input: dict[str, Any]) -> str:
    """What an approval would let the agent do, in one short sentence."""
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if tool_name in {"Edit", "MultiEdit", "NotebookEdit"} and path:
        return _short(f"Edit {str(path).rsplit('/', 1)[-1]}")
    if tool_name == "Write" and path:
        return _short(f"Write {str(path).rsplit('/', 1)[-1]}")
    if isinstance(tool_input.get("command"), str):
        return _command(tool_input["command"])
    detail = redact(request_detail(tool_input, tool_name))
    return _short(f"Use {tool_name or 'a tool'}" + (f": {detail}" if detail else ""))


def _sentence(text: str) -> str:
    """A question's first sentence, without examples, cut to the body's length."""
    text = re.sub(r"\s*\((?:e\.g\.|eg\.|for example)[^)]*\)", "", " ".join(text.split()))
    first = re.match(r"(.+?[.?!])(?:\s|$)", text)
    return _short(first.group(1) if first else text)


def _button(choice: str) -> bool:
    """Whether an agent's choice is safe as a one-tap reply: short, one line, no hidden
    or reordering characters, and not a harness command the send would refuse."""
    return (
        0 < len(choice) <= CHOICE_CHARS
        and choice[0] not in "/!#"
        and not any(unicodedata.category(c) in {"Cc", "Cf"} for c in choice)
    )


def _plaintext(content: dict[str, Any]) -> bytes:
    """The content as UTF-8 JSON of at most PLAINTEXT_BYTES, shortening the reason first."""
    content = {**content, "name": _short(content["name"], NAME_CHARS)}
    while True:
        data = json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode()
        reason = content["reason"].encode()
        if len(data) <= PLAINTEXT_BYTES or len(reason) <= 4:
            return data
        # Cut the reason's bytes (an ellipsis is 3), on a character boundary.
        keep = max(1, len(reason) - (len(data) - PLAINTEXT_BYTES) - 3)
        content["reason"] = reason[:keep].decode(errors="ignore").rstrip() + "…"


class Notifier:
    def __init__(
        self,
        server: Server,
        directory: Path,
        *,
        send: Send = account.notify,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        window: float = QUIET_SECONDS,
    ) -> None:
        self.server = server
        self.directory = directory
        self.send = send
        self.clock = clock
        # Sealed into each push so the phone can refuse a replayed old one.
        self.wall = wall
        self.window = window
        # Agents that finished since the window opened, oldest first; flushed as one push.
        self.finishing: dict[str, None] = {}
        self.flushing: asyncio.Task[None] | None = None
        self.last_attention: dict[str, float] = {}

    def kind(self, event: dict[str, Any]) -> str | None:
        kind = KINDS.get(event.get("event_type", ""))
        if kind is None or event.get("test") or event.get("notification_type") in SILENT_NOTICES:
            return None
        row = self.server.history.session(str(event.get("session_key", "")))
        if row is None or row.get("test"):
            return None
        return kind

    def name(self, key: str) -> str:
        row = self.server.history.session(key) or {}
        return str(row.get("name") or key[:8])

    def describe(self, event: dict[str, Any]) -> dict[str, Any]:
        """Which agent, what kind of moment (the title's first word), why in one short
        sentence, how loudly it arrives, and the answers a tap can give."""
        key = str(event["session_key"])
        about = {"kind": KINDS[event["event_type"]], "session": key, "name": self.name(key)}
        if event.get("tool_name") == "AskUserQuestion":
            # Claude asking, not a permission. Its menu is answered in the terminal
            # (a pasted reply is refused while a menu shows), so a tap opens the agent.
            asked = choices_from(event.get("tool_input"))
            reason = _sentence(asked[0][0]) if asked else "Asked you a question"
            return self.labelled(about, "Question", reason, reply=False)
        if event["event_type"] == events.PERMISSION_REQUEST:
            reason = _approval(str(event.get("tool_name") or ""), event.get("tool_input") or {})
            return self.labelled(about, "Approve", reason, reply=False)
        if event.get("notification_type") == "permission_prompt":
            reason = _sentence(str(event.get("message") or "Wants your approval"))
            return self.labelled(about, "Approve", reason, reply=False)
        question, choices, reply = self.question(key)
        if question:
            reason = _sentence(question)
            return self.labelled(about, "Question", reason, reply=reply, choices=choices)
        reason = _sentence(str(event.get("message") or "Waiting for you"))
        return self.labelled(about, "Needs you", reason)

    def question(self, key: str) -> tuple[str | None, list[str], bool]:
        """The agent's newest open question, its one-tap answers if it gave a few,
        and whether a typed reply can answer it."""
        for note in reversed(self.server.relay.open_notes()):
            if note["session_key"] != key:
                continue
            if note["kind"] == "question" and note.get("question"):
                options = [str(o) for o in note.get("options") or []]
                # More choices than a notification shows, or any that can't be a
                # one-tap reply, are answered with Reply or in Ducky.
                fits = 0 < len(options) <= CHOICES and all(map(_button, options))
                return str(note["question"]), options if fits else [], True
            if note["kind"] == "choice" and note.get("questions"):
                # A menu: answered in the agent's terminal, never by a typed reply.
                return str(note["questions"][0]["question"]), [], False
        return None, [], True

    @staticmethod
    def labelled(
        about: dict[str, Any],
        label: str,
        reason: str,
        *,
        reply: bool = True,
        choices: list[str] | None = None,
    ) -> dict[str, Any]:
        content = {
            **about,
            "title": _title(label, about["name"]),
            "reason": reason,
            "reply": reply,
            "level": LEVELS.get(label, "active"),
        }
        return {**content, "choices": choices} if choices else content

    def finished(self, keys: list[str]) -> dict[str, Any]:
        """One quiet push for every agent that finished in the window."""
        names = [self.name(key) for key in keys]
        about = {"kind": "finished", "session": keys[-1], "name": names[-1]}
        if len(keys) == 1:
            return self.labelled(about, "Finished", "Ended its turn")
        content = self.labelled(about, "Finished", _short(", ".join(names)), reply=False)
        return {**content, "title": _short(f"{len(keys)} agents finished", TITLE_CHARS)}

    def sealed(
        self, targets: list[dict[str, Any]], about: dict[str, Any]
    ) -> dict[str, dict[str, str]]:
        """One sealed message per phone with a key, saying only what its grant may read."""
        now = self.wall()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        messages = {}
        for target in targets:
            if not target["push_key"]:
                continue
            key = sealed.decode_key(target["push_key"])
            content = {**about, "at": int(now)}
            if "conversation:read" not in target["capabilities"]:
                content["reason"] = (
                    "Finished its turn" if about["kind"] == "finished" else "Needs you"
                )
                content.pop("choices", None)
            if "session:send" not in target["capabilities"]:
                content["reply"] = False
                content.pop("choices", None)
            messages[target["phone_id"]] = {
                "sealed": sealed.seal(key, _plaintext(content)),
                "thread": sealed.thread(key, about["session"], day),
            }
        return messages

    async def push(self, kind: str, event: dict[str, Any]) -> None:
        now = self.clock()
        key = str(event["session_key"])
        if kind == "finished":
            self.finishing[key] = None
            if self.flushing is None:
                self.flushing = asyncio.create_task(self.flush())
            return
        # An agent that needs the owner isn't also reported as finished.
        self.finishing.pop(key, None)
        last = self.last_attention.get(key)
        if last is not None and now - last < QUIET_SECONDS:
            return
        self.last_attention[key] = now
        await self.deliver(kind, self.describe(event))

    async def flush(self) -> None:
        await asyncio.sleep(self.window)
        keys, self.finishing, self.flushing = list(self.finishing), {}, None
        # Every agent in the batch went on to need the owner and was told so already.
        if not keys:
            return
        try:
            await self.deliver("finished", self.finished(keys))
        except Exception as exc:
            print(f"[duckterm] Ducky push failed: {exc!r}", file=sys.stderr)

    async def deliver(self, kind: str, about: dict[str, Any]) -> None:
        targets = await asyncio.to_thread(Grants(self.directory).push_targets)
        if not targets:
            return
        messages = self.sealed(targets, about)
        phones = [target["phone_id"] for target in targets]
        # An unreachable service or a signed-out Mac just means no push this time.
        with contextlib.suppress(account.AccountError):
            await asyncio.to_thread(self.send, self.directory, phones, kind, messages)

    async def run(self) -> None:
        with self.server.bus.subscribe() as feed:
            while True:
                event = await feed.next()
                try:
                    if kind := self.kind(event):
                        await self.push(kind, event)
                except Exception as exc:
                    # One bad event must not end every later push.
                    print(f"[duckterm] Ducky push failed: {exc!r}", file=sys.stderr)
