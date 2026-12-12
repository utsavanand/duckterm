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


def current(directory: Path, now: float | None = None) -> dict[str, Any]:
    """The last plan read, or free when there is none or it is too old."""
    raw = private_read(directory / PLAN_FILE)
    saved = json.loads(raw) if raw else None
    now = time.time() if now is None else now
    if not saved or now - saved["read_at"] > TRUST_SECONDS:
        return {**FREE, "read_at": None}
    return {**saved["plan"], "read_at": saved["read_at"]}


def refresh(
    directory: Path, *, call: Fetch | None = None, now: float | None = None
) -> dict[str, Any]:
    """Ask the account service for the plan; on failure, keep the last one read."""
    account = load(directory)
    if account is None:
        (directory / PLAN_FILE).unlink(missing_ok=True)
        return {**FREE, "read_at": None}
    try:
        answer = (call or fetch)(
            "GET",
            account["cloud_url"] + "/v1/me",
            None,
            {"Authorization": "Bearer " + account["session_token"]},
        )
    except AccountError:
        return current(directory, now)
    plan = answer.get("plan") if isinstance(answer, dict) else None
    if not isinstance(plan, dict):
        # A service from before plans: every account there is free.
        plan = FREE
    read_at = time.time() if now is None else now
    private_write(directory / PLAN_FILE, json.dumps({"plan": plan, "read_at": read_at}))
    return {**plan, "read_at": read_at}


def features(plan: dict[str, Any], edition: str) -> list[str]:
    """The plan's paid features, if it pays for the edition this Mac runs."""
    if EDITIONS.get(edition) not in plan.get("covers", []):
        return []
    return [str(feature) for feature in plan.get("features", [])]
