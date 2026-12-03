"""The Mac's push notifier: which events push, to which phones, and how often."""

import asyncio
import secrets

import pytest

from duckterm.core import events
from duckterm.editions import LITE
from duckterm.mobile import account
from duckterm.mobile.grants import Grants
from duckterm.mobile.push import QUIET_SECONDS, Notifier
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

ALLOWED, WAITING = "a" * 32, "b" * 32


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
    grants = Grants(tmp_path)
    for phone_id in (ALLOWED, WAITING):
        claims = {
            "phone_id": phone_id,
            "phone_name": "Utsav's iPhone",
            "login": "octo",
            "nonce": secrets.token_hex(16),
            "expires_at": 2**40,
        }
        device = grants.claim_account(secrets.token_urlsafe(32), claims, "1234")
        if phone_id == ALLOWED:
            grants.approve(device["id"])
    # A phone paired by invitation has no account to push through.
    invite = grants.invite()["invite"]
    grants.approve(grants.claim(invite, secrets.token_urlsafe(32), "QR iPhone")["id"])
    yield server, tmp_path
    history.purge_test_sessions()
    history.close()


def run_notifier(server, directory, published, now):
    sent = []

    def send(_directory, phones, kind):
        sent.append((phones, kind))
        if kind == "finished":
            raise account.AccountError("Can't reach the sign-in service")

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
