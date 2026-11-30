"""Real grants, TLS, and SQLite; the phone never receives desktop control authority."""

import asyncio
import base64
import hashlib
import json
import secrets
import ssl
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.runtime.test_session_api import dispatch

from duckterm.editions import CODE, FULL, LITE
from duckterm.mobile.bridge import Bridge, start
from duckterm.mobile.cli import configure, invitation
from duckterm.mobile.grants import Denied, Grants
from duckterm.mobile.snapshot import snapshot
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server


def visible_session_fixture(server, monkeypatch, keys):
    """Model ordinary session reads while every scratch SQLite row stays test:true."""
    visible = set(keys)
    history = server.history
    session, sessions, folders = history.session, history.sessions, history.folders
    analysis_sessions = history.analysis_sessions

    def view(row):
        return {**row, "test": False} if row and row["session_key"] in visible else row

    def folder_view(*, include_test=True):
        names = set(folders(include_test=include_test))
        if not include_test:
            for key in visible:
                row = session(key)
                group = row.get("grp") if row else None
                while group:
                    names.add(group)
                    group = group.rsplit("/", 1)[0] if "/" in group else None
        return sorted(names, key=str.lower)

    monkeypatch.setattr(history, "session", lambda key: view(session(key)))
    monkeypatch.setattr(history, "sessions", lambda: [view(row) for row in sessions()])

    def analysis_view(*args, **kwargs):
        return [view(row) for row in analysis_sessions(*args, **{**kwargs, "include_test": True})]

    monkeypatch.setattr(history, "analysis_sessions", analysis_view)
    monkeypatch.setattr(history, "folders", folder_view)
    return visible


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    history = HistoryStore(tmp_path / "state.sqlite", edition=LITE)
    server = Server(history=history, edition=LITE)
    history.record(
        {
            "_id": "initial",
            "_ts": 1,
            "event_type": "SessionStart",
            "session_key": "a",
            "runtime": "codex",
            "cwd": "/private/project",
            "prompt": "secret prompt",
            "test": True,
        }
    )
    history.set_meta("a", group="Work", name="Coding agent", notes="private owner notes")
    visible_session_fixture(server, monkeypatch, {"a"})
    yield server, tmp_path
    history.purge_test_sessions()
    history.close()


@pytest.mark.parametrize("expanded", [False, True])
def test_test_sessions_and_inferred_folders_never_reach_phone(app, expanded):
    server, _ = app
    history = server.history
    history.create_folder("Explicit/Empty")
    history.record(
        {
            "_id": "hidden-start",
            "_ts": 10,
            "event_type": "SessionStart",
            "session_key": "hidden-test",
            "runtime": "codex",
            "test": True,
        }
    )
    history.set_meta("hidden-test", name="PRIVATE_TEST_NAME")
    history._conn.execute(
        "UPDATE sessions SET grp='TestOnly/Nested' WHERE session_key='hidden-test'"
    )
    marker = server.bus.publish({"event_type": "FixtureCursor", "test": True})
    for state in ("idle", "waiting", "terminated", "stopped", "interrupted"):
        history.set_state("hidden-test", state, now=20)
        server.bus.publish(
            {
                "event_type": "Notification",
                "session_key": "hidden-test",
                "notification_type": "permission_prompt",
                "test": True,
            }
        )
        server.bus.publish(
            {"event_type": "Stop", "session_key": "hidden-test", "hook_event": True, "test": True}
        )
        result = snapshot(server, "host", 100, marker["_id"], include_inactive=expanded)
        assert [row["id"] for row in result["sessions"]] == ["a"]
        assert result["notices"] == []
        assert result["folders"] == ["Explicit", "Explicit/Empty", "Work"]
        assert "PRIVATE_TEST_NAME" not in json.dumps(result)
        assert "TestOnly" not in json.dumps(result)
    assert "TestOnly/Nested" in history.folders()  # Desktop default is unchanged.
    assert history._conn.execute("SELECT MIN(test) FROM sessions").fetchone()[0] == 1


