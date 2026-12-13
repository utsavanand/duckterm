import asyncio
import json
import os
import uuid
from unittest.mock import Mock

import pytest

from duckterm import edition_settings as settings
from duckterm import editions
from duckterm.core.session_api import APIError


@pytest.fixture
def home(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("DUCKTERM_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DUCKTERM_DESKTOP_PROFILE", "full")
    result = tmp_path / ".duckterm"
    result.mkdir()
    return result


def test_selection_default_off_and_preserves_other_data(home):
    (home / "sessions.fixture").write_text("untouched")
    with pytest.raises(APIError):
        settings.select(editions.FULL, {"id": "code"})
    assert not (home / "edition.json").exists()
    enabled = editions.EditionConfig("full", editions.FULL.features | {"edition_switch"})
    assert settings.select(enabled, {"id": "code"}) == {
        "saved": "code",
        "running": "full",
        "restart_required": True,
    }
    assert json.loads((home / "edition.json").read_text()) == {"id": "code"}
    assert (home / "sessions.fixture").read_text() == "untouched"
    assert editions.configured().name == "code"


@pytest.mark.parametrize("profile", ["lite", "code", "full-test"])
def test_legacy_and_test_profiles_cannot_switch(home, monkeypatch, profile):
    monkeypatch.setenv("DUCKTERM_DESKTOP_PROFILE", profile)
    with pytest.raises((APIError, ValueError)):
        settings.select(
            editions.EditionConfig("full", frozenset({"edition_switch"})), {"id": "code"}
        )


def test_explicit_override_cannot_report_switch_success(home, monkeypatch):
    monkeypatch.setenv("DUCKTERM_EDITION", "full")
    with pytest.raises(APIError, match="override"):
        settings.select(
            editions.EditionConfig("full", frozenset({"edition_switch"})), {"id": "code"}
        )


def test_subscription_sends_only_explicit_optin_and_exact_payload(home, monkeypatch):
    send = Mock(return_value=(200, True, 0))
    monkeypatch.setattr(settings, "send", send)

    async def run():
        subscription = settings.UpdateSubscription(home)
        subscription.start()
        await subscription.task
        send.assert_not_called()
        assert subscription.status() == {"state": "none"}
        result = await subscription.request({"email": " Example@example.test ", "subscribe": True})
        assert result["state"] == "pending"
        await subscription.task
        assert subscription.status() == {
            "state": "subscribed",
            "email": "example@example.test",
            "subscribe": True,
        }
        payload = send.call_args.args[0]
        assert set(payload) == {"email", "subscribe", "request_id", "app_version"}
        assert uuid.UUID(payload["request_id"]).version == 4
        assert (home / "account.json").stat().st_mode & 0o777 == 0o600
        await subscription.request({"email": "example@example.test", "subscribe": False})
        await subscription.task
        assert subscription.status() == {"state": "none"}
        assert not (home / "account.json").exists()

    asyncio.run(run())


def test_retries_are_bounded_persistent_and_keep_id(home, monkeypatch):
    now = [10000.0]
    monkeypatch.setattr(settings.time, "time", lambda: now[0])
    send = Mock(return_value=(429, False, 7200))
    monkeypatch.setattr(settings, "send", send)

    async def run():
        first = settings.UpdateSubscription(home)
        await first.request({"email": "fixture@example.test", "subscribe": False})
        await first.task
        assert first.status()["state"] == "pending"
        saved = json.loads((home / "account.json").read_text())
        assert saved["attempts"] == 1 and saved["next_at"] == 17200
        # Reopening the server too soon never sends again.
        await settings.UpdateSubscription(home).attempt()
        assert send.call_count == 1
        for _ in range(2):
            now[0] += 7200
            await settings.UpdateSubscription(home).attempt()
        assert send.call_count == 3
        assert len({call.args[0]["request_id"] for call in send.call_args_list}) == 1
        assert first.status()["state"] == "failed"
        assert first.status()["subscribe"] is False
        now[0] += 7200
        await first.attempt()
        assert send.call_count == 3

    asyncio.run(run())


def test_unsubscribe_supersedes_pending_subscribe(home, monkeypatch):
    send = Mock(return_value=(503, False, 0))
    monkeypatch.setattr(settings, "send", send)

    async def run():
        subscription = settings.UpdateSubscription(home)
        await subscription.request({"email": "fixture@example.test", "subscribe": True})
        await subscription.task
        first_id = send.call_args.args[0]["request_id"]
        await subscription.request({"email": "fixture@example.test", "subscribe": False})
        await subscription.task
        assert send.call_args.args[0]["subscribe"] is False
        assert send.call_args.args[0]["request_id"] != first_id
        assert subscription.status()["subscribe"] is False
        with pytest.raises(APIError, match="Unsubscribe"):
            await subscription.request({"email": "different@example.test", "subscribe": True})

    asyncio.run(run())


@pytest.mark.parametrize("code", [400, 413, 415, 302])
def test_permanent_errors_do_not_retry(home, monkeypatch, code):
    send = Mock(return_value=(code, False, 0))
    monkeypatch.setattr(settings, "send", send)

    async def run():
        sub = settings.UpdateSubscription(home)
        await sub.request({"email": "fixture@example.test", "subscribe": True})
        await sub.task
        assert sub.status()["state"] == "failed"
        await sub.attempt()
        assert send.call_count == 1

    asyncio.run(run())


def test_expired_and_malformed_records_never_send(home, monkeypatch):
    send = Mock(return_value=(200, True, 0))
    monkeypatch.setattr(settings, "send", send)
    (home / "account.json").write_text(
        json.dumps(
            {
                "state": "pending",
                "email": "fixture@example.test",
                "subscribe": True,
                "attempts": 0,
                "request_id": str(uuid.uuid4()),
                "next_at": 0,
                "created_at": 0,
            }
        )
    )
    sub = settings.UpdateSubscription(home)
    asyncio.run(sub.attempt())
    assert sub.status()["state"] == "failed"
    (home / "account.json").write_text('{"state":"pending"}')
    asyncio.run(sub.attempt())
    send.assert_not_called()
    with pytest.raises(APIError):
        sub.status()


def test_owner_routes_reject_unauthenticated_agents_and_flag_off(home):
    from duckterm.server import Server

    class Writer:
        data = b""

        def write(self, value):
            self.data += value

        async def drain(self):
            pass

    server = object.__new__(Server)
    server.token = "fixture-owner-secret"
    server.edition = editions.FULL
    server._backup_jobs = None
    server.update_subscription = settings.UpdateSubscription(home)

    async def request(headers, path="/edition/selection", method="POST", body=b'{"id":"code"}'):
        writer = Writer()
        await server._dispatch(method, path, asyncio.StreamReader(), writer, headers, body)
        return int(writer.data.split()[1])

    async def run():
        for path in ["/edition/selection", "/edition/subscription"]:
            assert await request({}, path) == 401
            assert await request({"authorization": "Bearer fixture-agent"}, path) == 403
            assert await request({"x-duckterm-token": server.token}, path) == 403
        assert not (home / "edition.json").exists()
        assert not (home / "account.json").exists()
        server.edition = editions.EditionConfig("full", editions.FULL.features | {"edition_switch"})
        assert await request({"x-duckterm-token": server.token}) == 200
        assert json.loads((home / "edition.json").read_text()) == {"id": "code"}
        server._backup_jobs = Mock(task=Mock(done=lambda: False))
        assert await request({"x-duckterm-token": server.token}, body=b'{"id":"full"}') == 409
        assert json.loads((home / "edition.json").read_text()) == {"id": "code"}

    asyncio.run(run())


def test_http_sender_uses_fixed_destination_no_origin_and_bounded_reply(monkeypatch):
    class Reply:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            assert size == 4097
            return b'{"ok":true}'

    opener = Mock()
    opener.open.return_value = Reply()
    factory = Mock(return_value=opener)
    monkeypatch.setattr(settings.urllib.request, "build_opener", factory)
    payload = {
        "email": "fixture@example.test",
        "subscribe": True,
        "request_id": str(uuid.uuid4()),
        "app_version": "0.1.0",
    }
    assert settings.send(payload) == (200, True, 0)
    request = opener.open.call_args.args[0]
    assert request.full_url == "https://duckteams.utsava.dev/api/updates-subscription"
    assert request.get_header("Origin") is None
    assert "fixture" not in str(request.headers)
    assert json.loads(request.data) == payload
    assert opener.open.call_args.kwargs == {"timeout": 5}
    assert factory.call_args.args == (settings._NoRedirect,)
    assert (
        settings._NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.test")
        is None
    )


def test_rejected_email_can_be_corrected_without_losing_uncertain_subscriptions(home, monkeypatch):
    send = Mock(return_value=(400, False, 0))
    monkeypatch.setattr(settings, "send", send)

    async def run():
        sub = settings.UpdateSubscription(home)
        await sub.request({"email": "wrong@example.test", "subscribe": True})
        await sub.task
        send.return_value = (200, True, 0)
        await sub.request({"email": "correct@example.test", "subscribe": True})
        await sub.task
        assert sub.status()["email"] == "correct@example.test"
        assert sub.status()["state"] == "subscribed"
        with pytest.raises(APIError):
            await sub.request({"email": "another@example.test", "subscribe": True})

    asyncio.run(run())
