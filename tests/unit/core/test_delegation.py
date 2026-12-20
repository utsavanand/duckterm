"""Delegation: what Oracle may do with the model's review (core/delegation.py)."""

import json

import pytest

from duckterm.core import delegation

NOW = 10_000_000_000


def holdup(work, agent, action="message", text="It is waiting on you."):
    return {"work": work, "holding": "waits", "agent": agent, "action": action, "text": text}


def item(*reviews):
    return {"id": "D1", "folder": "Duckterm", "goal": "g", "reviews": list(reviews)}


def past(minutes_ago, *rows):
    return {"at": NOW - minutes_ago * 60_000, "holdups": [{**r, "did": "messaged"} for r in rows]}


def did(rows):
    return [(r["agent"], r["did"]) for r in rows]


def test_a_review_sends_at_most_three_messages_and_one_per_agent() -> None:
    plan = {"holdups": [holdup(f"#{n}", a) for n, a in enumerate("abacd")]}
    rows = delegation.decide(plan, item(), set(), NOW)
    assert did(rows) == [("a", "send"), ("b", "send"), ("a", "left"), ("c", "send"), ("d", "left")]
    assert rows[4]["why"] == "Held for the next review: 3 messages per review."


@pytest.mark.parametrize(
    ("reviews", "busy", "expected"),
    [
        ([], {"a"}, "left"),  # already working
        ([past(20, holdup("#1", "a"))], set(), "left"),  # messaged 20 minutes ago
        ([past(90, holdup("#1", "a"))], set(), "send"),
        # Two messages about the same work didn't move it: the owner hears instead.
        ([past(200, holdup("#1", "a")), past(90, holdup("#1", "a"))], set(), "asked_owner"),
        ([past(200, holdup("#2", "a")), past(90, holdup("#3", "a"))], set(), "send"),
    ],
)
def test_who_is_messaged_about_a_holdup(reviews, busy, expected) -> None:
    [row] = delegation.decide({"holdups": [holdup("#1", "a")]}, item(*reviews), busy, NOW)
    assert row["did"] == expected


def test_a_review_naming_an_unknown_agent_or_no_text_messages_nobody() -> None:
    raw = {
        "summary": "s",
        "holdups": [
            holdup("#1", "ghost"),
            holdup("#2", "a", text=""),
            holdup("#3", "a", action="approve"),
            holdup("#4", "a"),
            {"agent": "a", "action": "message", "text": "no work named"},
        ],
    }
    plan = delegation.parse_review("Here it is:\n" + json.dumps(raw), {"a"})
    assert [(h["work"], h["agent"], h["action"]) for h in plan["holdups"]] == [
        ("#1", "", "none"),
        ("#2", "a", "none"),
        ("#3", "a", "none"),
        ("#4", "a", "message"),
    ]
    assert delegation.parse_review("I could not tell.", {"a"}) is None


def test_reviews_are_due_every_half_hour_and_the_goal_is_bounded() -> None:
    assert delegation.due(item(), NOW)
    assert not delegation.due(item(past(29)), NOW)
    assert delegation.due(item(past(30)), NOW)
    with pytest.raises(ValueError, match="what Oracle should drive"):
        delegation.valid_goal("  ")
    assert (delegation.valid_hours(None), delegation.valid_hours(9999)) == (72, 336)