def test_folder_test_filter_keeps_explicit_catalog_and_default_semantics(tmp_path):
    history = HistoryStore(tmp_path / "folders.sqlite")
    try:
        history.create_folder("Explicit/Empty")
        history.record(
            {
                "_id": "folder-test-start",
                "_ts": 1,
                "event_type": "SessionStart",
                "session_key": "folder-test",
                "test": True,
            }
        )
        history._conn.execute(
            "UPDATE sessions SET grp='Inferred/TestOnly' WHERE session_key='folder-test'"
        )
        assert history.folders() == ["Explicit", "Explicit/Empty", "Inferred", "Inferred/TestOnly"]
        assert history.folders(include_test=False) == ["Explicit", "Explicit/Empty"]
        history.create_folder("Inferred/TestOnly")
        assert history.folders(include_test=False) == history.folders()
    finally:
        history.purge_test_sessions()
        history.close()


def paired(grants):
    invitation = grants.invite()
    token = secrets.token_urlsafe(32)
    pending = grants.claim(invitation["invite"], token, "Test iPhone")
    return token, pending


def test_pairing_needs_owner_approval_and_revocation_is_immediate(tmp_path):
    grants = Grants(tmp_path)
    token, pending = paired(grants)
    assert pending["status"] == "pending"
    with pytest.raises(Denied):
        grants.authenticate(token)
    assert grants.authenticate(token, pending=True)["status"] == "pending"
    grants.approve(pending["id"])
    assert Grants(tmp_path).authenticate(token)["status"] == "active"
    assert token not in grants.path.read_text()
    assert "token_hash" not in json.dumps(grants.devices())
    assert grants.path.stat().st_mode & 0o777 == 0o600
    grants.revoke(pending["id"])
    with pytest.raises(Denied):
        Grants(tmp_path).authenticate(token)


def test_invitation_claim_is_single_use_but_lost_response_can_retry(tmp_path):
    grants = Grants(tmp_path)
    invite = grants.invite(now=100)
    token = secrets.token_urlsafe(32)
    first = grants.claim(invite["invite"], token, "Phone", now=101)
    assert grants.claim(invite["invite"], token, "Phone", now=102) == first
    with pytest.raises(Denied):
        grants.claim(invite["invite"], secrets.token_urlsafe(32), "Another phone", now=102)
    with pytest.raises(Denied):
        grants.claim(invite["invite"], token, "Phone", now=701)
    with pytest.raises(Denied):
        grants.approve(first["id"], now=702)


def test_all_editions_provide_only_the_phone_projection(app):
    server, _ = app
    for edition in (LITE, CODE, FULL):
        server.edition = edition
        result = snapshot(server, "host", 100)
        assert result["read_only"] is True
        assert result["folders"] == ["Work"]
        assert result["sessions"] == [
            {
                "id": "a",
                "name": "Coding agent",
                "folder": "Work",
                "runtime": "codex",
                "state": "busy",
                "observed_at": 1,
                "approval_visibility": "terminal_only",
            }
        ]
        serialized = json.dumps(result)
        for secret in ("secret prompt", "private owner notes", "/private/project", server.token):
            assert secret not in serialized
    server.history.set_state("a", "stopped", now=2)
    assert snapshot(server, "host", 100)["sessions"] == []


@pytest.mark.parametrize("edition", [LITE, CODE, FULL])
@pytest.mark.parametrize(
    "state",
    [
        "busy",
        "waiting",
        "idle",
        "unknown",
        "terminated",
        "stopped",
        "interrupted",
        "archived",
        "merged",
    ],
)
def test_optional_inactive_projection_matches_desktop_without_changing_v1(app, edition, state):
    server, _ = app
    server.edition = edition
    server.history.set_meta("a", group="Work/Nested")
    server.history.set_state("a", state, now=2)
    old = snapshot(server, "host", 100)
    expanded = snapshot(server, "host", 100, include_inactive=True)
    assert bool(old["sessions"]) == (state in {"busy", "waiting", "idle", "unknown"})
    assert bool(expanded["sessions"]) == (state not in {"archived", "merged"})
    assert expanded["version"] == 1  # Bridge owns the v2 envelope, not this projection.
    if expanded["sessions"]:
        item = expanded["sessions"][0]
        assert item["state"] == state and item["folder"] == "Work/Nested"
        assert set(item) == {
            "id",
            "name",
            "folder",
            "runtime",
            "state",
            "observed_at",
            "approval_visibility",
        }
    assert expanded["folders"] == ["Work", "Work/Nested"]


