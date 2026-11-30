"""JSONL for the native Mac app's account screens.

Same transport as the pairing window (pairing_stream): frames on stdout,
commands on stdin, stdin EOF cancels. Three ceremonies:

- signin: GitHub's device flow, showing the code in the app; with --apple, the
  address of Apple's page for the app to open in the browser.
- claims: the account, the phones on it waiting for this Mac, and when
  account pairing resumes if unfinished requests paused it; re-sent whenever
  any of them changes, so the app can post a notification.
- claim: the owner allows or denies one waiting phone. Allowing needs a Touch ID
  signature over the window's challenge from the Mac app's Secure Enclave key
  (the same key that approves merges), so an agent that runs this command
  can't allow a phone that asked from anywhere through the account.
"""

from __future__ import annotations

import contextlib
import secrets
import time
from pathlib import Path
from typing import Any

from duckterm.mobile import account
from duckterm.mobile.grants import Denied, Grants, capabilities
from duckterm.mobile.pairing_stream import (
    CeremonyError,
    Commands,
    cancellation,
    commands,
    emit,
    validate_analysis_scopes,
)
from duckterm.review import approvals

WATCH_SECONDS = 1.0
ALLOW_HEADER = "duckterm-allow-phone v1"


class Cancelled(Exception):
    pass


def _wait(incoming: Commands, seconds: float) -> None:
    """Sleep between sign-in polls, but end the sign-in as soon as the window closes."""
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        command = incoming.poll(remaining)
        if command is None:
            continue
        if command["action"] == "cancel":
            raise Cancelled
        raise CeremonyError("invalid_command")


def _run(body: Any) -> int:
    try:
        with cancellation(), commands() as incoming:
            return int(body(incoming))
    except BrokenPipeError:
        return 1
    except (KeyboardInterrupt, Cancelled):
        with contextlib.suppress(BrokenPipeError):
            emit("cancelled")
        return 130
    except account.AccountError as exc:
        with contextlib.suppress(BrokenPipeError):
            emit("error", code=exc.code)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        code = str(exc) if isinstance(exc, CeremonyError) else "pairing_failed"
        with contextlib.suppress(BrokenPipeError):
            emit("error", code=code)
        return 1


def signin_json(directory: Path, name: str, *, apple: bool = False) -> int:
    def body(incoming: Commands) -> int:
        if apple:
            signed_in = account.sign_in_apple(
                directory,
                name,
                say=lambda url: emit("browser", url=url),
                sleep=lambda seconds: _wait(incoming, seconds),
            )
        else:
            signed_in = account.sign_in(
                directory,
                name,
                say=lambda code, uri: emit("code", user_code=code, verification_uri=uri),
                sleep=lambda seconds: _wait(incoming, seconds),
            )
        emit("signed_in", login=signed_in["login"])
        return 0

    return _run(body)


def _waiting(grants: Grants) -> list[dict[str, Any]]:
    """Account claims still waiting for the owner, as the app shows them."""
    return [
        {
            "id": device["id"],
            "name": device["name"],
            "expires_at": device["expires_at"],
            "login": device["account"]["login"],
            "code": device["code"],
        }
        for device in grants.devices()
        if device["status"] == "pending" and device.get("account") and device.get("code")
    ]


def _stamp(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None


def claims_json(directory: Path) -> int:
    grants = Grants(directory)

    def body(incoming: Commands) -> int:
        stamps: tuple[int | None, int | None] | None = None
        login: str | None = None
        waiting: list[dict[str, Any]] = []
        paused_until: int | None = None
        sent: dict[str, Any] | None = None
        while True:
            # Reread only when a file changed; the app keeps this running.
            current = (_stamp(directory / account.ACCOUNT_FILE), _stamp(grants.path))
            if current != stamps:
                stamps = current
                signed_in = account.load(directory)
                login = signed_in["login"] if signed_in else None
                waiting = _waiting(grants)
                paused_until = grants.account_paused_until()
            now = time.time()
            frame = {
                "login": login,
                "devices": [d for d in waiting if d["expires_at"] > now],
                "paused_until": paused_until if paused_until and paused_until > now else None,
            }
            if frame != sent:
                emit("claims", **frame)
                sent = frame
            command = incoming.poll(WATCH_SECONDS)
            if command is None:
                continue
            if command["action"] == "cancel":
                emit("cancelled")
                return 0
            raise CeremonyError("invalid_command")

    return _run(body)


def allow_challenge(device: dict[str, Any], nonce: str) -> str:
    """What the owner signs with Touch ID; the Mac app shows it as the prompt's reason."""
    return "\n".join(
        [
            ALLOW_HEADER,
            f"device={device['id']}",
            f"name={device['name']}",
            f"login={device['login']}",
            f"code={device['code']}",
            f"nonce={nonce}",
            f"expires={device['expires_at']}",
        ]
    )


def claim_json(directory: Path, device_id: str) -> int:
    grants = Grants(directory)

    def offer() -> dict[str, Any] | None:
        return next((d for d in _waiting(grants) if d["id"] == device_id), None)

    def body(incoming: Commands) -> int:
        offered = offer()
        if offered is None or offered["expires_at"] <= time.time():
            emit("expired", phase="pending")
            return 1
        # One nonce per window: a signature never carries over to another one.
        challenge = allow_challenge(offered, secrets.token_hex(16))
        emit("pending", device={**offered, "challenge": challenge})
        while True:
            if time.time() >= offered["expires_at"]:
                emit("expired", phase="pending")
                return 1
            if offer() != offered:
                # Removed or replaced while the window was open.
                raise CeremonyError("approval_unavailable")
            command = incoming.poll(min(0.25, offered["expires_at"] - time.time()))
            if command is None:
                continue
            if command["action"] == "cancel":
                # The phone keeps waiting; the notification can reopen this.
                emit("cancelled")
                return 0
            if command["device_id"] != device_id or offer() != offered:
                raise CeremonyError("approval_unavailable")
            identity = {"id": device_id, "name": offered["name"]}
            if command["action"] == "deny":
                grants.revoke(device_id)
                emit("denied", device=identity)
                return 0
            # The owner signs the window's challenge plus the permissions chosen in it,
            # so a command can't widen what Touch ID allowed.
            scopes = sorted(command.get("capabilities") or [])
            try:
                signed = approvals.verify(
                    f"{challenge}\ncapabilities={','.join(scopes)}", command.get("signature")
                )
            except approvals.ApprovalError as exc:
                raise CeremonyError("approval_unavailable") from exc
            if not signed:
                raise CeremonyError("touch_id_required")
            try:
                approved = capabilities(scopes, strict=True)
                validate_analysis_scopes(directory, approved)
                grants.approve(device_id, capabilities=approved)
            except Denied as exc:
                raise CeremonyError("approval_unavailable") from exc
            emit(
                "approved",
                device={**identity, "capabilities": approved, "authorization_revision": 1},
            )
            return 0

    return _run(body)
