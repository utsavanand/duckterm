"""Explicit per-home selection and optional update-email delivery.

No work runs until the development flag is enabled. Email requests never gate
an edition change. A pending unsubscribe remains visible until acknowledged;
retries retain the same request id and never convert uncertainty into success.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from duckterm import __version__, editions
from duckterm.core.session_api import APIError
from duckterm.helpers import instance

SUBSCRIPTION_URL = "https://duckterm.dev/api/updates-subscription"


def require_available(edition: editions.EditionConfig) -> None:
    profile = instance.configured_profile()
    if not edition.includes("edition_switch") or not profile or profile["profile_id"] != "full":
        raise APIError(403, "Edition Settings are unavailable on this installation")
    if os.environ.get("DUCKTERM_EDITION"):
        raise APIError(409, "Remove the explicit edition override before using Edition Settings")


def select(edition: editions.EditionConfig, body: dict[str, Any]) -> dict[str, Any]:
    require_available(edition)
    target = body.get("id")
    if set(body) != {"id"} or not isinstance(target, str) or target not in {"code", "full"}:
        raise APIError(400, "Choose a supported edition")
    editions.remember(editions.PRESETS[target])
    return {"saved": target, "running": edition.name, "restart_required": target != edition.name}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


def send(payload: dict[str, Any]) -> tuple[int, bool, float]:
    """Fixed destination, bounded reply, no redirects or exception text in logs."""
    request = urllib.request.Request(
        SUBSCRIPTION_URL,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=5) as response:
            data = response.read(4097)
            return response.status, len(data) <= 4096 and json.loads(data) == {"ok": True}, 0
    except urllib.error.HTTPError as exc:
        retry = exc.headers.get("Retry-After", "")
        exc.close()
        try:
            delay = max(0.0, float(retry))
        except ValueError:
            try:
                delay = max(0.0, parsedate_to_datetime(retry).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                delay = 0
        return exc.code, False, delay if math.isfinite(delay) else 7 * 86400
    except (OSError, ValueError):
        return 503, False, 0


class UpdateSubscription:
    def __init__(self, home: Path) -> None:
        self.path = home / "account.json"
        self.lock = asyncio.Lock()
        self.task: asyncio.Task[None] | None = None

    def _read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {"state": "none"}
        except (OSError, ValueError):
            raise APIError(
                409, "Update-email settings could not be read; no request was sent"
            ) from None
        if not isinstance(value, dict) or value.get("state") not in {
            "subscribed",
            "pending",
            "failed",
        }:
            raise APIError(409, "Update-email settings could not be read; no request was sent")
        if not isinstance(value.get("email"), str) or type(value.get("subscribe")) is not bool:
            raise APIError(409, "Update-email settings could not be read; no request was sent")
        if value["state"] == "pending":
            try:
                valid = (
                    uuid.UUID(value["request_id"]).version == 4
                    and type(value["attempts"]) is int
                    and 0 <= value["attempts"] <= 3
                    and all(
                        type(value[k]) in (int, float) and math.isfinite(value[k]) and value[k] >= 0
                        for k in ("created_at", "next_at")
                    )
                )
                if not valid:
                    raise ValueError("Invalid retry record")
            except (KeyError, ValueError, TypeError, AttributeError):
                raise APIError(
                    409, "Update-email settings could not be read; no request was sent"
                ) from None
        return value

    def _write(self, value: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".account-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as output:
                json.dump(value, output)
                output.write("\n")
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def status(self) -> dict[str, Any]:
        value = self._read()
        # Do not expose internal retry bookkeeping or request ids to the page.
        return {
            key: value[key] for key in ("state", "email", "subscribe", "reason") if key in value
        }

    async def request(self, body: dict[str, Any]) -> dict[str, Any]:
        email = body.get("email")
        if (
            set(body) != {"email", "subscribe"}
            or type(body.get("subscribe")) is not bool
            or not isinstance(email, str)
            or len(email) > 254
            or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email.strip())
        ):
            raise APIError(400, "Enter a valid email address")
        email = email.strip().lower()
        async with self.lock:
            old = self._read()
            # Never abandon an earlier subscription when replacing an address.
            invalid_signup = (
                old.get("state") == "failed"
                and old.get("reason") == "invalid"
                and old.get("subscribe") is True
            )
            if old.get("email") and old["email"] != email and not invalid_signup:
                raise APIError(409, "Unsubscribe the existing address before changing it")
            if old.get("state") == "pending" and old.get("subscribe") == body["subscribe"]:
                return self.status()
            if old.get("state") == "subscribed" and body["subscribe"]:
                return self.status()
            now = time.time()
            # A new explicit action supersedes the old retry, including unsubscribe.
            self._write(
                {
                    "state": "pending",
                    "email": email,
                    "subscribe": body["subscribe"],
                    "request_id": str(uuid.uuid4()),
                    "attempts": 0,
                    "created_at": now,
                    "next_at": now,
                }
            )
        self.start()
        return self.status()

    def start(self) -> None:
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.attempt())

    async def attempt(self) -> None:
        async with self.lock:
            try:
                value = self._read()
                if value["state"] != "pending":
                    return
                now = time.time()
                if value["attempts"] >= 3 or now - value["created_at"] >= 7 * 86400:
                    value.update(state="failed", reason="not_confirmed")
                    self._write(value)
                    return
                if now < value["next_at"]:
                    return
                value["attempts"] += 1
                value["next_at"] = now + 3600
                self._write(value)  # A crash must not cause an immediate duplicate retry.
                payload = {key: value[key] for key in ("email", "subscribe", "request_id")}
                payload["app_version"] = __version__
                status, confirmed, delay = await asyncio.to_thread(send, payload)
                if status == 200 and confirmed:
                    if value["subscribe"]:
                        self._write(
                            {"state": "subscribed", "email": value["email"], "subscribe": True}
                        )
                    else:
                        self.path.unlink(missing_ok=True)
                    return
                retryable = status == 429 or status >= 500 or status == 200
                if not retryable or value["attempts"] >= 3:
                    value.update(
                        state="failed", reason="invalid" if status == 400 else "not_confirmed"
                    )
                else:
                    value["next_at"] = max(value["next_at"], time.time() + delay)
                self._write(value)
            except (OSError, APIError):
                # No raw exception: a path or provider error can contain private text.
                return
