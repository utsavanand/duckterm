"""Delegation: the owner hands Oracle the project management of one workspace.

While a delegation is active Oracle reviews the workspace on a timer: one deep
model call reads every agent there and names what is held up and by whom. Only
an agent that is the holdup gets a message, and the message says what waits on
it. Oracle also answers what agents ask the owner, when the question is of a
kind the owner gave it (PERMISSIONS) and touches nothing in NEVER; everything
else stays with the owner.

The model proposes; this module decides whether its sentence is sent or its
answer given. The first version (standing orders, 2026-12-16) pasted the
owner's words into every idle agent in every workspace without reading
anything: 21 agents in one minute.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from duckterm.core.delegation_commands import NOT_LISTED
from duckterm.helpers.private_files import private_read, private_write
from duckterm.persistence.folder_chats import within

REVIEW_EVERY_MS = 30 * 60_000
MESSAGES_PER_REVIEW = 3
SAME_AGENT_GAP_MS = 60 * 60_000
# Messages to one agent inside the window before its holdup goes to the owner.
# Counted per agent, not per piece of work: the model words the work, and a
# reworded holdup would otherwise never reach the owner.
TRIES_BEFORE_OWNER = 2
TRIES_WINDOW_MS = 4 * 60 * 60_000
DEFAULT_HOURS = 72
MAX_HOURS = 14 * 24
REVIEWS_KEPT = 48
GOAL_CHARS = 1000
TEXT_CHARS = 400
DECISIONS_PER_HOUR = 10
AGENT_DECISIONS_PER_HOUR = 5
DECISIONS_KEPT = 100

# What the owner can let Oracle decide. Web labels live in Delegation.tsx;
# which command is which kind is delegation_commands.classify.
PERMISSIONS = {
    "choices": "everyday choices about how to do the work, inside the goal",
    "disputes": "disagreements and deadlocks between agents",
    "commands": "permission to run a read-only command (git log, gh pr view)",
    "checks": "permission to run tests and checks, which run the repository's own code",
    "pushes": "permission to run a push of its own branch to origin, or to open a pull request",
}
# Running the agent's own code and pushing are given only when the owner ticks them.
DEFAULT_ALLOW = ["choices", "disputes", "commands"]
_NOT_GIVEN = {
    "commands": "You haven't given Oracle read-only commands.",
    "checks": "You haven't given Oracle test and check commands.",
    "pushes": "You haven't given Oracle push permission.",
}

# Subjects that are never Oracle's to decide in words, whatever the owner
# ticked and however sure the model is. Matched against the agent's question
# and Oracle's own answer. It is a list of words, so it is wide on purpose
# ("main", "branch", "remove") and still can't catch every phrasing; what
# holds is that an answer approves no command (see decision_message).
NEVER = re.compile(
    r"push|\bbranch|\bremote\b|\bupstream|\bgithub|\bmain\b|\bmaster\b|\bdevelop\b|\bprod"
    r"|\brebas|\breset\b|\boverwrit|\bremov|\bforc"
    r"|\breleas|\bpublish|\bdeploy|\bship\b|\bdelet|\bdrop\b|\bwipe|\bpurge"
    r"|\bmerg\w*\s+(?:the\s+|this\s+)?(?:pr\b|pull\b|#\d|it\b|now\b)"
    r"|\bmerg\w*\s+(?:in)?to\s+main|\bschema|\bmigrat|\bcredential|\btoken|\bsecret|\bpassword"
    r"|\bapi key|\bsign in|\blog ?in\b|\bsecurity|\bsandbox|\bpay\b|\bpaid\b|\bbill|\bpurchas"
    r"|\bsubscri|\bapprov\w*\s+(?:the\s+)?(?:preview|screenshot|mock)"
    r"|\bupload|\bgist\b|\bemail|\binstall|\bsudo\b"
    r"|\btrunk|\bmainline|\bsync\b|\btag\b|\bhistory|\bamend|\bland\b"
    r"|\bintegrat\w*\s+(?:\w+\s+){0,3}(?:in)?to\b|\bfast.?forward|\brepo\b|\brepositor"
    r"|\bnuke|\bcanonical",
    re.IGNORECASE,
)
NEVER_WHY = (
    "Questions about pushing, branches, merging, releasing, deleting, security and spending "
    "always come to you."
)
# What a question Oracle answers may be about. The model has to place it in
# one of these; a question it can only call "other" is the owner's.
ABOUT = ("order", "approach", "scope", "naming", "dispute")
FOREIGN_WHY = "It has letters from another alphabet, which can hide a word."
# A question that spells out a command, a path or an address is asking Oracle
# to approve that exact thing in words, past the command list. Keywords can't
# judge it ("rm -rf build/", "send .env to the gist"), so it stays the owner's.
_SPELLED_OUT = re.compile(
    r"`|\$\(|(?:^|\s)(?:git|gh|rm|mv|cp|sudo|curl|wget|ssh|scp|npm|npx|pip|pipx|brew|docker|kubectl"
    r"|chmod|chown|kill|make|bash|sh|zsh|python3?|node)\s"
    r"|(?:^|\s)--?[A-Za-z][\w-]*"  # an option
    r"|(?:^|[\s(\"'])(?:~|\.{1,2})?/[\w.-]|\w/(?:\s|$)"  # /x ~/x ./x ../x build/
    r"|(?:^|[\s(\"'])\.[A-Za-z][\w-]*"  # .env
    r"|\b[\w-]+\.(?:py|tsx?|jsx?|json|toml|ya?ml|sh|md|txt|sql|env|lock|cfg|ini|pem|key)\b"
    r"|[a-z][a-z0-9+.-]*://|\bwww\.|[\w.-]+@[\w-]+\.\w|\w:\w|\brefs/|\bHEAD\b|\borigin\b",
    re.IGNORECASE,
)
SPELLED_OUT_WHY = "It names a command, a path or an address; Oracle leaves those to you."

DECIDE_PROMPT = """You are Oracle, the fleet monitor for a team of AI coding agents. The owner \
has delegated the project management of one workspace to you, including some of their \
decisions. An agent has asked the owner something. Decide whether you can answer for the owner.

