"""Ducky's Home route: who needs the owner, and what merged today."""

import asyncio
import dataclasses
import time

import pytest
from tests.runtime import test_ducky_push as push_fixtures

from duckterm.mobile.bridge import Bridge
from duckterm.mobile.grants import Grants

ALLOWED = push_fixtures.ALLOWED


@pytest.fixture
def app(tmp_path, monkeypatch):
    for server, directory in push_fixtures.app.__wrapped__(tmp_path, monkeypatch):
        # Home is a development flag on the Mac; the phone's Home route follows it.
        server.edition = dataclasses.replace(
            server.edition, features=server.edition.features | {"home"}
        )
        yield server, directory


def status_only_phone(server, directory):
    """The fixture's waiting phone, allowed to see status but not conversations."""
    grants = Grants(directory)
    phone = next(d for d in grants.devices() if d["status"] == "pending")
    grants.approve(phone["id"], capabilities=["status:read"])
    return server.phone_tokens[push_fixtures.WAITING]


def home(server, directory, token):
    (directory / "ducky-bridge.json").write_text("{}")
    headers = {"authorization": "Ducky " + token}
    return asyncio.run(Bridge(server, directory).dispatch("GET", "/v2/home", headers, b""))


def test_home_lists_open_waits_with_the_question_only_for_a_reader(app):
    server, directory = app
    server.history.set_meta("agent", group="DuckTerm")
    server.relay.add(
        {"session_key": "agent", "kind": "question", "question": "Run build 12?", "created_at": 5}
    )
    # Offers don't wait on the owner, and an approval the agent no longer waits on is gone.
    server.relay.add({"session_key": "agent", "kind": "question", "urgency": "offer"})
    server.relay.add({"session_key": "agent", "kind": "approval", "approval_id": "answered"})
    approval = server.approvals.register(
        "agent", "Bash", {"command": "git push origin main"}, 9, blocking=True
    )
    server.relay.add(
        {
            "session_key": "agent",
            "kind": "approval",
            "approval_id": approval.id,
            "tool": "Bash",
            "detail": approval.detail,
            "created_at": 9,
        }
    )

    status, body = home(server, directory, server.phone_tokens[ALLOWED])
    assert status == 200
    assert [(n["kind"], n["text"], n["name"], n["folder"]) for n in body["needs"]] == [
        ("approval", "git push origin main", "main-qa-2", "DuckTerm"),
        ("question", "Run build 12?", "main-qa-2", "DuckTerm"),
    ]

    status, body = home(server, directory, status_only_phone(server, directory))
    assert status == 200
    assert [(n["kind"], n["text"]) for n in body["needs"]] == [
        ("approval", None),
        ("question", None),
    ]


def test_home_hides_test_sessions_and_revoked_phones(app):
    server, directory = app
    server.history.session = push_fixtures.HistoryStore.session.__get__(server.history)
    server.relay.add({"session_key": "agent", "kind": "question", "question": "Hidden?"})
    status, body = home(server, directory, server.phone_tokens[ALLOWED])
    assert status == 200 and body["needs"] == []

    grants = Grants(directory)
    grants.revoke(
        next(d["id"] for d in grants.devices() if d.get("account", {}).get("phone_id") == ALLOWED)
    )
    status, body = home(server, directory, server.phone_tokens[ALLOWED])
    assert status in {401, 403} and "needs" not in body


def test_home_lists_pull_requests_merged_in_the_last_day(app, monkeypatch):
    server, directory = app
    now = int(time.time() * 1000)
    pulse = [
        {
            "kind": "pr",
            "at": now - 60_000,
            "title": "#604 Ducky pushes name the agent",
            "repo": "duckterm",
        },
        {"kind": "release", "at": now - 90_000, "title": "v0.4.230", "repo": "duckterm"},
        {"kind": "artifact", "at": now - 95_000, "title": "Mock", "session_key": "agent"},
        {"kind": "pr", "at": now - 25 * 3_600_000, "title": "#590 Yesterday", "repo": "duckterm"},
    ]

    async def events():
        return pulse

    monkeypatch.setattr(server, "pulse_events", events)
    status, body = home(server, directory, server.phone_tokens[ALLOWED])
    assert status == 200
    assert body["merged"] == [
        {
            "number": 604,
            "title": "Ducky pushes name the agent",
            "repo": "duckterm",
            "at": now - 60_000,
        }
    ]


def test_home_is_off_when_the_macs_home_flag_is(app):
    server, directory = app
    server.edition = dataclasses.replace(
        server.edition, features=server.edition.features - {"home"}
    )
    status, body = home(server, directory, server.phone_tokens[ALLOWED])
    assert status == 404 and "needs" not in body
