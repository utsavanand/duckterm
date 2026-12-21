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
# The owner's three kinds, each set On, Quiet or Off per phone in Ducky's Settings.
# Gating: an agent is stopped until the owner acts. Actionable: something to do,
# nothing stuck. Informational: for the owner's information.
TIERS = {"Approve": "gating", "Finished": "informational"}
NOTIFY = {"gating": "on", "actionable": "on", "informational": "quiet"}


def valid_notify(notify: Any) -> bool:
    """A phone's settings name every kind, each on, quiet or off; gating is never off,
    since an agent would then wait on the owner with no sign."""
    return (
        isinstance(notify, dict)
        and set(notify) == set(NOTIFY)
        and all(notify[tier] in {"on", "quiet", "off"} for tier in NOTIFY)
        and notify["gating"] != "off"
    )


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


# Credentials that memory_summary_input.redact doesn't catch, hidden only here: a lock
# screen is read by whoever holds the phone. Changing redact would change memory too.
_LOCK_SCREEN = (
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "<redacted>"),
    (re.compile(r"\b(?:glpat|npm)[-_][A-Za-z0-9_-]{12,}"), "<redacted>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "<redacted>"),
    (re.compile(r"\beyJ[\w-]+\.eyJ[\w-]+\.[\w-]+"), "<redacted>"),
    (re.compile(r"(\b\w*(?:pass|pwd|secret|token|key)\w*=)[^\s&'\"]+", re.I), r"\1<redacted>"),
    (
        re.compile(r"([?&](?:key|api_?key|token|access_token|secret|password|sig)=)[^\s&'\"]+"),
        r"\1<redacted>",
    ),
    (re.compile(r"(_authToken[= ])\S+"), r"\1<redacted>"),
    (
        re.compile(r"(\b\w*(?:secret|token|password|passwd|api_?key)\w*\s+)[^\s-]\S*", re.I),
        r"\1<redacted>",
    ),
    (re.compile(r"(\bmysql\w*\b.*?\s-p)[^\s]+"), r"\1<redacted>"),
    (re.compile(r"(\bsshpass\s+-p\s*)\S+"), r"\1<redacted>"),
    (re.compile(r"(\bredis-cli\b.*?\s-a\s*)\S+"), r"\1<redacted>"),
    (re.compile(r"(\bdocker\s+login\b.*?\s-p\s*)\S+"), r"\1<redacted>"),
    (
        re.compile(r"(\bhtpasswd\s+(?:-\w+\s+)*?-\w*b\w*\s+(?:-\w+\s+)*\S+\s+\S+\s+)\S+"),
        r"\1<redacted>",
    ),
    (re.compile(r"(\s(?:-u|--user)[ =]?[^\s:]*:)\S+"), r"\1<redacted>"),
    (re.compile(r"(--pass(?:word)?[ =])\S+"), r"\1<redacted>"),
    (re.compile(r"(\bBearer\s+)[^\s'\"]+"), r"\1<redacted>"),
    (re.compile(r"(\bopenssl\b.*?\s-(?:k|pass)\s+)\S+"), r"\1<redacted>"),
    (
        re.compile(
            r"((?:X-Api-Key|X-Auth-Token|Cookie|Proxy-Authorization|Authorization):\s*['\"]?)[^'\"]+",
            re.I,
        ),
        r"\1<redacted>",
    ),
)


def _hidden(text: str) -> str:
    text = redact(text)
    for pattern, replacement in _LOCK_SCREEN:
        text = pattern.sub(replacement, text)
    return text


def _command(command: str) -> str:
    """A shell command as one short line: what runs and on what, never its arguments. An
    argument can be a token no pattern knows or a private path, and a lock screen is read
    by whoever holds the phone."""
    lines = [line for line in command.strip().splitlines() if line.strip()]
    # "cd repo && make test" runs make; leading VAR=value assignments carry tokens.
    steps = [step.split() for step in re.split(r"&&|\|\||;|\n", command)]
    steps = [[w for w in step if not re.match(r"\w+=", w)] for step in steps]
    words = next((step for step in steps if step and step[0] != "cd"), ["shell"])
    program = words[0].rsplit("/", 1)[-1]
    files = list(dict.fromkeys(m.rsplit("/", 1)[-1] for m in _FILE.findall(command)))[:2]
    on = f" on {' and '.join(files)}" if files else ""
    if len(lines) > 1:
        kind = f"{_LANGUAGES[program]} script" if program in _LANGUAGES else f"{program} command"
        return _short(f"Run a {len(lines)}-line {kind}{on}")
    # A plain-word subcommand says what kind of run it is: "git push", "npm test".
    verb = words[1] if len(words) > 1 and re.fullmatch(r"[a-z][a-z-]{1,19}", words[1]) else ""
    return _short(" ".join(filter(None, ["Run", program, verb])) + on)