@pytest.mark.parametrize("state", ["terminated", "stopped", "interrupted"])
def test_inactive_rows_do_not_gain_live_notifications(app, state):
    server, _ = app
    marker = server.bus.publish(
        {"event_type": "UserPromptSubmit", "session_key": "a", "test": True}
    )
    server.bus.publish({"event_type": "Stop", "session_key": "a", "hook_event": True, "test": True})
    server.bus.publish(
        {
            "event_type": "Notification",
            "notification_type": "permission_prompt",
            "session_key": "a",
            "test": True,
        }
    )
    server.history.set_state("a", state, now=2)
    result = snapshot(server, "host", 100, marker["_id"], include_inactive=True)
    assert len(result["sessions"]) == 1
    assert result["notices"] == [] and result["reset"] is False


def test_notifications_are_observed_turns_and_attention_with_replay_detection(app):
    server, _ = app
    initial = server.bus.publish(
        {"event_type": "UserPromptSubmit", "session_key": "a", "test": True}
    )
    server.bus.publish(
        {
            "event_type": "Stop",
            "session_key": "a",
            "hook_event": True,
            "stop_hook_active": True,
            "test": True,
        }
    )
    server.bus.publish(
        {
            "event_type": "Stop",
            "session_key": "a",
            "hook_event": True,
            "agent_id": "child",
            "test": True,
        }
    )
    end = server.bus.publish(
        {
            "event_type": "Stop",
            "session_key": "a",
            "hook_event": True,
            "stop_hook_active": False,
            "test": True,
        }
    )
    attention = server.bus.publish(
        {
            "event_type": "Notification",
            "session_key": "a",
            "notification_type": "permission_prompt",
            "test": True,
        }
    )
    result = snapshot(server, "host", 100, initial["_id"])
    assert [(n["kind"], n["id"]) for n in result["notices"]] == [
        ("turn_finished", end["_id"]),
        ("attention", attention["_id"]),
    ]
    assert snapshot(server, "host", 100, result["cursor"])["notices"] == []
    assert snapshot(server, "host", 100)["notices"] == []
    reset = snapshot(server, "host", 100, "previousprocess")
    assert reset["reset"] is True and reset["notices"] == []


def test_first_notification_after_an_empty_snapshot_is_delivered_without_replay(app):
    server, _ = app
    initial = snapshot(server, "host", 100, initial_cursor="emptyring")
    assert initial["cursor"] == "emptyring" and initial["notices"] == []
    attention = server.bus.publish(
        {
            "event_type": "Notification",
            "notification_type": "permission_prompt",
            "session_key": "a",
            "test": True,
        }
    )
    current = snapshot(server, "host", 200, initial["cursor"], initial_cursor="emptyring")
    assert [notice["id"] for notice in current["notices"]] == [attention["_id"]]
    assert not current["reset"]
    assert (
        snapshot(server, "host", 300, current["cursor"], initial_cursor="emptyring")["notices"]
        == []
    )
    restarted = snapshot(server, "host", 300, initial["cursor"], initial_cursor="newbridge")
    assert restarted["reset"] and restarted["notices"] == []
    for _ in range(500):
        server.bus.publish({"event_type": "Notification", "session_key": "a", "test": True})
    overrun = snapshot(server, "host", 400, initial["cursor"], initial_cursor="emptyring")
    assert overrun["reset"] and overrun["notices"] == []


def test_bridge_rejects_desktop_reads_mutations_and_cross_credential_use(app):
    server, root = app
    (root / "ducky-bridge.json").write_text("{}")
    bridge = Bridge(server, root)
    token, device = paired(bridge.grants)
    bridge.grants.approve(device["id"])
    headers = {"authorization": "Ducky " + token}

    async def run():
        assert (await bridge.dispatch("GET", "/v1/snapshot", headers, b""))[0] == 200
        for method, route in [
            ("GET", "/"),
            ("GET", "/events"),
            ("GET", "/sessions/a/messages"),
            ("GET", "/file?path=anything"),
            ("POST", "/sessions/a/input"),
            ("POST", "/sessions/a/stop"),
            ("POST", "/approvals/a/decide"),
            ("POST", "/file"),
            ("DELETE", "/sessions/a"),
            ("POST", "/v1/snapshot"),
        ]:
            assert (await bridge.dispatch(method, route, headers, b"{}"))[0] == 404
        assert (
            await bridge.dispatch("GET", "/v1/snapshot", {"x-duckterm-token": server.token}, b"")
        )[0] == 403
        assert (
            await bridge.dispatch(
                "GET", "/v1/snapshot", {**headers, "origin": "https://evil.example"}, b""
            )
        )[0] == 403
        bridge.grants.revoke(device["id"])
        assert (await bridge.dispatch("GET", "/v1/snapshot", headers, b""))[0] == 403

    asyncio.run(run())
    for path in ("/sessions/a/stop", "/sessions/a/input", "/file", "/approvals/a/decide"):
        assert dispatch(server, "POST", path, headers, b"{}")[0] == 401


