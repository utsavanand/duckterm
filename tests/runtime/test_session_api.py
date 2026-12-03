"""Real persistence and dispatch checks for session-scoped collaboration."""

import asyncio
import json
from pathlib import Path

import pytest

from duckterm.core.session_api import APIError
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    history = HistoryStore(tmp_path / "db.sqlite")
    for key, folder in [("a", "work/backend/a"), ("b", "work/backend/b"), ("c", "other")]:
        history.record(
            {"_id": key, "_ts": 1, "event_type": "SessionStart", "session_key": key, "test": True}
        )
        history.set_meta(key, name=f"Session {key}", group=folder, notes="private notes")
        history.set_intention(key, "private initial prompt")
    return history


def enroll(store: HistoryStore, key: str, root: str = "work") -> dict[str, str]:
    result = store.session_api.enroll(key, {"root": root, "purpose": "Published purpose"})
    return {"authorization": f"Bearer {result['token']}"}


def call(store: HistoryStore, headers: dict, method: str, path: str, body: object = None) -> tuple:
    return store.session_api.handle(
        method, "/api/v1/session" + path, headers, json.dumps(body or {}).encode()
    )


def ask(store: HistoryStore, headers: dict, idem: str = "request-1") -> dict:
    status, result = call(
        store,
        {**headers, "idempotency-key": idem},
        "POST",
        "/questions",
        {"target_session_id": "b", "question": "What contract should I use?"},
    )
    assert status in (200, 202)
    return result


def test_discovery_scopes_and_private_fields(store: HistoryStore) -> None:
    a = enroll(store, "a")
    enroll(store, "b")
    enroll(store, "c", "other")
    assert call(store, a, "GET", "/peers")[1]["sessions"] == []
    peers = call(store, a, "GET", "/peers?scope=parent")[1]["sessions"]
    assert [p["session_id"] for p in peers] == ["b"]
    assert peers[0]["name"] == "Session b"
    assert "private" not in json.dumps(peers)
    assert "token_hash" not in json.dumps(peers)
    assert call(store, a, "GET", "/peers?scope=grandparent")[1]["sessions"] == peers
    narrow = enroll(store, "a", "work/backend/a")
    with pytest.raises(APIError) as error:
        call(store, narrow, "GET", "/peers?scope=parent")
    assert error.value.status == 403


def test_exchange_and_restart(store: HistoryStore, tmp_path: Path) -> None:
    a, b = enroll(store, "a"), enroll(store, "b")
    question = ask(store, a)
    assert question["status"] == "queued"
    assert ask(store, a)["id"] == question["id"]
    inbox = call(store, b, "GET", "/inbox")[1]["messages"]
    assert inbox[0]["sender_name"] == "Session a"
    path = f"/questions/{question['id']}"
    call(store, b, "POST", path + "/accept")
    text = "Use this contract:\n\n" + "Full Unicode reply — 🦆\n" * 2000
    call(store, b, "POST", path + "/answer", {"text": text})
    store.close()
    reopened = HistoryStore(tmp_path / "db.sqlite")
    assert call(reopened, a, "GET", path)[1]["answer"] == text
    assert call(reopened, b, "POST", path + "/answer", {"text": text})[0] == 200
    with pytest.raises(APIError) as error:
        call(reopened, b, "POST", path + "/answer", {"text": "different"})
    assert error.value.status == 409
    reopened.close()


