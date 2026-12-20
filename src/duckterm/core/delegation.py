"""Delegation: the owner hands Oracle the project management of one workspace.

While a delegation is active Oracle reviews the workspace on a timer: one deep
model call reads every agent there and names what is held up and by whom. Only
an agent that is the holdup gets a message, and the message says what waits on
it. What only the owner can decide is listed for the owner, never sent on.

The model picks who and writes one sentence; this module decides whether that
sentence is sent. The first version (standing orders, 2026-12-16) pasted the
owner's words into every idle agent in every workspace without reading
anything: 21 agents in one minute.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from duckterm.helpers.private_files import private_read, private_write

REVIEW_EVERY_MS = 30 * 60_000
MESSAGES_PER_REVIEW = 3
SAME_AGENT_GAP_MS = 60 * 60_000
# Messages to one agent about one piece of work before it goes to the owner.
TRIES_BEFORE_OWNER = 2
DEFAULT_HOURS = 72
MAX_HOURS = 14 * 24
REVIEWS_KEPT = 48
GOAL_CHARS = 1000
TEXT_CHARS = 400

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
              "action": "message" | "ask_owner" | "none",
              "text": "<message: what you would tell that agent, one or two sentences. \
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

    def give(self, folder: str, goal: str, hours: int, now: int) -> dict[str, Any]:
        if any(d["folder"] == folder for d in self.active(now)):
            raise ValueError(f"Oracle already has a delegation for {folder}.")
        number = 1 + max((int(d["id"][1:]) for d in self.items), default=0)
        item = {
            "id": f"D{number}",
            "folder": folder,
            "goal": goal,
            "status": "active",
            "created_at": now,
            "expires_at": now + hours * 3_600_000,
            "reviews": [],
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


def due(delegation: dict[str, Any], now: int) -> bool:
    reviews = delegation["reviews"]
    return not reviews or now - reviews[-1]["at"] >= REVIEW_EVERY_MS


def earlier(delegation: dict[str, Any]) -> str:
    """What the last few reviews sent and asked, for the model to build on."""
    lines = []
    for review in delegation["reviews"][-4:]:
        for h in review["holdups"]:
            if h["did"] in ("messaged", "asked_owner"):
                verb = f"messaged {h['agent']}" if h["did"] == "messaged" else "asked the owner"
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
        action = h.get("action") if h.get("action") in ("message", "ask_owner", "none") else "none"
        body = " ".join(str(h.get("text") or "").split())[:TEXT_CHARS]
        if action == "message" and (agent not in names or not body):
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
    caller types it), asked_owner, left (with `why`)."""
    sent_at: dict[str, int] = {}
    tries: dict[tuple[str, str], int] = {}
    for review in delegation["reviews"]:
        for h in review["holdups"]:
            if h["did"] == "messaged":
                sent_at[h["agent"]] = review["at"]
                tries[(h["agent"], h["work"])] = tries.get((h["agent"], h["work"]), 0) + 1
    out = []
    sending: set[str] = set()
    for h in plan["holdups"]:
        row = {**h, "did": "left", "why": ""}
        agent = h["agent"]
        if h["action"] == "ask_owner":
            row["did"] = "asked_owner"
        elif h["action"] == "none":
            row["why"] = h["text"]
        elif agent in busy:
            row["why"] = f"{agent} is working."
        elif tries.get((agent, h["work"]), 0) >= TRIES_BEFORE_OWNER:
            row.update(
                did="asked_owner",
                text=f"{agent} was messaged {TRIES_BEFORE_OWNER} times about {h['work']} "
                f"and it hasn't moved: {h['holding']}",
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


def message(delegation: dict[str, Any], text: str) -> str:
    return (
        f"Duckterm Oracle, managing the {delegation['folder']} workspace for the owner "
        f"(delegation {delegation['id']}): {text} "
        "This is not the owner's approval: push, merge, release, delete data or change "
        "security only as your own rules already allow. If you are blocked on the owner, "
        "say so in one line."
    )
