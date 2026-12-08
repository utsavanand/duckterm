"""Autopilot hands a pull request to an agent as itself, never as the owner,
and only to an agent its workspace's inbox reaches."""

import json
from pathlib import Path
from typing import Any

import pytest
from tests.runtime.test_session_api import call, dispatch, enroll

from duckterm.autopilot import api as ap_api
from duckterm.autopilot import store as ap_store
from duckterm.core.session_api import APIError
from duckterm.editions import EditionConfig
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server


@pytest.fixture
def store(tmp_path: Path) -> HistoryStore:
    history = HistoryStore(tmp_path / "db.sqlite")
    for key, folder in [("a", "work/backend/a"), ("b", "work/backend/b"), ("c", "other")]:
        history.record(
            {"_id": key, "_ts": 1, "event_type": "SessionStart", "session_key": key, "test": True}
        )
        history.set_meta(key, name=f"Session {key}", group=folder)
    return history


def test_a_hand_off_reaches_the_agent_labelled_as_autopilot_not_the_owner(
    store: HistoryStore,
) -> None:
    b = enroll(store, "b")
    api = store.session_api
    sent = api.owner_message(
        "b", "Please merge o/r#5.", request_key="autopilot-r1", sender="autopilot"
    )
    assert (
        api.owner_message(
            "b", "Please merge o/r#5.", request_key="autopilot-r1", sender="autopilot"
        )
        == sent
    )
    notice = api.turn_end_notice("b")
    assert notice is not None
    assert notice.startswith(
        "You have 0 unread owner message(s), 1 unread autopilot message(s) and"
    )
    [message] = call(store, b, "GET", "/inbox")[1]["messages"]
    assert (message["id"], message["sender_kind"], message["sender_name"]) == (
        sent,
        "autopilot",
        "Autopilot",
    )
    assert message["requires_reply"] is False
    for kwargs in ({"question": True}, {"priority": True}):
        with pytest.raises(APIError, match="only the owner"):
            api.owner_message("b", "x", request_key="k", sender="autopilot", **kwargs)
    with pytest.raises(APIError, match="unknown sender"):
        api.owner_message("b", "x", sender="a")


def test_saving_a_hand_off_agent_outside_the_workspace_inbox_is_refused(
    store: HistoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    enroll(store, "b")
    saved: list[dict[str, Any]] = []
    monkeypatch.setattr(ap_store, "get", lambda _id: {"id": _id, "workspace": "work"})
    monkeypatch.setattr(ap_api, "update", lambda _id, body: saved.append(body) or {"id": _id})
    server = Server(history=store)
    server.edition = EditionConfig(server.edition.name, server.edition.features | {"autopilot"})
    owner = {"x-duckterm-token": server.token}

    def patch(body: dict[str, Any]) -> tuple:
        return dispatch(
            server, "PATCH", "/api/autopilot/autopilots/ap-1", owner, json.dumps(body).encode()
        )

    # "c" is in another workspace
    for key in ("c", "nobody"):
        status, result = patch({"merge_by": "agent", "merge_agent": {"key": key, "name": key}})
        assert (status, result["error"]) == (
            400,
            "Choose an agent in this workspace that has an inbox",
        )
    assert saved == []
    assert patch({"merge_by": "agent", "merge_agent": {"key": "b", "name": "b"}})[0] == 200
    assert patch({"name": "renamed"})[0] == 200  # other edits are not checked
    assert len(saved) == 2