def _approval(tool_name: str, tool_input: dict[str, Any]) -> str:
    """What an approval would let the agent do, in one short sentence."""
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if tool_name in {"Edit", "MultiEdit", "NotebookEdit"} and path:
        return _short(f"Edit {str(path).rsplit('/', 1)[-1]}")
    if tool_name == "Write" and path:
        return _short(f"Write {str(path).rsplit('/', 1)[-1]}")
    if isinstance(tool_input.get("command"), str):
        return _command(tool_input["command"])
    detail = _hidden(request_detail(tool_input, tool_name))
    return _short(f"Use {tool_name or 'a tool'}" + (f": {detail}" if detail else ""))


def waiting_for(note: dict[str, Any]) -> dict[str, str]:
    """A desktop alert for an open Oracle note, worded like the phone's:
    the kind of moment and why, in one short sentence."""
    if note["kind"] == "approval":
        detail = str(note.get("detail") or "")
        if note.get("tool") == "Bash" and detail:
            return {"label": "Approve", "reason": _command(detail)}
        tool = str(note.get("tool") or "a tool")
        return {"label": "Approve", "reason": _short(f"Use {tool}: {_hidden(detail)}")}
    asked = note.get("questions") or [{"question": note.get("question") or ""}]
    text = " ".join(str(asked[0]["question"]).split())
    # "Provisioning a VM starts a monthly bill. Which size?" alerts as "Which size?".
    sentences = re.split(r"(?<=[.?!])\s+", text)
    ask = next((t for t in sentences if t.endswith("?")), text)
    return {"label": "Question", "reason": _sentence(ask)}


def _sentence(text: str) -> str:
    """A question's first sentence, without examples, cut to the body's length."""
    text = _hidden(" ".join(text.split()))
    text = re.sub(r"\s*\((?:e\.g\.|eg\.|for example)[^)]*\)", "", text)
    first = re.match(r"(.+?[.?!])(?:\s|$)", text)
    return _short(first.group(1) if first else text)


# Control, format (bidi), surrogate, private-use and unassigned characters, line breaks.
_UNSAFE = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
# Letters and a symbol that draw nothing, so a button would look blank.
_BLANK = set("\u115f\u1160\u3164\uffa0\u2800")