def test_forged_sender_wrong_recipient_and_outside_root(store: HistoryStore) -> None:
    a, b, c = enroll(store, "a"), enroll(store, "b"), enroll(store, "c", "other")
    question = ask(store, a)
    path = f"/questions/{question['id']}"
    for headers, method, suffix, body in [
        (c, "GET", "", {}),
        (c, "POST", "/answer", {"text": "fake"}),
        (a, "POST", "/answer", {"text": "fake"}),
        (b, "POST", "/cancel", {}),
    ]:
        with pytest.raises(APIError) as error:
            call(store, headers, method, path + suffix, body)
        assert error.value.status == 404
    with pytest.raises(APIError) as error:
        call(
            store,
            {**a, "idempotency-key": "forged"},
            "POST",
            "/questions",
            {"sender": "b", "target_session_id": "b", "question": "forged"},
        )
    assert error.value.status == 400
    with pytest.raises(APIError) as error:
        call(
            store,
            {**a, "idempotency-key": "outside"},
            "POST",
            "/questions",
            {"target_session_id": "c", "question": "hello"},
        )
    assert error.value.status == 404


@pytest.mark.parametrize("action", ["terminate", "archive", "end", "delete"])
def test_revocation_is_permanent_and_cancels_pending(store: HistoryStore, action: str) -> None:
    a = enroll(store, "a")
    b = enroll(store, "b")
    ask(store, a)
    if action == "terminate":
        store.set_state("a", "terminated")
        store.set_state("a", "busy")
    elif action == "archive":
        store.record(
            {
                "_id": "archive",
                "_ts": 2,
                "event_type": "Notification",
                "session_key": "a",
                "lifecycle": "archived",
            }
        )
        store.set_state("a", "busy")
    elif action == "end":
        store.record({"_id": "end", "_ts": 2, "event_type": "SessionEnd", "session_key": "a"})
        store.set_state("a", "busy")
    elif action == "delete":
        store.delete_session("a")
    with pytest.raises(APIError) as error:
        call(store, a, "GET", "/self")
    assert error.value.status == 401
    visible = call(store, b, "GET", "/inbox")[1]["messages"]
    assert not visible or visible[0]["status"] == "cancelled"


@pytest.mark.parametrize("participant", ["a", "b"])
@pytest.mark.parametrize("accepted", [False, True])
@pytest.mark.parametrize("rest_state", ["stopped", "interrupted"])
def test_pause_resume_preserves_exchange_and_rotates_credential(
    store: HistoryStore, tmp_path: Path, participant: str, accepted: bool, rest_state: str
) -> None:
    from duckterm.helpers.session_credentials import credential_path

    headers = {key: enroll(store, key) for key in ("a", "b")}
    question = ask(store, headers["a"])
    path = f"/questions/{question['id']}"
    if accepted:
        call(store, headers["b"], "POST", path + "/accept")
    old = headers[participant]
    store.set_state(participant, rest_state)
    # A late child exit must preserve both deliberate and involuntary pauses.
    store.record({"_id": "exit", "_ts": 2, "event_type": "SessionEnd", "session_key": participant})
    assert not credential_path(participant, store.session_api.credential_dir).exists()
    with pytest.raises(APIError) as error:
        call(store, old, "GET", "/self")
    assert error.value.status == 401
    assert store.session_api.pending_counts() == {"b": 1}
    store.close()
    reopened = HistoryStore(tmp_path / "db.sqlite")
    try:
        assert not credential_path(participant, reopened.session_api.credential_dir).exists()
        reopened.record(
            {
                "_id": "resume",
                "_ts": 3,
                "event_type": "SessionStart",
                "session_key": participant,
                "test": True,
            }
        )
        token = json.loads(
            credential_path(participant, reopened.session_api.credential_dir).read_text()
        )["token"]
        headers[participant] = {"authorization": f"Bearer {token}"}
        with pytest.raises(APIError) as error:
            call(reopened, old, "GET", "/self")
        assert error.value.status == 401
        saved = call(reopened, headers["b"], "GET", path)[1]
        assert saved["status"] == ("accepted" if accepted else "queued")
        assert saved["expires_at"] == question["expires_at"]
        call(reopened, headers["b"], "POST", path + "/answer", {"text": "resumed reply"})
        assert call(reopened, headers["a"], "GET", path)[1]["answer"] == "resumed reply"
    finally:
        reopened.close()


