"""Autopilot hands a pull request to an agent as itself, never as the owner,
and only to an agent its workspace's inbox reaches."""

import json
from pathlib import Path
from typing import Any

import pytest
from tests.runtime.test_session_api import call, dispatch, enroll

from duckterm.autopilot import api as ap_api
from duckterm.autopilot import store as ap_store
from duckterm.autopilot import workspace as ap_workspace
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


@pytest.fixture
def server(store: HistoryStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Server:
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ap_api, "create", ap_store.create)  # skips the GitHub checks
    monkeypatch.setattr(ap_workspace, "repos", lambda sessions: ["o/r"])
    monkeypatch.setattr(ap_workspace, "enabled", lambda workspace: {"autopilot"})
    enroll(store, "b")
    server = Server(history=store)
    server.edition = EditionConfig(server.edition.name, server.edition.features | {"autopilot"})
    return server


def _save(server: Server, body: dict[str, Any], autopilot_id: str = "") -> tuple:
    return dispatch(
        server,
        "PATCH" if autopilot_id else "POST",
        "/api/autopilot/autopilots" + (f"/{autopilot_id}" if autopilot_id else ""),
        {"x-duckterm-token": server.token},
        json.dumps(body).encode(),
    )


AGENT_B = {"merge_by": "agent", "merge_agent": {"key": "b", "name": "Approve me"}}


def test_a_hand_off_agent_outside_the_workspace_inbox_is_refused(server: Server) -> None:
    status, saved = _save(
        server,
        {
            "flow": "autopilot/issue-to-merge",
            "repo": "o/r",
            "workspace": "work",
            "triggers": {"github-issue": {"labels": ["autopilot"]}},
            **AGENT_B,
        },
    )
    assert status == 200
    # the Touch ID question names the agent: its name is the session's, not the request's
    assert saved["merge_agent"] == {"key": "b", "name": "Session b"}
    refused = (400, "Choose an agent in this workspace that has an inbox")
    # an empty merge_by falls back to the saved "agent", so these are checked too;
    # "c" is in another workspace
    for body in (
        {"merge_by": "", "merge_agent": {"key": "c"}},
        {"merge_by": None, "merge_agent": {"key": "nobody"}},
        {"merge_by": 0, "workspace": "other"},
        {"workspace": "other"},
        {"merge_by": "agent", "merge_agent": {"key": "c", "name": "c"}},
    ):
        status, result = _save(server, body, saved["id"])
        assert (status, result.get("error")) == refused, body
    assert ap_store.get(saved["id"])["merge_agent"]["key"] == "b"
    assert _save(server, {"name": "renamed"}, saved["id"])[0] == 200
    assert _save(server, {"merge_by": "autopilot", "workspace": "other"}, saved["id"])[0] == 200


def test_an_automation_lives_in_a_workspace_on_its_repos_from_its_metaharnesses(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {
        "flow": "autopilot/issue-to-merge",
        "workspace": "work",
        "triggers": {"github-issue": {"labels": ["autopilot"]}},
    }

    def refused(result: tuple) -> str:
        assert result[0] == 400
        return str(result[1]["error"])

    assert refused(_save(server, {**body, "repo": "o/elsewhere"})) == (
        "Choose one of this workspace's repositories"
    )
    assert refused(_save(server, {**body, "workspace": "", "repo": "o/r"})).startswith(
        "Set an automation up from a workspace"
    )
    status, saved = _save(server, {**body, "repo": "o/r"})
    assert status == 200
    # moving it to a workspace whose repos don't include it (release-dev's repro on #696)
    monkeypatch.setattr(ap_workspace, "repos", lambda sessions: [])
    assert refused(_save(server, {"workspace": "marketing"}, saved["id"])) == (
        "Choose one of this workspace's repositories"
    )
    assert refused(_save(server, {"workspace": ""}, saved["id"])).startswith("Set an automation")
    # one saved before the rule still pauses and renames while it stays put
    assert _save(server, {"on": False, "name": "renamed"}, saved["id"])[0] == 200
    monkeypatch.setattr(ap_workspace, "repos", lambda sessions: ["o/r"])
    monkeypatch.setattr(ap_workspace, "enabled", lambda workspace: set())
    assert refused(_save(server, {**body, "repo": "o/r"})) == (
        "The autopilot MetaHarness isn't enabled in this workspace"
    )


def test_no_session_can_take_the_autopilot_senders_key(store: HistoryStore) -> None:
    store.record({"_id": "x", "_ts": 1, "event_type": "SessionStart", "session_key": "autopilot"})
    with pytest.raises(APIError):
        store.session_api.enroll("autopilot", {"root": "work"})


def test_the_workspace_flows_route_answers_for_one_workspace(server: Server) -> None:
    status, shown = dispatch(
        server,
        "GET",
        "/api/autopilot/workspace?name=work%2Fbackend",
        {"x-duckterm-token": server.token},
        b"",
    )
    assert status == 200
    assert (shown["repos"], shown["hand_runs"]) == (["o/r"], [])
    assert {a["id"] for a in shown["automations"]} == {
        "autopilot/issue-to-merge",
        "autopilot/fix-failing-ci",
    }