def test_tls_pairing_snapshot_and_disable_on_real_socket(app):
    server, root = app
    configure(root, "127.0.0.1", 4430)
    payload = json.loads(
        base64.urlsafe_b64decode(parse_qs(urlsplit(invitation(root)).query)["invite"][0] + "==")
    )
    assert (
        payload["certificate_sha256"]
        == hashlib.sha256(
            ssl.PEM_cert_to_DER_cert((root / "ducky-cert.pem").read_text())
        ).hexdigest()
    )
    # Dynamic listener port avoids touching any other instance.
    config = json.loads((root / "ducky-bridge.json").read_text())
    config["port"] = 0
    (root / "ducky-bridge.json").write_text(json.dumps(config))
    token = secrets.token_urlsafe(32)

    async def run():
        bridge = await start(server)
        assert bridge is not None
        port = bridge.listener.sockets[0].getsockname()[1]
        context = ssl.create_default_context(cafile=str(root / "ducky-cert.pem"))

        async def request(method, path, body=None, auth=None):
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, ssl=context, server_hostname="127.0.0.1"
            )
            data = json.dumps(body).encode() if body is not None else b""
            head = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            head += f"Content-Length: {len(data)}\r\n"
            if auth:
                head += "Authorization: Ducky " + auth + "\r\n"
            writer.write(head.encode() + b"\r\n" + data)
            await writer.drain()
            raw = await reader.read()
            writer.close()
            await writer.wait_closed()
            headers, response = raw.split(b"\r\n\r\n", 1)
            assert b"Cache-Control: no-store" in headers
            return int(headers.split()[1]), json.loads(response)

        try:
            code, pending = await request(
                "POST",
                "/v1/pair",
                {"invite": payload["invite"], "token": token, "name": "Test phone"},
            )
            assert code == 202 and pending["status"] == "pending"
            assert (await request("GET", "/v1/snapshot", auth=token))[0] == 403
            bridge.grants.approve(pending["id"])
            code, data = await request("GET", "/v1/snapshot", auth=token)
            assert code == 200 and data["sessions"][0]["name"] == "Coding agent"
            (root / "ducky-bridge.json").unlink()
            assert (await request("GET", "/v1/snapshot", auth=token))[0] == 503
            (root / "ducky-bridge.json").write_text(json.dumps(config))
            assert (await request("GET", "/v1/snapshot", auth=token))[0] == 200
            bridge.grants.revoke(pending["id"])
            assert (await request("GET", "/v1/snapshot", auth=token))[0] == 403
            await request("GET", "/v2/messages?request_id=secret-id", auth=token)
            await request("GET", "/private-session-name", auth=token)
            await request("\x1b]0;title\x07", "/v2/snapshot", auth=token)
            log = root / "ducky-bridge.log"
            lines = log.read_text().splitlines()
            assert [line.split()[2:5] for line in lines[:3]] == [
                ["POST", "/v1/pair", "202"],
                ["GET", "/v1/snapshot", "403"],
                ["GET", "/v1/snapshot", "200"],
            ]
            assert lines[-3].split()[1:4] == ["127.0.0.1", "GET", "/v2/messages"]
            assert lines[-2].split()[2:4] == ["GET", "unknown"]
            assert lines[-1].split()[2:4] == ["?", "/v2/snapshot"]
            text = log.read_text()
            assert token not in text and "secret-id" not in text and "private-session" not in text
            assert "\x1b" not in text and "title" not in text
            assert log.stat().st_mode & 0o777 == 0o600
        finally:
            await bridge.close()

    asyncio.run(run())