def test_question_expires_while_stopped(store: HistoryStore, monkeypatch) -> None:
    monkeypatch.setattr("duckterm.core.session_api.time.time", lambda: 1000)
    a, b = enroll(store, "a"), enroll(store, "b")
    question = call(
        store,
        {**a, "idempotency-key": "explicit-deadline"},
        "POST",
        "/questions",
        {"target_session_id": "b", "question": "Timed question", "timeout_seconds": 300},
    )[1]
    store.set_state("b", "stopped")
    monkeypatch.setattr("duckterm.core.session_api.time.time", lambda: 1400)
    assert store.session_api.pending_counts() == {}
    assert store.session_api.pending_counts(requires_reply=True) == {}
    store.set_state("b", "busy")
    b = enroll(store, "b")
    path = f"/questions/{question['id']}"
    assert call(store, a, "GET", path)[1]["status"] == "expired"
    with pytest.raises(APIError) as error:
        call(store, b, "POST", path + "/answer", {"text": "too late"})
    assert error.value.status == 409


def test_scope_loss_cancels_suspended_question(store: HistoryStore) -> None:
    a = enroll(store, "a")
    enroll(store, "b")
    ask(store, a)
    store.set_state("b", "stopped")
    store.set_meta("b", group="other")
    assert store.session_api.inbox("b", owner=True)["messages"][0]["status"] == "cancelled"


def test_stop_handler_suspends_before_child_exit(store: HistoryStore, monkeypatch) -> None:
    server = Server(history=store)
    a = enroll(store, "a")
    enroll(store, "b")
    ask(store, a)
    monkeypatch.setattr(server.orchestrator, "get", lambda key: object())

    async def stop(key: str) -> bool:
        assert store.session(key)["state"] == "stopped"
        server.bus.publish({"event_type": "SessionEnd", "session_key": key})
        return True

    monkeypatch.setattr(server.orchestrator, "stop", stop)
    writer = Writer()
    asyncio.run(server._stop(writer, "b"))
    assert store.session_api.inbox("b", owner=True)["messages"][0]["status"] == "queued"
    assert store.session("b")["state"] == "stopped"


def test_deadlines_cancel_and_idempotency_conflict(store: HistoryStore, monkeypatch) -> None:
    monkeypatch.setattr("duckterm.core.session_api.time.time", lambda: 1000)
    a, b = enroll(store, "a"), enroll(store, "b")
    question = call(
        store,
        {**a, "idempotency-key": "request-1"},
        "POST",
        "/questions",
        {"target_session_id": "b", "question": "Time-sensitive question", "timeout_seconds": 300},
    )[1]
    with pytest.raises(APIError) as error:
        call(
            store,
            {**a, "idempotency-key": "request-1"},
            "POST",
            "/questions",
            {"target_session_id": "b", "question": "different"},
        )
    assert error.value.status == 409
    monkeypatch.setattr("duckterm.core.session_api.time.time", lambda: 1400)
    path = f"/questions/{question['id']}"
    assert call(store, a, "GET", path)[1]["status"] == "expired"
    with pytest.raises(APIError) as error:
        call(store, b, "POST", path + "/answer", {"text": "too late"})
    assert error.value.status == 409
    question = ask(store, a, "second")
    path = f"/questions/{question['id']}"
    assert call(store, a, "POST", path + "/cancel")[1]["status"] == "cancelled"
    assert call(store, a, "POST", path + "/cancel")[0] == 200


def test_enrollment_collision_rolls_back_and_root_requires_ancestor(store: HistoryStore) -> None:
    a = enroll(store, "a")
    b = enroll(store, "b")
    with pytest.raises(APIError) as error:
        store.session_api.enroll("b", {"root": "work", "api_name": "a"})
    assert error.value.status == 409
    assert call(store, b, "GET", "/self")[0] == 200
    for root in ["wor", "work/backend/bad", "", "work/../other"]:
        with pytest.raises(APIError):
            store.session_api.enroll("a", {"root": root})
    assert call(store, a, "GET", "/self")[0] == 200