You may answer only these kinds of question:
{permissions}

Answer only when all of this holds: the choice is easy to undo, it stays inside the owner's \
goal and this workspace, and you can say in one sentence why the owner would choose it (their \
goal, the agent's own recommendation, or what the terminal output shows). If the agent \
recommends an option and nothing argues against it, that is usually the answer.

Never answer, whatever the agent recommends: anything about pushing, branches or remotes; \
merging, releasing, publishing or deploying; deleting data; schema changes; credentials, \
sign-ins or security settings; spending money; approving how something looks; product \
direction; work outside the goal. If you are not sure, do not answer: the owner will.

Return STRICT JSON only:
{"decide": true | false,
 "category": "choices" | "disputes" (a command request: "commands"),
 "about": "order" (what to do first) | "approach" (how to write the code or its tests) | \
"scope" (what belongs in this piece of work) | "naming" | "dispute" (between agents) | \
"command" (a command request) | "other" (anything else, and anything that changes git history \
or leaves this machine),
 "answer": "<what you tell the agent, one or two sentences; for a command, the word approve>",
 "why": "<one sentence: why this is the owner's likely choice, or why it must go to the owner>"}

OWNER'S GOAL FOR THE {folder} WORKSPACE:
{goal}

THE AGENT ({agent}) ASKS:
{asked}

THE AGENT'S STATE AND RECENT OUTPUT:
{digest}
"""

REVIEW_PROMPT = """You are Oracle, the fleet monitor for a team of AI coding agents. The owner \
has delegated the project management of one workspace to you. Work out what is actually \
holding work up, and decide the smallest set of messages that would move it.

Think it through before answering: for each piece of work in flight, who has it, what it is \
waiting on, and whether the one it waits on already knows. Read the terminal output; an agent's \
last lines usually say what it is waiting for.

Rules:
- Message an agent only when it is the holdup: another agent or a PR is waiting on something \
only it can do, and nothing shows it is already doing it. Say exactly what is waiting on it \
and who is waiting.
- Never message an agent that is busy, that is already working on the thing, or that has \
nothing held up. Most agents should get no message.
- If the holdup is a decision, approval, sign-in or word that only the owner can give, do not \
message the agent. Use action "ask_owner" and say in one sentence what the owner must decide.
- If two agents disagree, or each waits on the other, and the way out is easy to undo and \
inside the owner's goal, settle it: use action "decide", name the agent that must act, and \
give the decision and its reason. Anything larger is "ask_owner".
- If you already messaged an agent about the same work (see EARLIER) and it did not move, use \
"ask_owner" instead of messaging again.
- Never tell an agent to push, merge, release, delete data or change security settings, and \
never say the owner approved something. You pass on what is waiting, not permission.
- Work outside the owner's goal is not yours to move.