def test_events_answer_on_change_after_the_wait_and_never_after_revocation(app, monkeypatch):
    import duckterm.mobile.bridge as bridge_module

    server, root = app
    (root / "ducky-bridge.json").write_text("{}")
    bridge = Bridge(server, root)
    token, device = paired(bridge.grants)
    bridge.grants.approve(device["id"])
    headers = {"authorization": "Ducky " + token}
    monkeypatch.setattr(bridge_module, "EVENTS_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(bridge_module, "EVENTS_COALESCE_SECONDS", 0)

    async def events(cursor):
        return await bridge.dispatch("GET", f"/v2/events?cursor={cursor}", headers, b"")

    async def run():
        _, first = await bridge.dispatch("GET", "/v2/snapshot", headers, b"")
        cursor = first["cursor"]
        # Nothing new: the request waits out its budget and says so.
        code, idle = await events(cursor)
        assert code == 200 and idle["changed"] is False and idle["cursor"] == cursor
        # An event during the wait answers it with the new cursor.
        waiting = asyncio.create_task(events(cursor))
        await asyncio.sleep(0.05)
        assert not waiting.done()
        published = server.bus.publish({"event_type": "Stop", "session_key": "a", "test": True})
        code, changed = await asyncio.wait_for(waiting, 1)
        assert code == 200 and changed["changed"] is True
        assert changed["cursor"] == published["_id"]
        # A phone that missed events gets an answer at once.
        code, behind = await asyncio.wait_for(events(cursor), 0.1)
        assert code == 200 and behind["changed"] is True
        # Revocation during the wait wins over the answer.
        waiting = asyncio.create_task(events(published["_id"]))
        await asyncio.sleep(0.05)
        bridge.grants.revoke(device["id"])
        assert (await asyncio.wait_for(waiting, 1))[0] == 403
        for bad in ("", "not-alnum!", "a" * 65):
            assert (await events(bad))[0] in {400, 403}

    asyncio.run(run())


def test_phone_connection_is_reused_only_after_an_authorized_keep_alive_request(app):
    server, root = app
    configure(root, "127.0.0.1", 4430)
    config = json.loads((root / "ducky-bridge.json").read_text())
    config["port"] = 0
    (root / "ducky-bridge.json").write_text(json.dumps(config))

    async def run():
        bridge = await start(server)
        assert bridge is not None
        token, device = paired(bridge.grants)
        bridge.grants.approve(device["id"])
        port = bridge.listener.sockets[0].getsockname()[1]
        context = ssl.create_default_context(cafile=str(root / "ducky-cert.pem"))

        async def exchange(reader, writer, path, auth):
            head = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: keep-alive\r\n"
            head += f"Authorization: Ducky {auth}\r\n\r\n"
            writer.write(head.encode())
            await writer.drain()
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 2)
            length = int(raw.split(b"Content-Length: ")[1].split(b"\r\n")[0])
            body = await reader.readexactly(length)
            return int(raw.split()[1]), raw, json.loads(body)

        try:
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, ssl=context, server_hostname="127.0.0.1"
            )
            for _ in range(3):
                code, raw, _ = await exchange(reader, writer, "/v2/snapshot", token)
                assert code == 200 and b"Connection: keep-alive" in raw
            # A refused request closes the connection, so failures never ride a kept one.
            code, raw, _ = await exchange(reader, writer, "/v2/snapshot", "x" * 43)
            assert code == 403 and b"Connection: close" in raw
            assert await asyncio.wait_for(reader.read(), 2) == b""
            writer.close()
            # An unauthenticated first request is never kept, even when it asks.
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, ssl=context, server_hostname="127.0.0.1"
            )
            code, raw, _ = await exchange(reader, writer, "/v2/snapshot", "y" * 43)
            assert code == 403 and await asyncio.wait_for(reader.read(), 2) == b""
            writer.close()
            lines = (root / "ducky-bridge.log").read_text().splitlines()
            assert [line.split()[2:5] for line in lines] == [
                ["GET", "/v2/snapshot", "200"],
                ["GET", "/v2/snapshot", "200"],
                ["GET", "/v2/snapshot", "200"],
                ["GET", "/v2/snapshot", "403"],
                ["GET", "/v2/snapshot", "403"],
            ]
        finally:
            await bridge.close()

    asyncio.run(run())


