"""The Mac's push notifier: which events push, to which phones, and how often."""

import asyncio
import json
import secrets

import pytest

from duckterm.core import events
from duckterm.editions import LITE
from duckterm.mobile import account, sealed
from duckterm.mobile.bridge import Bridge
from duckterm.mobile.grants import Grants
from duckterm.mobile.push import QUIET_SECONDS, Notifier
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

ALLOWED, WAITING = "a" * 32, "b" * 32
PUSH_KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    history = HistoryStore(tmp_path / "state.sqlite", edition=LITE)
    server = Server(history=history, edition=LITE)
    history.record(
        {
            "_id": "push",
            "_ts": 1,
            "event_type": "SessionStart",
            "session_key": "agent",
            "test": True,
        }
    )
    # The row stays test:true on disk; the notifier sees it as an ordinary agent.
    session = history.session
    history.session = lambda key: (
        {**session(key), "test": False} if key == "agent" else session(key)
    )
    history.set_meta("agent", name="main-qa-2")
    grants = Grants(tmp_path)
    tokens = {}
    for phone_id in (ALLOWED, WAITING):
        claims = {
            "phone_id": phone_id,
            "phone_name": "Utsav's iPhone",
            "login": "octo",
            "nonce": secrets.token_hex(16),
            "expires_at": 2**40,
        }
        tokens[phone_id] = secrets.token_urlsafe(32)
        device = grants.claim_account(tokens[phone_id], claims, "1234")
        if phone_id == ALLOWED:
            grants.approve(
                device["id"], capabilities=["status:read", "conversation:read", "session:send"]
            )
    # A phone paired by invitation has no account to push through.
    invite = grants.invite()["invite"]
    grants.approve(grants.claim(invite, secrets.token_urlsafe(32), "QR iPhone")["id"])
    server.phone_tokens = tokens
    yield server, tmp_path
    history.purge_test_sessions()
    history.close()


def run_notifier(server, directory, published, now):
    sent = []

    def send(_directory, phones, kind, messages):
        sent.append((phones, kind))
        server.sealed_messages.append(messages)
        if kind == "finished":
            raise account.AccountError("Can't reach the sign-in service")

    server.sealed_messages = []
    notifier = Notifier(server, directory, send=send, clock=lambda: now[0])

    async def run():
        task = asyncio.create_task(notifier.run())
        await asyncio.sleep(0)
        for event, advance in published:
            now[0] += advance
            server.bus.publish(event)
            await asyncio.sleep(0.05)
        task.cancel()

    asyncio.run(run())
    return sent


def test_only_allowed_account_phones_hear_about_waiting_and_finished_agents(app):
    server, directory = app
    agent = {"session_key": "agent"}
    sent = run_notifier(
        server,
        directory,
        [
            ({"event_type": events.NOTIFICATION, **agent}, 0),
            # Inside the quiet window: a second request for the owner adds nothing.
            ({"event_type": events.PERMISSION_REQUEST, **agent}, 1),
            ({"event_type": events.PRE_TOOL_USE, **agent}, QUIET_SECONDS),
            ({"event_type": events.STOP, **agent}, 0),
            # But an agent that needs the owner right after another finished still pushes,
            # and a service that can't be reached never stops the notifier.
            ({"event_type": events.NOTIFICATION, **agent}, 1),
            ({"event_type": events.STOP, "session_key": "agent", "test": True}, QUIET_SECONDS),
        ],
        [1000.0],
    )
    assert sent == [([ALLOWED], "attention"), ([ALLOWED], "finished"), ([ALLOWED], "attention")]


def opened(messages):
    message = messages[ALLOWED]
    return json.loads(sealed.unseal(sealed.decode_key(PUSH_KEY), message["sealed"])), message


def give_key(server, directory, phone=ALLOWED, key=PUSH_KEY):
    (directory / "ducky-bridge.json").write_text("{}")
    headers = {"authorization": "Ducky " + server.phone_tokens[phone]}
    body = json.dumps({"key": key}).encode()
    return asyncio.run(Bridge(server, directory).dispatch("POST", "/v2/push-key", headers, body))