Return STRICT JSON only:
{"summary": "<one sentence: where the workspace stands>",
 "holdups": [{"work": "<the PR or task, short>",
              "holding": "<what it is waiting on, one short sentence>",
              "agent": "<exact name of the agent it waits on, or empty>",
              "action": "message" | "decide" | "ask_owner" | "none",
              "text": "<message: what you would tell that agent, one or two sentences. \
decide: your decision and the reason, one or two sentences. \
ask_owner: what the owner must decide. none: why nothing is needed>"}]}
List every real holdup, most important first, including ones that need no action.

OWNER'S GOAL FOR THE {folder} WORKSPACE:
{goal}

EARLIER (what you did in previous reviews):
{earlier}

AGENTS IN THE WORKSPACE:
{digests}
"""


def valid_goal(raw: Any) -> str:
    goal = " ".join(str(raw or "").split())
    if not goal:
        raise ValueError("Say what Oracle should drive.")
    if len(goal) > GOAL_CHARS:
        raise ValueError(f"Keep it under {GOAL_CHARS} characters.")
    return goal


def valid_hours(raw: Any) -> int:
    try:
        hours = int(raw if raw is not None else DEFAULT_HOURS)
    except (TypeError, ValueError) as exc:
        raise ValueError("hours must be a number") from exc
    return max(1, min(MAX_HOURS, hours))


def valid_allow(raw: Any) -> list[str]:
    """Delegating is giving Oracle these decisions: DEFAULT_ALLOW unless the
    owner unticked some or added pushes."""
    if raw is None:
        return list(DEFAULT_ALLOW)
    if not isinstance(raw, list) or any(p not in PERMISSIONS for p in raw):
        raise ValueError("allow must list kinds of decision Oracle can be given")
    return [p for p in PERMISSIONS if p in raw]


class Delegations:
    def __init__(self, path: Path) -> None:
        self.path = path
        raw = private_read(path)
        data = json.loads(raw) if raw else {}
        self.items: list[dict[str, Any]] = data.get("delegations", [])

    def _save(self) -> None:
        private_write(self.path, json.dumps({"delegations": self.items}))

    def active(self, now: int) -> list[dict[str, Any]]:
        return [d for d in self.items if d["status"] == "active" and d["expires_at"] > now]

    def give(
        self,
        folder: str,
        goal: str,
        hours: int,
        now: int,
        allow: list[str] | None = None,
        repos: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """`repos`: each of the workspace's repositories (its common git
        folder) and where it pushes to as the owner gives this, the only
        address a delegated push from that repository may go to."""
        # A workspace inside a delegated one shares its agents; two delegations
        # would each message them.
        for d in self.active(now):
            if within(folder, d["folder"]) or within(d["folder"], folder):
                raise ValueError(f"Oracle already has a delegation for {d['folder']}.")
        number = 1 + max((int(d["id"][1:]) for d in self.items), default=0)
        item = {
            "id": f"D{number}",
            "folder": folder,
            "goal": goal,
            "allow": list(DEFAULT_ALLOW) if allow is None else allow,
            "repos": repos or {},
            "origins": sorted(set((repos or {}).values())),  # what the tab lists
            "status": "active",
            "created_at": now,
            "expires_at": now + hours * 3_600_000,
            "reviews": [],
            "decisions": [],
        }
        self.items.append(item)
        self._save()
        return item

    def take_away(self, delegation_id: str, now: int) -> bool:
        for d in self.items:
            if d["id"] == delegation_id and d["status"] == "active":
                d.update(status="taken", ended_at=now)
                self._save()
                return True
        return False

    def record(self, delegation: dict[str, Any], review: dict[str, Any]) -> None:
        delegation["reviews"] = [*delegation["reviews"], review][-REVIEWS_KEPT:]
        self._save()

    def record_decision(self, delegation: dict[str, Any], decision: dict[str, Any]) -> None:
        kept = [*delegation.get("decisions", []), decision][-DECISIONS_KEPT:]
        delegation["decisions"] = kept
        self._save()

    def drop_decision(self, delegation: dict[str, Any], decision: dict[str, Any]) -> None:
        """Take back a decision recorded before its answer was delivered,
        when the delivery failed."""
        delegation["decisions"] = [d for d in delegation["decisions"] if d is not decision]
        self._save()


def due(delegation: dict[str, Any], now: int) -> bool:
    reviews = delegation["reviews"]
    return not reviews or now - reviews[-1]["at"] >= REVIEW_EVERY_MS


_SENT = ("messaged", "decided")


def earlier(delegation: dict[str, Any]) -> str:
    """What the last few reviews sent and asked, for the model to build on."""
    lines = []
    for review in delegation["reviews"][-4:]:
        for h in review["holdups"]:
            if h["did"] in _SENT or h["did"] == "asked_owner":
                verb = {"messaged": f"messaged {h['agent']}", "decided": f"told {h['agent']}"}.get(
                    h["did"], "asked the owner"
                )
                lines.append(f"- {h['work']}: {verb}: {h['text']}")
    return "\n".join(lines) or "Nothing yet; this is your first review."


def review_prompt(delegation: dict[str, Any], digests: str) -> str:
    # Not str.format: goals and terminal output contain braces.
    return (
        REVIEW_PROMPT.replace("{folder}", delegation["folder"])
        .replace("{goal}", delegation["goal"])
        .replace("{earlier}", earlier(delegation))
        .replace("{digests}", digests)
    )


_ACTIONS = ("message", "decide", "ask_owner", "none")


def parse_review(text: str, names: set[str]) -> dict[str, Any] | None:
    """The model's review, or None when it isn't one. A holdup naming an agent
    outside the workspace keeps its row but can't message anyone."""
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        raw = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("holdups"), list):
        return None
    holdups = []
    for h in raw["holdups"][:20]:
        if not isinstance(h, dict) or not str(h.get("work") or "").strip():
            continue
        agent = str(h.get("agent") or "").strip()
        action = h.get("action") if h.get("action") in _ACTIONS else "none"
        body = " ".join(str(h.get("text") or "").split())[:TEXT_CHARS]
        if action in ("message", "decide") and (agent not in names or not body):
            action = "none"
        holdups.append(
            {
                "work": " ".join(str(h["work"]).split())[:120],
                "holding": " ".join(str(h.get("holding") or "").split())[:240],
                "agent": agent if agent in names else "",
                "action": action,
                "text": body,
            }
        )
    return {"summary": " ".join(str(raw.get("summary") or "").split())[:300], "holdups": holdups}