def _button(choice: str) -> bool:
    """Whether an agent's choice is safe as a one-tap reply: short, one line, visible,
    no hidden or reordering characters, and not a harness command the send would refuse."""
    shown = choice.strip()
    return (
        0 < len(choice) <= CHOICE_CHARS
        # Combining marks alone draw nothing either.
        and any(unicodedata.category(c)[0] in "LNPS" and c not in _BLANK for c in shown)
        and shown[0] not in "/!#"
        and not any(unicodedata.category(c) in _UNSAFE or c in _BLANK for c in choice)
        # A button is shown on the lock screen as written; one holding a token isn't.
        and _hidden(choice) == choice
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
        # (agent, phone) -> when that phone was last told the agent needs the owner.
        self.last_attention: dict[tuple[str, str], float] = {}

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
        if event.get("tool_name") == "AskUserQuestion" or "AskUserQuestion" in str(
            event.get("message") or ""
        ):
            # Claude asking, not a permission. Its menu is answered in the terminal
            # (a pasted reply is refused while a menu shows), so a tap opens the agent.
            asked = choices_from(event.get("tool_input"))
            reason = _sentence(asked[0][0]) if asked else "Asked you a question"
            return self.labelled(about, "Question", reason, reply=False, tier="gating")
        if event["event_type"] == events.PERMISSION_REQUEST:
            reason = _approval(str(event.get("tool_name") or ""), event.get("tool_input") or {})
            return self.labelled(about, "Approve", reason, reply=False)
        if event.get("notification_type") == "elicitation_dialog":
            # A form the agent is stopped on, filled in its terminal.
            reason = _sentence(str(event.get("message") or "Asked you a question"))
            return self.labelled(about, "Question", reason, reply=False, tier="gating")
        if event.get("notification_type") == "permission_prompt":
            reason = _sentence(str(event.get("message") or "Wants your approval"))
            return self.labelled(about, "Approve", reason, reply=False)
        question, choices, reply, blocked = self.question(key)
        if question:
            reason = _sentence(question)
            tier = "gating" if blocked else "actionable"
            return self.labelled(about, "Question", reason, reply=reply, choices=choices, tier=tier)
        reason = _sentence(str(event.get("message") or "Waiting for you"))
        return self.labelled(about, "Needs you", reason)

    def question(self, key: str) -> tuple[str | None, list[str], bool, bool]:
        """The agent's newest open question, its one-tap answers if it gave a few,
        whether a typed reply can answer it, and whether the agent is stopped on it."""
        for note in reversed(self.server.relay.open_notes()):
            if note["session_key"] != key:
                continue
            if note["kind"] == "question" and note.get("question"):
                options = [str(o) for o in note.get("options") or []]
                # More choices than a notification shows, or any that can't be a
                # one-tap reply, are answered with Reply or in Ducky.
                fits = 0 < len(options) <= CHOICES and all(map(_button, options))
                blocked = note.get("urgency") == "blocked"
                return str(note["question"]), options if fits else [], True, blocked
            if note["kind"] == "choice" and note.get("questions"):
                # A menu: answered in the agent's terminal, never by a typed reply.
                return str(note["questions"][0]["question"]), [], False, True
        return None, [], True, False

    @staticmethod
    def labelled(
        about: dict[str, Any],
        label: str,
        reason: str,
        *,
        reply: bool = True,
        choices: list[str] | None = None,
        tier: str | None = None,
    ) -> dict[str, Any]:
        content = {
            **about,
            "title": _title(label, about["name"]),
            "reason": reason,
            "reply": reply,
            "level": LEVELS.get(label, "active"),
            "tier": tier or TIERS.get(label, "actionable"),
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
            tier = content.pop("tier")
            setting = target["notify"].get(tier, NOTIFY[tier])
            if setting == "quiet":
                content["level"] = "passive"
            elif tier == "informational":
                content["level"] = "active"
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
        key = str(event["session_key"])
        if kind == "finished":
            self.finishing[key] = None
            if self.flushing is None:
                self.flushing = asyncio.create_task(self.flush())
            return
        # An agent that needs the owner isn't also reported as finished.
        self.finishing.pop(key, None)
        await self.deliver(kind, self.describe(event), quiet=(key, self.clock()))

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

    async def deliver(
        self, kind: str, about: dict[str, Any], quiet: tuple[str, float] | None = None
    ) -> None:
        """Send to every phone that wants this kind. With `quiet` (agent, now), skip a phone
        this agent pushed to within QUIET_SECONDS."""
        targets = await asyncio.to_thread(Grants(self.directory).push_targets)
        # Settings edited by hand into the grants file fall back to the defaults.
        targets = [
            t if valid_notify(t["notify"]) or t["notify"] == {} else {**t, "notify": NOTIFY}
            for t in targets
        ]
        # A phone that turned this kind off isn't sent it, not even the relay's fixed words.
        tier = about["tier"]
        targets = [t for t in targets if t["notify"].get(tier, NOTIFY[tier]) != "off"]
        # The window is per phone: a push one phone turned Off mustn't hold back the
        # approval that follows on that phone, whatever another phone was sent.
        if quiet is not None:
            agent, now = quiet
            targets = [
                t
                for t in targets
                if now - self.last_attention.get((agent, t["phone_id"]), -QUIET_SECONDS)
                >= QUIET_SECONDS
            ]
        if not targets:
            return
        messages = self.sealed(targets, about)
        phones = [target["phone_id"] for target in targets]
        # An unreachable service or a signed-out Mac just means no push this time.
        with contextlib.suppress(account.AccountError):
            await asyncio.to_thread(self.send, self.directory, phones, kind, messages)
        if quiet is not None:
            for phone in phones:
                self.last_attention[(quiet[0], phone)] = quiet[1]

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
