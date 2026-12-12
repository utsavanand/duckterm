"""Paid plans: which Stripe price buys which plan, and what an account's plan is now.

Plans come from a JSON file on the account service (DUCKY_CLOUD_PLANS), so the
owner's names, prices, hours and the free/paid line change without a code change:

    {"plans": {"duckteams_paid": {"edition": "duckteams", "covers": ["duckteams"],
                                  "features": ["cloud_machines", ...], "cloud_hours": 30}},
     "prices": {"price_...": "duckteams_paid"},
     "grace": {"past_due_days": 3}}

Free is every account without a paid subscription; it has no entry and no row.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Stripe subscription states that still pay. past_due keeps paying through the grace
# days after the period end; everything else (canceled, unpaid, incomplete,
# incomplete_expired, paused) is free.
PAYING = {"active", "trialing"}
DAY = 24 * 3600


@dataclass(frozen=True)
class Plan:
    edition: str
    covers: tuple[str, ...]
    features: tuple[str, ...]
    cloud_hours: int


@dataclass(frozen=True)
class Plans:
    plans: dict[str, Plan] = field(default_factory=dict)
    prices: dict[str, str] = field(default_factory=dict)
    grace_days: int = 0

    @classmethod
    def load(cls, path: Path | None) -> Plans:
        """No file means every account is free; a malformed one stops startup."""
        if path is None:
            return cls()
        data = json.loads(path.read_text())
        plans = {
            name: Plan(
                str(spec["edition"]),
                tuple(str(e) for e in spec["covers"]),
                tuple(str(f) for f in spec["features"]),
                int(spec["cloud_hours"]),
            )
            for name, spec in data["plans"].items()
        }
        if "free" in plans:
            raise ValueError("free is every account without a plan; it has no entry")
        prices = {str(price): str(name) for price, name in data.get("prices", {}).items()}
        unknown = sorted(set(prices.values()) - set(plans))
        if unknown:
            raise ValueError(f"prices name unknown plans: {', '.join(unknown)}")
        return cls(plans, prices, int(data.get("grace", {}).get("past_due_days", 0)))

    def current(self, row: dict[str, Any] | None, now: int) -> dict[str, Any]:
        """The plan an account has at `now`, from its stored subscription row."""
        row = row or {"plan_id": "free", "status": "none", "period_end": None}
        plan_id, status, end = str(row["plan_id"]), str(row["status"]), int(row["period_end"] or 0)
        plan = self.plans.get(plan_id)
        paying = status in PAYING or (status == "past_due" and now <= end + self.grace_days * DAY)
        if plan is None or not paying:
            return {
                "id": "free",
                "edition": None,
                "covers": [],
                "status": status,
                "until": None,
                "features": [],
            }
        return {
            "id": plan_id,
            "edition": plan.edition,
            "covers": list(plan.covers),
            "status": status,
            "until": end or None,
            "features": list(plan.features),
        }