def decide(
    plan: dict[str, Any], delegation: dict[str, Any], busy: set[str], now: int
) -> list[dict[str, Any]]:
    """What happens to each holdup the model listed. `did` is one of: send (the
    caller types it), asked_owner, left (with `why`). A dispute Oracle may not
    settle goes to the owner."""
    sent_at: dict[str, int] = {}
    tries: dict[str, int] = {}
    for review in delegation["reviews"]:
        for h in review["holdups"]:
            if h["did"] in _SENT:
                sent_at[h["agent"]] = review["at"]
                if now - review["at"] < TRIES_WINDOW_MS:
                    tries[h["agent"]] = tries.get(h["agent"], 0) + 1
    out = []
    sending: set[str] = set()
    for h in plan["holdups"]:
        row = {**h, "did": "left", "why": ""}
        agent = h["agent"]
        beyond = h["action"] == "decide" and (
            "disputes" not in delegation.get("allow", []) or left_in_words(h["text"])
        )
        if h["action"] == "ask_owner" or beyond:
            row["did"] = "asked_owner"
        elif h["action"] == "none":
            row["why"] = h["text"]
        elif agent in busy:
            row["why"] = f"{agent} is working."
        elif tries.get(agent, 0) >= TRIES_BEFORE_OWNER:
            row.update(
                did="asked_owner",
                text=f"{agent} was messaged {TRIES_BEFORE_OWNER} times in the last "
                f"{TRIES_WINDOW_MS // 3_600_000} hours and {h['work']} hasn't moved: "
                f"{h['holding']}",
            )
        elif agent in sending or now - sent_at.get(agent, 0) < SAME_AGENT_GAP_MS:
            row["why"] = f"{agent} was messaged less than an hour ago."
        elif len(sending) >= MESSAGES_PER_REVIEW:
            row["why"] = f"Held for the next review: {MESSAGES_PER_REVIEW} messages per review."
        else:
            row["did"] = "send"
            sending.add(agent)
        out.append(row)
    return out


def decision_prompt(delegation: dict[str, Any], agent: str, asked: str, digest: str) -> str:
    allowed = "\n".join(f"- {PERMISSIONS[p]}" for p in delegation.get("allow", []))
    return (
        DECIDE_PROMPT.replace("{permissions}", allowed)
        .replace("{folder}", delegation["folder"])
        .replace("{goal}", delegation["goal"])
        .replace("{agent}", agent)
        .replace("{asked}", asked)
        .replace("{digest}", digest)
    )