def test_close_does_not_wait_for_a_pending_events_request(app):
    server, root = app
    configure(root, "127.0.0.1", 4430)
    config = json.loads((root / "ducky-bridge.json").read_text())
    config["port"] = 0
    (root / "ducky-bridge.json").write_text(json.dumps(config))

    async def run():
        bridge = await start(server)
        token, device = paired(bridge.grants)
        bridge.grants.approve(device["id"])
        port = bridge.listener.sockets[0].getsockname()[1]
        context = ssl.create_default_context(cafile=str(root / "ducky-cert.pem"))
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", port, ssl=context, server_hostname="127.0.0.1"
        )
        cursor = bridge.latest_cursor()
        writer.write(
            f"GET /v2/events?cursor={cursor} HTTP/1.1\r\nHost: x\r\n"
            f"Authorization: Ducky {token}\r\n\r\n".encode()
        )
        await writer.drain()
        await asyncio.sleep(0.2)
        assert bridge.handlers
        await asyncio.wait_for(bridge.close(), 2)
        writer.close()

    asyncio.run(run())


def test_unconfigured_bridge_creates_no_identity_or_listener(app):
    server, root = app
    before = set(root.iterdir())
    assert asyncio.run(start(server)) is None
    assert set(root.iterdir()) == before


def test_broken_optional_bridge_does_not_stop_the_desktop(app, monkeypatch):
    from unittest.mock import AsyncMock

    server, root = app
    configure(root, "127.0.0.1", 4430)
    monkeypatch.setattr(server.orchestrator, "reconcile", AsyncMock(return_value=[]))
    broken_start = AsyncMock(side_effect=ValueError("bad TLS identity"))
    monkeypatch.setattr("duckterm.mobile.manager.start", broken_start)
    original_start = asyncio.start_server

    async def run():
        listening = asyncio.get_running_loop().create_future()

        async def capture(*args, **kwargs):
            listener = await original_start(*args, **kwargs)
            listening.set_result(listener.sockets[0].getsockname()[1])
            return listener

        monkeypatch.setattr(asyncio, "start_server", capture)
        task = asyncio.create_task(server.serve("127.0.0.1", 0))
        try:
            port = await asyncio.wait_for(listening, 5)
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(
                (
                    f"GET /sessions HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                    f"X-Duckterm-Token: {server.token}\r\n\r\n"
                ).encode()
            )
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), 5)
            assert response.startswith(b"HTTP/1.1 200")
            assert b"Coding agent" in response
            assert broken_start.called
            writer.close()
            await writer.wait_closed()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_identity_replacement_recovers_address_and_revokes_old_phones(tmp_path):
    configure(tmp_path, "192.168.1.20", 4431)
    grants = Grants(tmp_path)
    old_token, device = paired(grants)
    grants.approve(device["id"])
    old_invite = grants.invite()
    old_cert = (tmp_path / "ducky-cert.pem").read_bytes()
    with pytest.raises(ValueError, match="setup --replace"):
        configure(tmp_path, "192.168.1.35", 4431)
    assert grants.authenticate(old_token)["status"] == "active"
    configure(tmp_path, "192.168.1.35", 4431, replace=True)
    assert (tmp_path / "ducky-cert.pem").read_bytes() != old_cert
    assert json.loads((tmp_path / "ducky-bridge.json").read_text())["address"] == "192.168.1.35"
    assert grants.devices() == []
    with pytest.raises(Denied):
        grants.authenticate(old_token)
    with pytest.raises(Denied):
        grants.claim(old_invite["invite"], secrets.token_urlsafe(32), "Old invite")
    new_invite = grants.invite()
    assert new_invite["host_id"] != old_invite["host_id"]
    assert (
        grants.claim(new_invite["invite"], secrets.token_urlsafe(32), "New phone")["status"]
        == "pending"
    )


def test_failed_certificate_generation_preserves_existing_access(tmp_path, monkeypatch):
    import subprocess

    from duckterm.mobile import cli

    configure(tmp_path, "127.0.0.1", 4431)
    grants = Grants(tmp_path)
    token, device = paired(grants)
    grants.approve(device["id"])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}

    def failed(*args, **kwargs):
        raise subprocess.TimeoutExpired("openssl", 30)

    monkeypatch.setattr(cli.subprocess, "run", failed)
    with pytest.raises(subprocess.TimeoutExpired):
        configure(tmp_path, "192.168.1.35", 4431, replace=True)
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == before
    assert grants.authenticate(token)["status"] == "active"