def test_owner_inbox_cursor_and_expired_records(store: HistoryStore, monkeypatch) -> None:
    a = enroll(store, "a")
    b = enroll(store, "b")
    now = 1000
    monkeypatch.setattr("duckterm.core.session_api.time.time", lambda: now)
    for i in range(55):
        now += 61
        q = ask(store, a, str(i))
        call(store, b, "POST", f"/questions/{q['id']}/answer", {"text": str(i)})
    first = store.session_api.inbox("b", owner=True)
    second = store.session_api.inbox("b", owner=True, before=first["next_cursor"])
    assert len(first["messages"]) == 50
    assert len(second["messages"]) == 5
    assert second["next_cursor"] is None
    assert len({m["id"] for m in first["messages"] + second["messages"]}) == 55


class Writer:
    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        pass


def dispatch(server: Server, method: str, path: str, headers: dict, body: bytes = b"") -> tuple:
    writer = Writer()

    async def run() -> None:
        await server._dispatch(method, path, asyncio.StreamReader(), writer, headers, body)

    asyncio.run(run())
    head, data = writer.data.split(b"\r\n\r\n", 1)
    return int(head.split()[1]), json.loads(data)


def test_http_auth_and_owner_inbox(store: HistoryStore) -> None:
    server = Server(history=store)
    a = enroll(store, "a")
    enroll(store, "b")
    ask(store, a)
    assert dispatch(server, "GET", "/api/v1/session/self", {})[0] == 401
    assert dispatch(server, "GET", "/api/v1/session/self", a)[0] == 200
    assert dispatch(server, "GET", "/sessions", a)[0] == 403
    assert dispatch(server, "GET", "/sessions/b/inbox", {})[0] == 401
    owner = {"x-duckterm-token": server.token}
    status, inbox = dispatch(server, "GET", "/sessions/b/inbox", owner)
    assert status == 200 and inbox["messages"][0]["sender"] == "a"
    assert dispatch(server, "GET", "/sessions/b/inbox?before=bad", owner)[0] == 400
    assert dispatch(server, "GET", "/sessions/b/inbox?before=" + "9" * 100, owner)[0] == 400
    assert dispatch(server, "POST", "/sessions/a/collaboration", a, b"{}")[0] == 403
    assert dispatch(server, "POST", "/sessions/a/collaboration", owner, b"[]")[0] == 400
    assert dispatch(server, "PATCH", "/api/v1/session/self", a, b"[]")[0] == 400


def test_payload_limits_and_rate_limit(store: HistoryStore) -> None:
    a, b = enroll(store, "a"), enroll(store, "b")
    with pytest.raises(APIError) as error:
        call(
            store,
            {**a, "idempotency-key": "large"},
            "POST",
            "/questions",
            {"target_session_id": "b", "question": "x" * 16385},
        )
    assert error.value.status == 413
    for i in range(10):
        question = ask(store, a, str(i))
        call(store, b, "POST", f"/questions/{question['id']}/answer", {"text": "done"})
    with pytest.raises(APIError) as error:
        ask(store, a, "limited")
    assert error.value.status == 429
    assert "send rate limit" in str(error.value)
    assert "60 seconds" in str(error.value)


def token_for(store: HistoryStore, key: str) -> dict[str, str]:
    from duckterm.helpers.session_credentials import credential_path

    value = json.loads(credential_path(key, store.session_api.credential_dir).read_text())
    return {"authorization": "Bearer " + value["token"]}


