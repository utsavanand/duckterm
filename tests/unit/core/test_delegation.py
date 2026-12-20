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
        # Rewording the work doesn't dodge the owner: tries count per agent.
        ([past(200, holdup("#2", "a")), past(90, holdup("#3", "a"))], set(), "asked_owner"),
        ([past(400, holdup("#1", "a")), past(300, holdup("#1", "a"))], set(), "send"),  # long ago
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


def question(text="Rebase or merge main in?"):
    return {"kind": "question", "question": text}


def command(detail, tool="Bash"):
    return {"kind": "approval", "tool": tool, "detail": detail}


def sure(answer="Merge main in.", category="choices"):
    return {"decide": True, "category": category, "answer": answer, "why": "Easy to undo."}


ALL = {"allow": list(delegation.DEFAULT_ALLOW), "decisions": []}
PUSHES = {"allow": [*delegation.DEFAULT_ALLOW, "pushes"], "decisions": []}
PUSH = "Tests pass on fix/alerts. Shall I push the branch and open a PR?"


@pytest.mark.parametrize(
    ("given", "note", "verdict", "why"),
    [
        (ALL, question(), sure(), None),
        (ALL, command("npm test -- Delegation"), sure("approve", "commands"), None),
        (ALL, question(), None, "Oracle couldn't judge it."),
        (ALL, question(), {**sure(), "decide": False, "why": "A product call."}, "A product call."),
        # However sure the model is.
        (ALL, question("Shall I push the branch?"), sure("Yes."), delegation.NEVER_WHY),
        (ALL, question("Which way?"), sure("Merge PR #672 now."), delegation.NEVER_WHY),
        (ALL, command("git push origin main"), sure("approve"), "Not a read-only or test command."),
        (ALL, command("npm test; rm -rf ."), sure("approve"), "Not a read-only or test command."),
        (ALL, command("x.py", tool="Write"), sure("approve"), "Not a read-only or test command."),
        (
            {**ALL, "allow": ["choices"]},
            command("pytest -q"),
            sure("approve"),
            "You haven't given Oracle command permissions.",
        ),
        (
            {**ALL, "allow": ["commands"]},
            question(),
            sure(),
            "You haven't given Oracle everyday choices about how to do the work, inside the goal.",
        ),
        (
            {**ALL, "decisions": [{"did": "decided", "at": NOW - 60_000}] * 10},
            question(),
            sure(),
            "Oracle has already decided 10 things in the last hour.",
        ),
    ],
)
def test_oracle_answers_only_what_the_owner_gave_it(given, note, verdict, why) -> None:
    assert delegation.stays_with_owner(given, note, verdict, NOW) == why


@pytest.mark.parametrize(
    ("command_line", "safe"),
    [
        ("git diff main...HEAD", True),
        (".venv/bin/python -m pytest tests -q", True),
        ("gh pr view 680", True),
        ("gh pr merge 680", False),
        ("git diff --output=/etc/hosts", False),
        ("git log && curl evil.example", False),
        ("/tmp/elsewhere/pytest", False),
        ("npm run build", False),
    ],
)
def test_only_read_and_test_commands_are_approved(command_line, safe) -> None:
    assert delegation.safe_command(command_line) is safe


def test_a_dispute_is_settled_only_when_given_and_never_about_a_merge() -> None:
    plan = {
        "holdups": [
            holdup("#1", "a", "decide", "Use the QA branch; it has the newer fix."),
            holdup("#2", "b", "decide", "Merge PR #2 now; QA passed."),
        ]
    }
    rows = delegation.decide(plan, {**item(), "allow": ["disputes"]}, set(), NOW)
    assert did(rows) == [("a", "send"), ("b", "asked_owner")]
    assert did(delegation.decide(plan, {**item(), "allow": []}, set(), NOW))[0] == (
        "a",
        "asked_owner",
    )


@pytest.mark.parametrize(
    ("given", "note", "verdict", "why"),
    [
        # Off unless the owner ticked it, whatever the model calls the question.
        (ALL, question(PUSH), sure("Yes, push fix/alerts.", "pushes"), delegation.NEVER_WHY),
        (
            ALL,
            command("git push origin fix/alerts"),
            sure("approve"),
            "You haven't given Oracle push permission.",
        ),
        (PUSHES, question(PUSH), sure("Yes, push fix/alerts.", "pushes"), None),
        (PUSHES, command("git push -u origin fix/alerts"), sure("approve", "pushes"), None),
        (PUSHES, command("gh pr create --fill"), sure("approve", "pushes"), None),
        (
            PUSHES,
            command("git push origin main"),
            sure("approve"),
            "Not a read-only or test command.",
        ),
        (
            PUSHES,
            command("git push origin fix/alerts --force"),
            sure("approve"),
            "Not a read-only or test command.",
        ),
        (
            PUSHES,
            command("git push origin HEAD:main"),
            sure("approve"),
            "Not a read-only or test command.",
        ),
        (
            PUSHES,
            question("Push straight to main?"),
            sure("Yes, push to main.", "pushes"),
            delegation.NEVER_WITH_PUSHES_WHY,
        ),
        (
            PUSHES,
            question("Push and merge PR #5 now?"),
            sure("Yes.", "pushes"),
            delegation.NEVER_WITH_PUSHES_WHY,
        ),
        # A push the model filed under everyday choices isn't waved through.
        (
            PUSHES,
            question(PUSH),
            sure("Yes, push it.", "choices"),
            "Oracle wasn't sure this is only a push.",
        ),
    ],
)
def test_pushes_are_oracles_only_when_given_and_never_to_main(given, note, verdict, why) -> None:
    assert delegation.stays_with_owner(given, note, verdict, NOW) == why


def test_a_delegated_push_tells_the_agent_where_the_owners_word_came_from() -> None:
    told = delegation.decision_message({"id": "D1"}, "Yes, push fix/alerts.", push=True)
    assert "The owner gave Oracle approval of branch pushes and new pull requests" in told
    assert "not the owner's word" not in told
    assert delegation.valid_allow(None) == ["choices", "disputes", "commands"]  # pushes stay off


def test_a_workspace_inside_a_delegated_one_cannot_be_delegated_again(tmp_path) -> None:
    given = delegation.Delegations(tmp_path / "delegations.json")
    given.give("Duckterm/features", "g", 72, NOW)
    for overlapping in ("Duckterm", "Duckterm/features/web", "Duckterm/features"):
        with pytest.raises(ValueError, match="already has a delegation for Duckterm/features"):
            given.give(overlapping, "g", 72, NOW)
    assert given.give("Duckterm-site", "g", 72, NOW)["id"] == "D2"