def test_the_push_names_the_agent_and_why_sealed_for_the_phone_alone(app):
    server, directory = app
    assert give_key(server, directory)[0] == 200
    server.relay.add(
        {"session_key": "agent", "kind": "question", "question": "Start the Kaho run now?"}
    )
    agent = {"session_key": "agent"}
    run_notifier(
        server,
        directory,
        [
            (
                {"event_type": events.NOTIFICATION, "notification_type": "owner_question", **agent},
                0,
            ),
            (
                {
                    "event_type": events.PERMISSION_REQUEST,
                    "tool_name": "Bash",
                    "tool_input": {"command": "git push origin main"},
                    **agent,
                },
                QUIET_SECONDS,
            ),
            ({"event_type": events.STOP, **agent}, QUIET_SECONDS),
        ],
        [1000.0],
    )
    asked, approval, finished = (opened(m) for m in server.sealed_messages)
    assert asked[0] == {
        "kind": "attention",
        "session": "agent",
        "name": "main-qa-2",
        "reason": "Asked: Start the Kaho run now?",
        "reply": True,
    }
    assert approval[0]["reason"] == "Wants to run: git push origin main\nApprove on your Mac"
    assert approval[0]["reply"] is False
    assert finished[0]["reason"] == "Finished its turn"
    # One opaque tag per agent groups and replaces its pushes; it isn't the session key.
    assert (
        asked[1]["thread"]
        == finished[1]["thread"]
        == sealed.thread(sealed.decode_key(PUSH_KEY), "agent")
    )
    assert "Kaho" not in asked[1]["sealed"] and set(server.sealed_messages[0]) == {ALLOWED}


def test_a_phone_without_reading_or_sending_access_gets_less(app):
    server, directory = app
    give_key(server, directory)
    with Grants(directory).locked(write=True) as state:
        for device in state["devices"].values():
            if device.get("account", {}).get("phone_id") == ALLOWED:
                device["capabilities"] = ["status:read"]
    server.relay.add({"session_key": "agent", "kind": "question", "question": "Secret plan?"})
    run_notifier(
        server, directory, [({"event_type": events.NOTIFICATION, "session_key": "agent"}, 0)], [1.0]
    )
    content, _ = opened(server.sealed_messages[0])
    assert content["reason"] == "Needs you" and content["reply"] is False


def test_idle_notices_stay_quiet_and_each_agent_that_needs_you_pushes(app):
    server, directory = app
    server.history.record(
        {
            "_id": "other",
            "_ts": 2,
            "event_type": "SessionStart",
            "session_key": "other",
            "test": True,
        }
    )
    session = server.history.session
    server.history.session = lambda key: (
        {**session(key), "test": False} if key == "other" else session(key)
    )
    sent = run_notifier(
        server,
        directory,
        [
            (
                {
                    "event_type": events.NOTIFICATION,
                    "notification_type": "idle_prompt",
                    "session_key": "agent",
                },
                0,
            ),
            ({"event_type": events.NOTIFICATION, "session_key": "agent"}, 1),
            ({"event_type": events.NOTIFICATION, "session_key": "other"}, 1),
            ({"event_type": events.NOTIFICATION, "session_key": "agent"}, 1),
        ],
        [1000.0],
    )
    assert sent == [([ALLOWED], "attention"), ([ALLOWED], "attention")]
    # No key yet: the relay's fixed words, nothing sealed.
    assert server.sealed_messages == [{}, {}]


def test_only_an_allowed_account_phone_can_hand_over_a_valid_push_key(app):
    server, directory = app
    assert give_key(server, directory, key="not-a-key")[0] == 400
    assert give_key(server, directory, phone=WAITING)[0] == 403
    assert give_key(server, directory)[0] == 200
    targets = Grants(directory).push_targets()
    assert [(t["phone_id"], t["push_key"]) for t in targets] == [(ALLOWED, PUSH_KEY)]
    # Revoking the phone forgets its key with it.
    grants = Grants(directory)
    with grants.locked() as state:
        identifier = next(
            key
            for key, value in state["devices"].items()
            if value.get("account", {}).get("phone_id") == ALLOWED
        )
    grants.revoke(identifier)
    assert Grants(directory).push_targets() == []
    assert PUSH_KEY not in (directory / "ducky-grants.json").read_text()