def test_automatic_enrollment_and_reopen_are_idempotent(
    store: HistoryStore, tmp_path: Path
) -> None:
    a = token_for(store, "a")
    assert call(store, a, "GET", "/self")[1]["root"] == "work"
    assert [
        s["session_id"] for s in call(store, a, "GET", "/peers?scope=parent")[1]["sessions"]
    ] == ["b"]
    assert store.session_api.backfill() == 0
    store.close()
    reopened = HistoryStore(tmp_path / "db.sqlite")
    assert token_for(reopened, "a") == a
    assert call(reopened, a, "GET", "/self")[0] == 200
    reopened.close()


def test_backfill_old_sessions_and_private_ungrouped(store: HistoryStore) -> None:
    with store._conn:
        store._conn.execute("DELETE FROM session_api_members")
        store._conn.execute("UPDATE sessions SET grp = NULL WHERE session_key = 'c'")
    assert store.session_api.backfill() == 3
    c = token_for(store, "c")
    assert call(store, c, "GET", "/self")[1]["root"] == ""
    assert call(store, c, "GET", "/peers?scope=grandparent")[1]["sessions"] == []
    with pytest.raises(APIError):
        call(
            store,
            {**c, "idempotency-key": "x"},
            "POST",
            "/questions",
            {"target_session_id": "b", "question": "outside"},
        )


def test_folder_moves_preserve_credentials_and_update_discovery(store: HistoryStore) -> None:
    a, b = token_for(store, "a"), token_for(store, "b")
    q = ask(store, a)
    store.move_folder("work", "renamed")
    assert call(store, a, "GET", "/self")[1]["folder"] == "renamed/backend/a"
    assert call(store, a, "GET", "/self")[1]["root"] == "renamed"
    assert call(store, b, "POST", f"/questions/{q['id']}/answer", {"text": "still here"})[0] == 200
    q = ask(store, a, "pending")
    store.set_meta("b", group="other/moved")
    assert token_for(store, "b") == b
    assert call(store, b, "GET", "/self")[1]["root"] == "other"
    assert call(store, a, "GET", "/peers?scope=grandparent")[1]["sessions"] == []
    assert store.session_api.inbox("b", owner=True)["messages"][0]["status"] == "cancelled"
    with pytest.raises(APIError):
        call(store, a, "GET", f"/questions/{q['id']}")


def test_card_follows_progress_and_metadata_without_exposing_prompt(store: HistoryStore) -> None:
    a = token_for(store, "a")
    store.set_meta("a", name="Authentication")
    initial = call(store, a, "GET", "/self")[1]
    assert initial["purpose"] == "Authentication"
    store.set_progress(
        "a",
        json.dumps(
            {
                "summary": "Token refresh implemented; validating expiration.",
                "next_actions": ["Test clock skew"],
                "deliverables": ["Refresh endpoint"],
            }
        ),
        initial["updated_at"] + 10,
    )
    card = call(store, a, "GET", "/self")[1]
    assert card["purpose"] == "Token refresh implemented; validating expiration."
    assert card["next_actions"] == ["Test clock skew"]
    assert "private initial prompt" not in json.dumps(card)
    assert card["updated_at"] > initial["updated_at"]


def test_pending_counts_survive_reading_and_clear_on_answer(store: HistoryStore) -> None:
    a, b = token_for(store, "a"), token_for(store, "b")
    q = ask(store, a)
    assert store.session_api.pending_counts() == {"b": 1}
    store.session_api.inbox("b", owner=True)
    call(store, b, "POST", f"/questions/{q['id']}/accept")
    assert store.session_api.pending_counts() == {"b": 1}
    call(store, b, "POST", f"/questions/{q['id']}/answer", {"text": "complete"})
    assert store.session_api.pending_counts() == {}


