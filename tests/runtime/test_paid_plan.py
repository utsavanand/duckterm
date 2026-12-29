"""This Mac's copy of its account's paid plan (flag paid_plans)."""

import json

import pytest
from tests.runtime.test_session_api import dispatch

from duckterm.editions import CODE, EditionConfig
from duckterm.helpers.private_files import private_write
from duckterm.mobile import plan
from duckterm.mobile.account import ACCOUNT_FILE, AccountError
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

TEAMS_PAID = {
    "id": "duckteams_paid",
    "edition": "duckteams",
    "covers": ["duckteams"],
    "status": "active",
    "until": 1_800_000_000,
    "features": ["cloud_machines", "ducky_away", "push"],
}
NOW = 1_700_000_000.0


def signed_in(directory):
    account = {"cloud_url": "https://cloud.example", "session_token": "tok", "account_id": "a"}
    private_write(directory / ACCOUNT_FILE, json.dumps(account))


def service(answer):
    calls = []

    def call(method, url, body, headers):
        calls.append((method, url, headers))
        if isinstance(answer, Exception):
            raise answer
        return answer

    return call, calls


def test_a_read_plan_is_kept_and_applies_only_to_editions_it_covers(tmp_path):
    signed_in(tmp_path)
    call, calls = service({"account_id": "a", "plan": TEAMS_PAID})
    assert plan.refresh(tmp_path, call=call, now=NOW)["id"] == "duckteams_paid"
    assert calls == [("GET", "https://cloud.example/v1/me", {"Authorization": "Bearer tok"})]
    kept = plan.current(tmp_path, NOW + 60)
    assert kept == {**TEAMS_PAID, "read_at": NOW}
    assert plan.features(kept, "code") == ["cloud_machines", "ducky_away", "push"]
    assert plan.features(kept, "full") == []
    assert plan.features(kept, "lite") == []


def test_an_unreachable_service_keeps_the_last_plan_for_a_day_then_free(tmp_path):
    signed_in(tmp_path)
    plan.refresh(tmp_path, call=service({"plan": TEAMS_PAID})[0], now=NOW)
    down = service(AccountError("Can't reach the sign-in service"))[0]
    assert plan.refresh(tmp_path, call=down, now=NOW + 23 * 3600)["id"] == "duckteams_paid"
    assert plan.refresh(tmp_path, call=down, now=NOW + 24 * 3600 + 1)["id"] == "free"
    assert plan.current(tmp_path, NOW + 24 * 3600 + 1)["read_at"] is None


def test_signing_out_or_a_service_without_plans_reads_free(tmp_path):
    signed_in(tmp_path)
    assert plan.refresh(tmp_path, call=service({"account_id": "a"})[0], now=NOW)["id"] == "free"
    plan.refresh(tmp_path, call=service({"plan": TEAMS_PAID})[0], now=NOW)
    (tmp_path / ACCOUNT_FILE).unlink()
    call, calls = service({"plan": TEAMS_PAID})
    assert plan.refresh(tmp_path, call=call, now=NOW)["id"] == "free"
    assert calls == [] and not (tmp_path / plan.PLAN_FILE).exists()


@pytest.mark.parametrize(
    "saved",
    [
        "not json",
        json.dumps({"plan": TEAMS_PAID}),
        json.dumps({"plan": "duckteams_paid", "read_at": NOW}),
        json.dumps({"plan": {**TEAMS_PAID, "covers": "duckteams"}, "read_at": NOW}),
    ],
)
def test_a_saved_plan_this_module_did_not_write_reads_free(tmp_path, saved):
    private_write(tmp_path / plan.PLAN_FILE, saved)
    assert plan.current(tmp_path, NOW)["id"] == "free"


def test_a_saved_plan_read_in_the_future_is_not_trusted(tmp_path):
    private_write(tmp_path / plan.PLAN_FILE, json.dumps({"plan": TEAMS_PAID, "read_at": NOW + 60}))
    assert plan.current(tmp_path, NOW)["id"] == "free"
    assert plan.current(tmp_path, NOW + 60)["id"] == "duckteams_paid"


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"plan": {**TEAMS_PAID, "covers": "duckteams"}}, ("free", [])),
        (
            {"plan": {**TEAMS_PAID, "features": ["push", "free_money", {"a": 1}, ["b"]]}},
            ("duckteams_paid", ["push"]),
        ),
    ],
)
def test_the_services_plan_is_checked_before_it_is_kept(tmp_path, answer, expected):
    signed_in(tmp_path)
    read = plan.refresh(tmp_path, call=service(answer)[0], now=NOW)
    assert (read["id"], plan.features(read, "code")) == expected


def test_a_non_json_answer_or_a_half_written_account_does_not_raise(tmp_path):
    signed_in(tmp_path)
    plan.refresh(tmp_path, call=service({"plan": TEAMS_PAID})[0], now=NOW)
    garbled = service(ValueError("Expecting value"))[0]
    assert plan.refresh(tmp_path, call=garbled, now=NOW + 60)["id"] == "duckteams_paid"
    private_write(tmp_path / ACCOUNT_FILE, json.dumps({"cloud_url": "https://cloud.example"}))
    assert plan.refresh(tmp_path, call=garbled, now=NOW + 60)["id"] == "free"


def test_a_corrupt_account_file_keeps_the_last_plan(tmp_path):
    signed_in(tmp_path)
    plan.refresh(tmp_path, call=service({"plan": TEAMS_PAID})[0], now=NOW)
    private_write(tmp_path / ACCOUNT_FILE, "{not json")
    call, calls = service({"plan": TEAMS_PAID})
    assert plan.refresh(tmp_path, call=call, now=NOW + 60)["id"] == "duckteams_paid"
    assert calls == []


@pytest.mark.parametrize(
    "account",
    [
        [1],
        {"cloud_url": 1, "session_token": "tok"},
        {"cloud_url": "https://cloud.example", "session_token": ["tok"]},
    ],
)
def test_an_account_file_without_a_text_url_and_token_reads_as_signed_out(tmp_path, account):
    private_write(tmp_path / ACCOUNT_FILE, json.dumps(account))
    call, calls = service({"plan": TEAMS_PAID})
    assert plan.refresh(tmp_path, call=call, now=NOW)["id"] == "free"
    assert calls == []


def _server(tmp_path, monkeypatch, features):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    edition = EditionConfig("code", features)
    return Server(history=HistoryStore(tmp_path / "db.sqlite", edition=edition), edition=edition)


def test_the_plan_route_reads_and_refreshes_where_the_edition_has_it(tmp_path, monkeypatch):
    server = _server(tmp_path, monkeypatch, CODE.features)
    owner = {"x-duckterm-token": server.token}
    signed_in(tmp_path)
    monkeypatch.setattr(plan, "fetch", lambda *a: {"plan": TEAMS_PAID})
    assert dispatch(server, "GET", "/account/plan", owner)[1]["plan"]["id"] == "free"
    status, body = dispatch(server, "POST", "/account/plan/refresh", owner)[:2]
    assert status == 200 and body["plan"]["id"] == "duckteams_paid"
    assert body["features"] == ["cloud_machines", "ducky_away", "push"]
    assert dispatch(server, "GET", "/account/plan", owner)[1]["plan"]["id"] == "duckteams_paid"

    off = _server(tmp_path / "off", monkeypatch, CODE.features - {"paid_plans"})
    assert dispatch(off, "GET", "/account/plan", {"x-duckterm-token": off.token})[0] == 403