def test_bridge_log_is_private_bounded_and_never_follows_other_files(tmp_path):
    import os
    import threading

    from duckterm.mobile import bridge

    log = tmp_path / "ducky-bridge.log"
    bridge.record(tmp_path, "first")
    assert log.read_text() == "first\n" and log.stat().st_mode & 0o777 == 0o600
    log.chmod(0o644)
    bridge.record(tmp_path, "second")
    assert log.stat().st_mode & 0o777 == 0o600, "an older readable log is tightened"

    log.write_text("x" * (bridge.LOG_LIMIT - 3))
    bridge.record(tmp_path, "next")
    assert log.read_text() == "next\n", "rotates before an entry would pass the cap"
    assert (tmp_path / "ducky-bridge.log.1").stat().st_size == bridge.LOG_LIMIT - 3

    secret = tmp_path / "secret"
    secret.write_text("keep")
    log.unlink()
    log.symlink_to(secret)
    bridge.record(tmp_path, "via symlink")
    log.unlink()
    os.link(secret, log)
    bridge.record(tmp_path, "via hard link")
    assert secret.read_text() == "keep"

    log.unlink()
    os.mkfifo(log)
    writer = threading.Thread(target=bridge.record, args=(tmp_path, "fifo"), daemon=True)
    writer.start()
    writer.join(2)
    assert not writer.is_alive(), "a FIFO at the log path must not block the bridge"


def test_bridge_log_closes_its_descriptor_when_securing_it_fails(tmp_path, monkeypatch):
    import os

    from duckterm.mobile import bridge

    real_open = os.open
    opened = []

    def capture(*args, **kwargs):
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    def refuse(fd, mode):
        raise OSError("synthetic chmod failure")

    monkeypatch.setattr(bridge.os, "open", capture)
    monkeypatch.setattr(bridge.os, "fchmod", refuse)
    bridge.record(tmp_path, "test")
    monkeypatch.undo()
    leaked = []
    for fd in opened:
        try:
            os.fstat(fd)
        except OSError:
            continue
        leaked.append(fd)
        os.close(fd)
    assert opened and not leaked, "a suppressed setup error must not leak the open descriptor"


async def _started(server, root):
    configure(root, "127.0.0.1", 4430)
    config = json.loads((root / "ducky-bridge.json").read_text())
    config["port"] = 0
    (root / "ducky-bridge.json").write_text(json.dumps(config))
    bridge = await start(server)
    token, device = paired(bridge.grants)
    bridge.grants.approve(device["id"])
    port = bridge.listener.sockets[0].getsockname()[1]
    context = ssl.create_default_context(cafile=str(root / "ducky-cert.pem"))

    async def connect():
        return await asyncio.open_connection(
            "127.0.0.1", port, ssl=context, server_hostname="127.0.0.1"
        )

    return bridge, token, device, connect


async def _trickle(writer):
    for index in range(40):
        writer.write(f"X-Slow-{index}: 1\r\n".encode())
        await writer.drain()
        await asyncio.sleep(0.1)


def test_slow_headers_lose_the_connection_on_every_route(app, monkeypatch):
    import duckterm.mobile.bridge as bridge_module

    server, root = app
    monkeypatch.setattr(bridge_module, "HEADER_SECONDS", 0.3)

    async def run():
        bridge, _, _, connect = await _started(server, root)
        try:
            for path in ("/v2/events?cursor=a", "/v2/snapshot"):
                reader, writer = await connect()
                writer.write(f"GET {path} HTTP/1.1\r\n".encode())

                feeding = asyncio.create_task(_trickle(writer))
                # Unauthenticated: dropped after HEADER_SECONDS, never the events wait.
                assert await asyncio.wait_for(reader.read(), 2) == b""
                feeding.cancel()
                writer.close()
        finally:
            await bridge.close()

    asyncio.run(run())


