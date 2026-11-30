"""Ducky's Ask DuckTerm shares the dashboard's Ask Oracle history: an "@agent" send
from the phone lands in that agent's inbox, its answer comes back into the chat,
and Clear empties the same history the dashboard clears."""

import asyncio
import json
import secrets
import uuid

import pytest
from tests.runtime.test_relay import world  # noqa: F401  (fixture)
from tests.runtime.test_session_api import call, dispatch, token_for

from duckterm.editions import EditionConfig
from duckterm.mobile.bridge import Bridge
from duckterm.mobile.grants import Grants

ALL = ["status:read", "conversation:read", "session:send", "analysis:oracle"]


@pytest.fixture
def phone(world, tmp_path):  # noqa: F811
    server, owner, _, history = world
    server.edition = EditionConfig(
        server.edition.name, server.edition.features | {"oracle", "oracle_messages"}
    )
    # The fixture's agent is test data on disk; the bridge sees an ordinary agent.
    session = history.session
    history.session = lambda key: {**session(key), "test": False} if session(key) else None
    directory = tmp_path / "ducky"
    directory.mkdir()
    (directory / "ducky-bridge.json").write_text("{}")
    bridge = Bridge(server, directory)

    def device(capabilities):
        grants = Grants(directory)
        token = secrets.token_urlsafe(32)
        claimed = grants.claim(grants.invite()["invite"], token, "iPhone")
        grants.approve(claimed["id"], capabilities=capabilities)
        return {"authorization": "Ducky " + token}

    def send(headers, method, path, body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        return asyncio.run(bridge.dispatch(method, path, headers, raw))

    return server, owner, history, device, send


def test_an_at_send_reaches_the_agents_inbox_and_its_answer_comes_back(phone) -> None:
    server, owner, history, device, send = phone
    reader = device(ALL)
    request = {"session_id": "pm", "text": "status of #446?", "request_id": str(uuid.uuid4())}
    status, body = send(reader, "POST", "/v2/oracle-chat", request)
    assert status == 200
    [sent] = body["messages"]
    assert (sent["q"], sent["to"], sent["reply"]["status"]) == (
        "@product-manager status of #446?",
        "product-manager",
        "queued",
    )
    # The dashboard shows the same exchange, and a retried send isn't sent twice.
    assert send(reader, "POST", "/v2/oracle-chat", request)[1]["messages"] == [sent]
    [shared] = dispatch(server, "GET", "/oracle/chat", owner)[1]["messages"]
    assert shared["q"] == sent["q"]

    call(
        history,
        token_for(history, "pm"),
        "POST",
        f"/questions/{sent['id']}/answer",
        {"text": "Rebased, CI green."},
    )
    [answered] = send(reader, "GET", "/v2/oracle-chat")[1]["messages"]
    assert answered["reply"] == {"status": "answered", "answer": "Rebased, CI green."}

    # Without conversation:read the phone sees who was messaged and that it answered,
    # not what either said.
    status_only = device(["status:read", "analysis:oracle"])
    [hidden] = send(status_only, "GET", "/v2/oracle-chat")[1]["messages"]
    assert (hidden["q"], hidden["a"]) == ("@product-manager", None)
    assert hidden["reply"] == {"status": "answered", "answer": None}
    # ...and can't send.
    assert (
        send(status_only, "POST", "/v2/oracle-chat", {**request, "request_id": str(uuid.uuid4())})[
            0
        ]
        == 403
    )


def test_clear_empties_the_history_the_dashboard_shows(phone) -> None:
    server, owner, _, device, send = phone
    reader = device(ALL)
    request = {"session_id": "pm", "text": "rebase #446", "request_id": str(uuid.uuid4())}
    assert send(reader, "POST", "/v2/oracle-chat", request)[0] == 200
    assert send(reader, "POST", "/v2/oracle-chat/clear", {})[1]["messages"] == []
    assert dispatch(server, "GET", "/oracle/chat", owner)[1]["messages"] == []


def test_a_phone_without_oracle_access_can_neither_read_nor_clear(phone) -> None:
    server, owner, _, device, send = phone
    dispatch(
        server,
        "POST",
        "/sessions/pm/message",
        owner,
        json.dumps({"text": "hi", "mode": "inbox", "oracle_chat": "@product-manager hi"}).encode(),
    )
    no_oracle = device(["status:read", "conversation:read", "session:send"])
    assert send(no_oracle, "GET", "/v2/oracle-chat")[0] == 403
    assert send(no_oracle, "POST", "/v2/oracle-chat/clear", {})[0] == 403
    assert len(dispatch(server, "GET", "/oracle/chat", owner)[1]["messages"]) == 1


@pytest.mark.parametrize(
    ("text", "status"),
    [("stop\x1b[2J", 400), ("bell\x07", 400), ("c1\x9b", 400), ("   ", 400), ("x" * 4097, 413)],
)
def test_an_at_send_refuses_control_characters_and_long_text(phone, text, status) -> None:
    server, owner, _, device, send = phone
    request = {"session_id": "pm", "text": text, "request_id": str(uuid.uuid4())}
    assert send(device(ALL), "POST", "/v2/oracle-chat", request)[0] == status
    assert dispatch(server, "GET", "/oracle/chat", owner)[1]["messages"] == []


def test_a_phone_send_has_its_own_key_namespace(phone) -> None:
    server, owner, history, device, send = phone
    request_id = str(uuid.uuid4())
    # The dashboard already used the same raw id for its own send.
    body = {"text": "first", "mode": "inbox", "request_key": request_id.replace("-", "")}
    assert (
        dispatch(server, "POST", "/sessions/pm/message", owner, json.dumps(body).encode())[0] == 200
    )
    request = {"session_id": "pm", "text": "second", "request_id": request_id}
    assert send(device(ALL), "POST", "/v2/oracle-chat", request)[0] == 200
    keys = [
        row[0] for row in history._conn.execute("SELECT idempotency_key FROM session_questions")
    ]
    # Both were sent: the phone's key can't collide with the dashboard's.
    assert len(keys) == 2 and sum(key.startswith("ducky:") for key in keys) == 1
