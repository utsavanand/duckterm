"""Paid plans on the account service: the plans file, Stripe states, and /v1/me."""

import json
from pathlib import Path

import pytest
from tests.unit.test_cloud_accounts import FakeGitHub, call, mac_session

from duckterm.cloud.github import GitHubUser
from duckterm.cloud.plans import DAY, Plans
from duckterm.cloud.service import AccountService
from duckterm.cloud.store import Store

PLANS_FILE = Path(__file__).parents[2] / "infra" / "gcp" / "plans.json"
NOW = 1_800_000_000
TEAMS = ["cloud_machines", "ducky_away", "push"]


def subscription(**fields):
    return {
        "plan_id": "duckteams_paid",
        "status": "active",
        "period_end": NOW + 10 * DAY,
        "stripe_customer": "cus_1",
        "stripe_subscription": "sub_1",
        **fields,
    }


@pytest.fixture
def cloud(tmp_path):
    github = FakeGitHub()
    store = Store(tmp_path / "accounts.sqlite")
    yield AccountService(
        store, github, "https://cloud.example", plans=Plans.load(PLANS_FILE)
    ), github
    store.close()


def test_the_shipped_plans_file_holds_the_product_split():
    plans = Plans.load(PLANS_FILE)
    assert plans.plans["duckteams_paid"].features == tuple(TEAMS)
    assert plans.plans["duckteams_paid"].cloud_hours == 30
    assert set(plans.plans["duckworks_paid"].features) == {*TEAMS, "ambient_autopilot", "triggers"}
    assert plans.plans["duckworks_paid"].covers == ("duckworks", "duckteams")
    assert plans.grace_days == 3


@pytest.mark.parametrize(
    "fields, paid",
    [
        ({"status": "active"}, True),
        ({"status": "trialing"}, True),
        ({"status": "past_due", "period_end": NOW - 3 * DAY}, True),
        ({"status": "past_due", "period_end": NOW - 3 * DAY - 1}, False),
        ({"status": "canceled"}, False),
        ({"status": "unpaid"}, False),
        ({"status": "incomplete"}, False),
        ({"status": "incomplete_expired"}, False),
        ({"status": "paused"}, False),
        ({"plan_id": "red_duck"}, False),
    ],
)
def test_stripe_states_decide_paid_or_free(fields, paid):
    plan = Plans.load(PLANS_FILE).current(subscription(**fields), NOW)
    assert (plan["id"] == "duckteams_paid") is paid
    assert plan["features"] == (TEAMS if paid else [])


@pytest.mark.parametrize(
    "data, error",
    [
        (
            {
                "plans": {
                    "free": {"edition": "duckteams", "covers": [], "features": [], "cloud_hours": 0}
                }
            },
            "no entry",
        ),
        ({"plans": {}, "prices": {"price_1": "duckworks_paid"}}, "unknown plans: duckworks_paid"),
    ],
)
def test_a_wrong_plans_file_stops_startup(tmp_path, data, error):
    path = tmp_path / "plans.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=error):
        Plans.load(path)


def test_me_shows_the_accounts_own_plan_and_free_without_one(cloud):
    service, github = cloud
    paying = mac_session(service, github)
    other = mac_session(service, github, GitHubUser(8, "hubot"))
    assert call(service, "GET", "/v1/me", token=paying["session_token"])[1]["plan"] == {
        "id": "free",
        "edition": None,
        "covers": [],
        "status": "none",
        "until": None,
        "features": [],
    }
    service.store.set_plan(paying["account_id"], subscription(period_end=4_000_000_000))
    plan = call(service, "GET", "/v1/me", token=paying["session_token"])[1]["plan"]
    assert plan == {
        "id": "duckteams_paid",
        "edition": "duckteams",
        "covers": ["duckteams"],
        "status": "active",
        "until": 4_000_000_000,
        "features": TEAMS,
    }
    assert call(service, "GET", "/v1/me", token=other["session_token"])[1]["plan"]["id"] == "free"


def test_a_new_subscription_replaces_the_last_and_deleting_the_account_removes_it(cloud):
    service, github = cloud
    mac = mac_session(service, github)
    service.store.set_plan(mac["account_id"], subscription())
    service.store.set_plan(
        mac["account_id"], subscription(plan_id="duckworks_paid", stripe_subscription="sub_2")
    )
    assert service.store.plan(mac["account_id"])["stripe_subscription"] == "sub_2"
    assert call(service, "DELETE", "/v1/account", token=mac["session_token"])[0] == 200
    assert service.store.db.execute("SELECT COUNT(*) FROM plans").fetchone()[0] == 0