def test_badge_response_expires_deadlines_once_for_both_counts(store, monkeypatch):
    a = token_for(store, "a")
    late = ask(store, a, "late")
    ask(store, a, "open")
    store._conn.execute("UPDATE session_questions SET expires_at=1 WHERE id=?", (late["id"],))
    store._conn.commit()
    sweeps = 0
    original = store.session_api._sweep

    def counted(**kwargs):
        nonlocal sweeps
        sweeps += 1
        return original(**kwargs)

    monkeypatch.setattr(store.session_api, "_sweep", counted)
    server = Server(history=store)
    status, body = dispatch(
        server, "GET", "/session-inbox-counts", {"x-duckterm-token": server.token}
    )
    assert status == 200
    assert body == {"counts": {"b": 1}, "unanswered_counts": {"b": 1}}
    assert sweeps == 1
    assert (
        store._conn.execute(
            "SELECT status FROM session_questions WHERE id=?", (late["id"],)
        ).fetchone()[0]
        == "expired"
    )


def test_moving_entire_automatic_group_joins_destination_root(store: HistoryStore) -> None:
    a, b = token_for(store, "a"), token_for(store, "b")
    question = ask(store, a)
    store.move_folder("work", "other/work")
    assert call(store, a, "GET", "/self")[1]["root"] == "other"
    peers = call(store, a, "GET", "/peers?scope=shared_root")[1]["sessions"]
    assert {peer["session_id"] for peer in peers} == {"b", "c"}
    assert (
        call(store, b, "POST", f"/questions/{question['id']}/answer", {"text": "same thread"})[0]
        == 200
    )


def test_folder_names_with_sql_wildcards_do_not_move_other_trees(store: HistoryStore) -> None:
    store.set_meta("a", group="project_one/child")
    store.set_meta("b", group="projectXone/child")
    a, b = token_for(store, "a"), token_for(store, "b")
    store.move_folder("project_one", "moved")
    assert call(store, a, "GET", "/self")[1]["root"] == "moved"
    assert call(store, b, "GET", "/self")[1]["folder"] == "projectXone/child"
    store.delete_folder("moved")
    assert call(store, a, "GET", "/self")[1]["root"] == ""
    assert call(store, b, "GET", "/self")[1]["folder"] == "projectXone/child"


def test_mail_analytics_owner_route_and_range_validation(store: HistoryStore) -> None:
    server = Server(history=store)
    owner = {"x-duckterm-token": server.token}
    assert dispatch(server, "GET", "/analytics/mail", {})[0] == 401
    session = enroll(store, "a")
    assert dispatch(server, "GET", "/analytics/mail", session)[0] == 403
    for query in ("0", "-1", "wat", "", "36501", "7&days=30"):
        assert dispatch(server, "GET", "/analytics/mail?days=" + query, owner)[0] == 400
    for query, days in (("1", 1), ("7", 7), ("all", None)):
        status, result = dispatch(server, "GET", "/analytics/mail?days=" + query, owner)
        assert status == 200 and result["days"] == days
        assert result["timezone"] == "UTC" and result["version"] == 1
        assert result["daily"] == []  # Fixture sessions are explicitly test:true.


@pytest.mark.parametrize("action", ["answer", "decline", "cancel"])
def test_reply_required_counts_follow_request_lifecycle(store: HistoryStore, action: str) -> None:
    a, b = token_for(store, "a"), token_for(store, "b")
    q = ask(store, a)
    assert store.session_api.pending_counts(requires_reply=True) == {"b": 1}
    call(store, b, "GET", "/inbox")
    call(store, b, "POST", f"/questions/{q['id']}/accept")
    assert store.session_api.pending_counts(requires_reply=True) == {"b": 1}
    call(
        store,
        a if action == "cancel" else b,
        "POST",
        f"/questions/{q['id']}/{action}",
        {"text": "Done"},
    )
    assert store.session_api.pending_counts(requires_reply=True) == {}