def parse_decision(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        raw = json.loads(match.group(0)) if match else None
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    return {
        "decide": raw.get("decide") is True,
        "category": str(raw.get("category") or ""),
        "about": str(raw.get("about") or ""),
        "answer": " ".join(str(raw.get("answer") or "").split())[:TEXT_CHARS],
        "why": " ".join(str(raw.get("why") or "").split())[:TEXT_CHARS],
    }


def asked(note: dict[str, Any]) -> str:
    if note["kind"] == "approval":
        return f"Permission to use {note.get('tool') or 'a tool'}: {note.get('detail') or ''}"[
            :TEXT_CHARS
        ]
    first = (note.get("questions") or [{}])[0].get("question")
    return " ".join(str(note.get("question") or first or "").split())[:TEXT_CHARS]


def not_delegated(
    delegation: dict[str, Any], note: dict[str, Any], judged: tuple[str | None, str] | None
) -> str | None:
    """Why this note is outside the delegation before any model reads it.
    `judged` is delegation_commands.judge for the note's command, read from
    the repository just now; None when the note isn't a command."""
    if note["kind"] != "approval":
        return None
    if not note.get("blocking"):
        # The other route presses a key in whatever prompt is on screen, and
        # that prompt need not be for the command this note describes.
        return (
            "Oracle only answers requests the agent's own hook is holding, not a terminal prompt."
        )
    kind, why = judged if judged and note.get("tool") == "Bash" else (None, NOT_LISTED)
    if kind is None:
        return why or NOT_LISTED
    return None if kind in delegation.get("allow", []) else _NOT_GIVEN[kind]


def plain(text: str) -> str:
    """Text as a reader sees it: lookalike forms folded, invisible characters
    gone. "p\u200bush" must not get past a check for "push"."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(c for c in folded if unicodedata.category(c) not in ("Cf", "Cc", "Co", "Cs"))


def left_in_words(text: str) -> str | None:
    """Why a question, or Oracle's answer to one, is the owner's from its words
    alone. Words can't be checked the way a command's arguments are, so this
    leaves whole subjects with the owner rather than judging each phrasing: a
    push is Oracle's only as the command itself, never as a yes to a question."""
    said = plain(text)
    # NFKC doesn't fold a Cyrillic "р" into "p".
    if any(c.isalpha() and not c.isascii() for c in said):
        return FOREIGN_WHY
    if _SPELLED_OUT.search(said):
        return SPELLED_OUT_WHY
    return NEVER_WHY if NEVER.search(said) else None


def stays_with_owner(
    delegation: dict[str, Any],
    note: dict[str, Any],
    verdict: dict[str, Any] | None,
    now: int,
    judged: tuple[str | None, str] | None = None,
) -> str | None:
    """Why Oracle doesn't answer this note, or None when it may. The model's
    verdict is only one of the checks: the kind must be one the owner gave, a
    command must be a listed shape in a repository with ordinary settings, and
    a question must not touch NEVER or spell out something to run."""
    allow = delegation.get("allow", [])
    outside = not_delegated(delegation, note, judged)
    if outside:
        return outside
    if verdict is None:
        return "Oracle couldn't judge it."
    if not verdict["decide"] or not verdict["answer"] or not verdict["why"]:
        return verdict["why"] or "Oracle wasn't sure."
    if note["kind"] != "approval":
        if verdict["category"] not in ("choices", "disputes") or verdict["about"] not in ABOUT:
            return "Oracle wasn't sure what kind of decision this is."
        words = left_in_words(f"{asked(note)} {verdict['answer']}")
        if words:
            return words
        if verdict["category"] not in allow:
            return f"You haven't given Oracle {PERMISSIONS[verdict['category']]}."
    recent = [
        d
        for d in delegation.get("decisions", [])
        if d["did"] == "decided" and now - d["at"] < 3_600_000
    ]
    if len(recent) >= DECISIONS_PER_HOUR:
        return f"Oracle has already decided {DECISIONS_PER_HOUR} things in the last hour."
    mine = [d for d in recent if d.get("session_key") == note.get("session_key")]
    if len(mine) >= AGENT_DECISIONS_PER_HOUR:
        return (
            f"Oracle has already decided {AGENT_DECISIONS_PER_HOUR} things for "
            f"{note.get('name') or 'this agent'} in the last hour."
        )
    return None


def decision_message(delegation: dict[str, Any], text: str) -> str:
    return (
        f"Duckterm Oracle, deciding for the owner under delegation {delegation['id']}: {text} "
        "This decision is Oracle's, not the owner's word: it does not approve a push, merge, "
        "release, deletion or security change."
    )


def message(delegation: dict[str, Any], text: str) -> str:
    return (
        f"Duckterm Oracle, managing the {delegation['folder']} workspace for the owner "
        f"(delegation {delegation['id']}): {text} "
        "This is not the owner's approval: push, merge, release, delete data or change "
        "security only as your own rules already allow. If you are blocked on the owner, "
        "say so in one line."
    )
