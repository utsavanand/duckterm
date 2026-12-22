"""This Mac's view of its account's paid plan (flag paid_plans).

The account service decides the plan (duckterm.cloud.plans); the Mac only asks
GET /v1/me and keeps the last answer in ducky-plan.json. Anyone can edit a local
file, so nothing here protects a paid feature: the relay, push and cloud machines
refuse an account without one. This copy only decides which screens to show.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from duckterm.helpers.private_files import private_read, private_write
from duckterm.mobile.account import AccountError, Fetch, fetch, load

PLAN_FILE = "ducky-plan.json"
# A plan read this long ago is no longer trusted, so a lapsed subscription can't
# keep its screens on a Mac that stops reaching the service.
TRUST_SECONDS = 24 * 3600
FREE: dict[str, Any] = {
    "id": "free",
    "edition": None,
    "covers": [],
    "status": "none",
    "until": None,
    "features": [],
}
# The account service names editions by their product names.
EDITIONS = {"code": "duckteams", "full": "duckworks"}
# Paid features this app knows how to show; a name outside these is dropped.
PAID_FEATURES = {"cloud_machines", "ducky_away", "push", "ambient_autopilot", "triggers"}


def current(directory: Path, now: float | None = None) -> dict[str, Any]:
    """The last plan read, or free when there is none or it is too old."""
    now = time.time() if now is None else now
    try:
        saved = json.loads(private_read(directory / PLAN_FILE) or "null")
        plan, read_at = _valid(saved["plan"]), float(saved["read_at"])
    except (ValueError, TypeError, KeyError):
        # Nothing saved, or a file this module didn't write.
        return {**FREE, "read_at": None}
    # A read_at in the future (clock skew, an edit) would otherwise be trusted forever.
    if plan is None or not 0 <= now - read_at <= TRUST_SECONDS:
        return {**FREE, "read_at": None}
    return {**plan, "read_at": read_at}


def refresh(
    directory: Path, *, call: Fetch | None = None, now: float | None = None
) -> dict[str, Any]:
    """Ask the account service for the plan; on failure, keep the last one read."""
    try:
        account = load(directory)
    except ValueError:
        # A corrupt account file: keep the last plan until the next sign-in rewrites it.
        return current(directory, now)
    if (
        not isinstance(account, dict)
        or not isinstance(account.get("cloud_url"), str)
        or not isinstance(account.get("session_token"), str)
        or not account["cloud_url"]
        or not account["session_token"]
    ):
        (directory / PLAN_FILE).unlink(missing_ok=True)
        return {**FREE, "read_at": None}
    try:
        answer = (call or fetch)(
            "GET",
            account["cloud_url"] + "/v1/me",
            None,
            {"Authorization": "Bearer " + account["session_token"]},
        )
    except (AccountError, ValueError):
        # ValueError: a 200 whose body isn't JSON.
        return current(directory, now)
    # A service from before plans, or a malformed plan: the account is free.
    plan = _valid(answer.get("plan") if isinstance(answer, dict) else None) or FREE
    read_at = time.time() if now is None else now
    private_write(directory / PLAN_FILE, json.dumps({"plan": plan, "read_at": read_at}))
    return {**plan, "read_at": read_at}


def _valid(plan: Any) -> dict[str, Any] | None:
    """The plan with only known paid features, or None if it isn't shaped like one."""
    if not isinstance(plan, dict) or not isinstance(plan.get("id"), str):
        return None
    covers, paid = plan.get("covers"), plan.get("features")
    if not isinstance(covers, list) or not isinstance(paid, list):
        return None
    return {
        **plan,
        "covers": [c for c in covers if isinstance(c, str)],
        "features": [f for f in paid if isinstance(f, str) and f in PAID_FEATURES],
    }


def features(plan: dict[str, Any], edition: str) -> list[str]:
    """The plan's paid features, if it pays for the edition this Mac runs."""
    if EDITIONS.get(edition) not in plan.get("covers", []):
        return []
    return list(plan.get("features", []))