def test_silent_tcp_holds_a_counted_slot_and_drops_before_any_tls_handshake(app, monkeypatch):
    import duckterm.mobile.bridge as bridge_module

    server, root = app
    monkeypatch.setattr(bridge_module, "HEADER_SECONDS", 0.5)
    monkeypatch.setattr(bridge_module, "CONNECTIONS_PER_PEER", 4)

    async def closed_within(reader, seconds):
        try:
            return await asyncio.wait_for(reader.read(), seconds) == b""
        except ConnectionError:
            return True

    async def run():
        bridge, token, _, connect = await _started(server, root)
        port = bridge.listener.sockets[0].getsockname()[1]
        try:
            # A real TLS client still gets its answer.
            reader, writer = await connect()
            writer.write(
                f"GET /v2/snapshot HTTP/1.1\r\nAuthorization: Ducky {token}\r\n\r\n".encode()
            )
            assert (await reader.readline()).startswith(b"HTTP/1.1 200")
            writer.close()
            await asyncio.sleep(0.05)
            # Plain TCP that never sends a ClientHello is counted before any handshake.
            held = [await asyncio.open_connection("127.0.0.1", port) for _ in range(4)]
            await asyncio.sleep(0.05)
            assert bridge.peers["127.0.0.1"] == 4
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            assert await closed_within(reader, 0.2)
            writer.close()
            # And loses its slot when the header budget runs out.
            for held_reader, _ in held:
                assert await closed_within(held_reader, 1.5)
            await asyncio.sleep(0.05)
            assert not bridge.peers
            for _, held_writer in held:
                held_writer.close()
        finally:
            await bridge.close()

    asyncio.run(run())


def test_one_device_holds_at_most_two_event_waits(app, monkeypatch):
    import duckterm.mobile.bridge as bridge_module

    server, root = app
    (root / "ducky-bridge.json").write_text("{}")
    bridge = Bridge(server, root)
    token, device = paired(bridge.grants)
    bridge.grants.approve(device["id"])
    headers = {"authorization": "Ducky " + token}
    monkeypatch.setattr(bridge_module, "EVENTS_WAIT_SECONDS", 0.5)

    async def run():
        cursor = bridge.latest_cursor()

        def events():
            return bridge.dispatch("GET", f"/v2/events?cursor={cursor}", headers, b"")

        waits = [asyncio.create_task(events()) for _ in range(2)]
        await asyncio.sleep(0.05)
        assert (await events())[0] == 429
        assert [(await wait)[0] for wait in waits] == [200, 200]
        # The slots come back once the waits answer.
        assert (await events())[0] == 200

    asyncio.run(run())


def test_one_address_cannot_take_every_connection(app, monkeypatch):
    import duckterm.mobile.bridge as bridge_module

    server, root = app
    monkeypatch.setattr(bridge_module, "CONNECTIONS_PER_PEER", 2)

    async def run():
        bridge, _, _, connect = await _started(server, root)
        try:
            held = [await connect() for _ in range(2)]
            await asyncio.sleep(0.1)
            # Over the cap the socket closes before any TLS handshake, so the client
            # sees the refusal as a reset during connect or an empty read after it.
            try:
                reader, writer = await connect()
            except (ConnectionError, ssl.SSLError):
                pass
            else:
                assert await asyncio.wait_for(reader.read(), 2) == b""
                writer.close()
            for _, held_writer in held:
                held_writer.close()
        finally:
            await bridge.close()

    asyncio.run(run())


def test_revoking_a_phone_closes_its_kept_and_waiting_connections(app, monkeypatch):
    import duckterm.mobile.bridge as bridge_module

    server, root = app
    monkeypatch.setattr(bridge_module, "REVOCATION_CHECK_SECONDS", 0.05)

    async def run():
        bridge, token, device, connect = await _started(server, root)
        try:
            kept_reader, kept_writer = await connect()
            kept_writer.write(
                f"GET /v2/snapshot HTTP/1.1\r\nHost: x\r\nConnection: keep-alive\r\n"
                f"Authorization: Ducky {token}\r\n\r\n".encode()
            )
            raw = await asyncio.wait_for(kept_reader.readuntil(b"\r\n\r\n"), 2)
            length = int(raw.split(b"Content-Length: ")[1].split(b"\r\n")[0])
            await kept_reader.readexactly(length)
            waiting_reader, waiting_writer = await connect()
            waiting_writer.write(
                f"GET /v2/events?cursor={bridge.latest_cursor()} HTTP/1.1\r\nHost: x\r\n"
                f"Authorization: Ducky {token}\r\n\r\n".encode()
            )
            await asyncio.sleep(0.2)
            assert not kept_reader.at_eof() and not waiting_reader.at_eof()
            bridge.grants.revoke(device["id"])
            assert await asyncio.wait_for(kept_reader.read(), 2) == b""
            assert await asyncio.wait_for(waiting_reader.read(), 2) == b""
            kept_writer.close()
            waiting_writer.close()
        finally:
            await bridge.close()

    asyncio.run(run())