def test_sender_can_read_delivery_evidence_without_marking_request_read(
    store: HistoryStore,
) -> None:
    a, b = enroll(store, "a"), enroll(store, "b")
    question = ask(store, a)
    path = f"/questions/{question['id']}"
    assert question["recipient_name"] == "Session b"
    assert question["delivery"] == {
        "attempts": 0,
        "last_attempt_at": 0,
        "last_read_at": 0,
        "outcome": "pending",
    }
    assert call(store, a, "GET", path)[1]["delivery"]["last_read_at"] == 0
    # Owner inspection and a direct recipient GET do not count as inbox reads.
    store.session_api.inbox("b", owner=True)
    assert call(store, b, "GET", path)[1]["delivery"]["last_read_at"] == 0
    call(store, b, "GET", "/inbox")
    read = call(store, a, "GET", path)[1]
    assert read["delivery"]["last_read_at"] > 0
    assert read["status"] == "queued"
    assert read["delivery"]["outcome"] == "pending"
    call(store, b, "POST", path + "/accept")
    assert store.session_api.turn_end_notice("b")
    notified = call(store, a, "GET", path)[1]
    assert notified["delivery"]["attempts"] == 1
    assert notified["delivery"]["outcome"] == "notified"
    assert notified["delivery"]["last_attempt_at"] > 0
    call(store, b, "POST", path + "/decline", {"text": "Cannot take this work."})
    declined = call(store, a, "GET", path)[1]
    assert declined["status"] == "declined"
    assert declined["answer"] == "Cannot take this work."
    assert declined["delivery"] == notified["delivery"]
    assert "private" not in json.dumps(declined)
    # A retry identifies the existing recipient and does not create another ask.
    store.set_meta("b", name="Renamed recipient")
    replay = ask(store, a)
    assert replay["id"] == question["id"]
    assert replay["recipient_name"] == "Renamed recipient"
    assert replay["delivery"] == declined["delivery"]


def test_request_diagnostics_do_not_expand_participant_access(store: HistoryStore) -> None:
    a = enroll(store, "a")
    enroll(store, "b")
    question = ask(store, a)
    path = f"/questions/{question['id']}"
    store.set_meta("c", group="work/backend/c")
    c = enroll(store, "c")
    with pytest.raises(APIError) as error:
        call(store, c, "GET", path)
    assert error.value.status == 404
    store.set_meta("b", group="other/moved")
    with pytest.raises(APIError) as error:
        call(store, a, "GET", path)
    assert error.value.status == 404


@pytest.mark.parametrize(
    "outgoing,incoming,shared", [(20, 0, 0), (0, 20, 0), (10, 10, 0), (0, 0, 20)]
)
def test_pending_limit_explains_existing_union_and_preserves_retry(
    store: HistoryStore, monkeypatch: pytest.MonkeyPatch, outgoing: int, incoming: int, shared: int
) -> None:
    import time

    now = [time.time()]
    monkeypatch.setattr("duckterm.core.session_api.time.time", lambda: now[0])
    store.set_meta("c", group="work/backend/c")
    headers = {key: enroll(store, key) for key in ("a", "b", "c")}
    questions = []
    routes = [("a", "c")] * outgoing + [("c", "b")] * incoming + [("a", "b")] * shared
    for i, (sender, recipient) in enumerate(routes):
        now[0] += 61
        body = {"target_session_id": recipient, "question": "Pending work"}
        h = {**headers[sender], "idempotency-key": str(i)}
        question = call(store, h, "POST", "/questions", body)[1]
        questions.append(question)
    with pytest.raises(APIError) as error:
        ask(store, headers["a"], "over-limit")
    assert error.value.status == 429
    message = str(error.value)
    assert "20/20 distinct requests" in message
    assert f"your outgoing ({outgoing + shared})" in message
    assert f"incoming ({incoming + shared})" in message
    assert "waiting alone does not clear" in message
    # An idempotent retry is still allowed at the cap.
    assert call(store, h, "POST", "/questions", body)[1]["id"] == question["id"]
    # Cancellation really frees a slot; the bounds have not been raised.
    first = questions[0]
    call(store, headers[first["sender"]], "POST", f"/questions/{first['id']}/cancel")
    assert ask(store, headers["a"], "after-cancel")["status"] == "queued"
