"""Single-use invitations and explicitly approved phone grants, separate from SQLite."""

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from duckterm.helpers.private_files import private_read, private_write
from duckterm.mobile.account import commitment, matching_code

TOKEN = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
# A real phone reveals its nonce right after claiming. One that doesn't was
# probably checking a code it didn't like, so it counts as a strike; a few
# strikes a day pause account claims, so those silent 1-in-10,000 guesses
# stay a few a day.
REVEAL_SECONDS = 30
STRIKES_PER_DAY = 3
CAPABILITIES = frozenset(
    {"status:read", "conversation:read", "session:send", "analysis:folder", "analysis:oracle"}
)


class Denied(ValueError):
    pass


class ClaimGone(Denied):
    """A retried account claim whose entry expired or was struck; ask again from scratch."""


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def capabilities(value: object = None, *, strict: bool = False) -> list[str]:
    """Legacy or damaged scopes never imply control; approvals reject bad input."""
    if value is None:
        return ["status:read"]
    if (
        not isinstance(value, list)
        or any(not isinstance(item, str) or item not in CAPABILITIES for item in value)
        or len(set(value)) != len(value)
    ):
        if strict:
            raise ValueError("Invalid Ducky capabilities")
        return ["status:read"]
    return sorted({"status:read", *value})


def _public_device(identifier: str, device: dict[str, Any], host_id: str) -> dict[str, Any]:
    return {
        "id": identifier,
        "name": device["name"],
        "status": device["status"],
        "host_id": host_id,
        "capabilities": (
            capabilities(device.get("capabilities")) if device["status"] == "active" else []
        ),
        "api_version": 2,
        "authorization_revision": _revision(device),
    }


def _revision(device: dict[str, Any]) -> int:
    value = device.get("authorization_revision", 0)
    if type(value) is not int or value < 0:
        raise Denied("Invalid Ducky authorization revision")
    return value


def _pending(
    state: dict[str, Any], invitation: dict[str, Any] | None, now: int
) -> dict[str, Any] | None:
    if not invitation or invitation["expires_at"] <= now or invitation.get("approved"):
        return None
    identifier = invitation.get("claimed_by")
    device = state["devices"].get(identifier)
    if not device or (
        invitation.get("credential_hash") is not None
        and invitation["credential_hash"] != device.get("token_hash")
    ):
        return None
    if invitation.get("re_pair") is True:
        if (
            device["status"] != "active"
            or _revision(device) != invitation.get("authorization_revision")
            or device["name"] != invitation.get("previous_name")
            or capabilities(device.get("capabilities")) != invitation.get("previous_capabilities")
        ):
            return None
        return {
            "id": identifier,
            "name": device["name"],
            "expires_at": invitation["expires_at"],
            "re_pair": True,
            "capabilities": capabilities(device.get("capabilities")),
            "authorization_revision": _revision(device),
        }
    if device["status"] != "pending" or device["expires_at"] <= now:
        return None
    return {"id": identifier, "name": device["name"], "expires_at": device["expires_at"]}


class Grants:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.path = directory / "ducky-grants.json"

    @contextlib.contextmanager
    def locked(
        self, *, write: bool = False, timeout: float | None = None
    ) -> Iterator[dict[str, Any]]:
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError("Invalid grant lock timeout")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(
            self.directory / ".ducky-grants.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            if timeout is None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                deadline = time.monotonic() + timeout
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise TimeoutError("Ducky grant store is busy") from None
                        time.sleep(min(0.01, remaining))
            raw = private_read(self.path)
            state = (
                json.loads(raw)
                if raw
                else {"version": 1, "host_id": uuid.uuid4().hex, "invites": {}, "devices": {}}
            )
            if (
                not isinstance(state, dict)
                or state.get("version") != 1
                or not isinstance(state.get("host_id"), str)
                or not state["host_id"]
                or any(
                    not isinstance(state.get(section), dict)
                    or any(
                        not isinstance(key, str) or not isinstance(value, dict)
                        for key, value in state[section].items()
                    )
                    for section in ("invites", "devices")
                )
            ):
                raise ValueError("Invalid Ducky grant store")
            yield state
            if write:
                private_write(self.path, json.dumps(state))
        finally:
            os.close(fd)

    def reset(self) -> None:
        """Explicit identity replacement invalidates every old invitation and device."""
        with self.locked(write=True) as state:
            state.clear()
            state.update(version=1, host_id=uuid.uuid4().hex, invites={}, devices={})

    def invite(self, *, now: int | None = None) -> dict[str, Any]:
        now = int(time.time()) if now is None else now
        secret = secrets.token_urlsafe(32)
        with self.locked(write=True) as state:
            state["invites"] = {
                key: value for key, value in state["invites"].items() if value["expires_at"] > now
            }
            if len(state["invites"]) >= 16:
                raise ValueError("Too many pending Ducky invitations")
            state["invites"][digest(secret)] = {"expires_at": now + 600}
            return {"host_id": state["host_id"], "invite": secret, "expires_at": now + 600}

    def claim(
        self, invite: str, token: str, name: str, *, now: int | None = None
    ) -> dict[str, Any]:
        now = int(time.time()) if now is None else now
        if not TOKEN.fullmatch(invite) or not TOKEN.fullmatch(token):
            raise Denied("Invalid pairing credential")
        if not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError("Device name must be 1–80 printable characters")
        with self.locked(write=True) as state:
            grant = state["invites"].get(digest(invite))
            if not grant or grant["expires_at"] <= now:
                raise Denied("Invitation expired or unavailable")
            token_hash = digest(token)
            if identifier := grant.get("claimed_by"):
                device = state["devices"].get(identifier)
                if not device or not secrets.compare_digest(device["token_hash"], token_hash):
                    raise Denied("Invitation has already been used")
                result = {"id": identifier, "status": device["status"], "host_id": state["host_id"]}
                if grant.get("re_pair") is True and not grant.get("approved"):
                    if _pending(state, grant, now) is None:
                        raise Denied("Pairing permissions changed")
                    result.update(
                        status="pending", re_pair=True, authorization_revision=_revision(device)
                    )
                return result
            for identifier, device in state["devices"].items():
                if not secrets.compare_digest(device["token_hash"], token_hash):
                    continue
                if device["status"] != "active" or any(
                    item.get("claimed_by") == identifier and _pending(state, item, now)
                    for item in state["invites"].values()
                ):
                    raise Denied("This device already has a pending invitation")
                # Only proof of the existing credential identifies a re-pair.
                # Preserve its name, token and live authority until Mac approval.
                grant.update(
                    claimed_by=identifier,
                    credential_hash=token_hash,
                    re_pair=True,
                    authorization_revision=_revision(device),
                    previous_name=device["name"],
                    previous_capabilities=capabilities(device.get("capabilities")),
                )
                return {
                    "id": identifier,
                    "status": "pending",
                    "host_id": state["host_id"],
                    "re_pair": True,
                    "authorization_revision": _revision(device),
                }
            state["devices"] = {
                key: value
                for key, value in state["devices"].items()
                if value["status"] != "pending" or value["expires_at"] > now
            }
            if len(state["devices"]) >= 32:
                raise ValueError("Remove an old Ducky device before pairing another")
            identifier = uuid.uuid4().hex
            state["devices"][identifier] = {
                "name": name.strip(),
                "token_hash": token_hash,
                "status": "pending",
                "created_at": now,
                "expires_at": now + 600,
                "last_seen_at": None,
            }
            grant["claimed_by"] = identifier
            grant["credential_hash"] = token_hash
            return {"id": identifier, "status": "pending", "host_id": state["host_id"]}

    def authenticate(
        self, token: str, *, pending: bool = False, now: int | None = None
    ) -> dict[str, Any]:
        now = int(time.time()) if now is None else now
        if not TOKEN.fullmatch(token):
            raise Denied("Ducky device credential required")
        with self.locked() as state:
            for identifier, device in state["devices"].items():
                if not secrets.compare_digest(device["token_hash"], digest(token)):
                    continue
                active = device["status"] == "active"
                awaiting = pending and device["status"] == "pending" and device["expires_at"] > now
                if active or awaiting:
                    # A foreground viewer polls frequently. Persist at most once
                    # a minute per device, under the same lock as revocation.
                    seen = device.get("last_seen_at")
                    if seen is None or now - seen >= 60:
                        device["last_seen_at"] = now
                        private_write(self.path, json.dumps(state))
                    public = _public_device(identifier, device, state["host_id"])
                    if (
                        pending
                        and active
                        and any(
                            item.get("claimed_by") == identifier
                            and item.get("re_pair") is True
                            and _pending(state, item, now)
                            for item in state["invites"].values()
                        )
                    ):
                        public.update(status="pending", capabilities=[], re_pair=True)
                    return public
        raise Denied("Device is unapproved, expired, or revoked")

    def authenticated_by_id(
        self,
        identifier: str,
        required: str,
        *,
        host_id: str | None = None,
        lock_timeout: float = 1.0,
    ) -> dict[str, Any]:
        """Recheck a previously authenticated queued owner; not HTTP authentication."""
        with self.authorized_device(
            identifier, required, host_id=host_id, lock_timeout=lock_timeout
        ) as device:
            return device

    @contextlib.contextmanager
    def authorized_device(
        self,
        identifier: str,
        required: str,
        *,
        host_id: str | None = None,
        lock_timeout: float = 1.0,
    ) -> Iterator[dict[str, Any]]:
        """Order a short scoped operation against revoke; never yield secret state."""
        if required not in CAPABILITIES:
            raise Denied("Ducky capability is unavailable")
        with self.locked(timeout=lock_timeout) as state:
            if host_id is not None and host_id != state["host_id"]:
                raise Denied("Ducky host identity changed")
            device = state["devices"].get(identifier)
            if device and device.get("status") == "active":
                public = _public_device(identifier, device, state["host_id"])
                if required in public["capabilities"]:
                    yield public
                    return
        raise Denied("Ducky device does not have this capability")

    def claim_account(
        self,
        token: str,
        claims: dict[str, Any],
        commit: str,
        *,
        retry: bool = False,
        now: int | None = None,
    ) -> dict[str, Any]:
        """A phone that proved it is on this Mac's account waits here for the owner.

        `retry` comes from a phone that already has this Mac's nonce: if its entry
        is gone it gets ClaimGone instead of a new, unrevealed claim (a strike).

        The ticket only proves the account; the owner still approves on the Mac,
        comparing the code with the one the phone shows. The code exists only
        once the phone reveals the nonce behind `commit` (reveal_account).
        """
        now = int(time.time()) if now is None else now
        name = claims["phone_name"]
        if not TOKEN.fullmatch(token):
            raise Denied("Invalid pairing credential")
        if not name.strip() or len(name) > 80 or any(ord(c) < 32 for c in name):
            raise ValueError("Device name must be 1–80 printable characters")
        # Settled in its own write, so strikes are kept even when this claim is refused.
        with self.locked(write=True) as state:
            _settle_account_claims(state, now)
        with self.locked(write=True) as state:
            # Again inside this write, so a retry never finds a dead entry.
            _settle_account_claims(state, now)
            token_hash = digest(token)
            for identifier, device in state["devices"].items():
                if secrets.compare_digest(device["token_hash"], token_hash):
                    # A retried claim, or a phone that is already allowed. A retry
                    # must keep its commitment, or the nonce exchange could restart.
                    if device.get("commit") not in (None, commit):
                        raise Denied("Account claim already made with another commitment")
                    return {
                        "id": identifier,
                        "status": device["status"],
                        "host_id": state["host_id"],
                        **({"mac_nonce": device["mac_nonce"]} if device.get("mac_nonce") else {}),
                    }
            if retry:
                raise ClaimGone("This request expired; ask the Mac again")
            if len(state["claim_strikes"]) >= STRIKES_PER_DAY:
                raise Denied("Account pairing is paused after unfinished requests; try tomorrow")
            # One unrevealed claim at a time: a real phone reveals at once, and a burst
            # can't fit extra guesses in before their strikes land.
            if any(_unrevealed(value) for value in state["devices"].values()):
                raise Denied("Another phone is finishing its request; try again shortly")
            spent = {
                nonce: expires_at
                for nonce, expires_at in state.get("spent_tickets", {}).items()
                if expires_at > now
            }
            # Each ticket makes one claim, so a copied ticket can't come back
            # after the owner removes the device it created.
            if claims["nonce"] in spent:
                raise Denied("Account ticket already used")
            # One entry per signed-in phone, allowed or waiting: a leaked ticket
            # can't add a second "Utsav's iPhone" for the owner to confuse with
            # the real one.
            if any(
                value.get("account", {}).get("phone_id") == claims["phone_id"]
                for value in state["devices"].values()
            ):
                raise Denied("This phone is already on this Mac")
            waiting = [
                value
                for value in state["devices"].values()
                if value.get("account") and value["status"] == "pending"
            ]
            if len(waiting) >= 4:
                raise ValueError("Too many phones are waiting for approval on this Mac")
            if len(state["devices"]) >= 32:
                raise ValueError("Remove an old Ducky device before pairing another")
            identifier = uuid.uuid4().hex
            state["devices"][identifier] = {
                "name": name.strip(),
                "token_hash": token_hash,
                "status": "pending",
                "created_at": now,
                "expires_at": now + 600,
                "last_seen_at": None,
                "account": {"login": claims["login"], "phone_id": claims["phone_id"]},
                "commit": commit,
                "mac_nonce": secrets.token_hex(16),
            }
            spent[claims["nonce"]] = claims["expires_at"]
            state["spent_tickets"] = spent
            return {
                "id": identifier,
                "status": "pending",
                "host_id": state["host_id"],
                "mac_nonce": state["devices"][identifier]["mac_nonce"],
            }

    def reveal_account(
        self, token: str, phone_nonce: str, certificate_sha256: str, *, now: int | None = None
    ) -> None:
        """The phone's nonce, checked against its commitment; only now is there a code."""
        now = int(time.time()) if now is None else now
        token_hash = digest(token)
        # A reveal after REVEAL_SECONDS finds its claim already struck; the strike is
        # written before the refusal below can discard it.
        with self.locked(write=True) as state:
            _settle_account_claims(state, now)
        with self.locked(write=True) as state:
            for device in state["devices"].values():
                if not secrets.compare_digest(device["token_hash"], token_hash):
                    continue
                if device["status"] != "pending" or not device.get("commit"):
                    raise Denied("No account claim is waiting for this phone")
                if not secrets.compare_digest(device["commit"], commitment(phone_nonce)):
                    raise Denied("The nonce doesn't match this phone's commitment")
                device["code"] = matching_code(
                    token, certificate_sha256, phone_nonce, device["mac_nonce"]
                )
                return
        raise Denied("No account claim is waiting for this phone")

    def account_paused_until(self, *, now: int | None = None) -> int | None:
        """When account claims resume, while unfinished requests have paused them."""
        now = int(time.time()) if now is None else now
        with self.locked() as state:
            strikes = sorted(at for at in state.get("claim_strikes", []) if at > now - 86400)
        if len(strikes) < STRIKES_PER_DAY:
            return None
        # Claims resume once fewer than STRIKES_PER_DAY strikes are under a day old.
        return int(strikes[-STRIKES_PER_DAY]) + 86400

    def devices(self) -> list[dict[str, Any]]:
        with self.locked() as state:
            return [
                {
                    "id": key,
                    **{
                        field: value[field]
                        for field in ("name", "status", "created_at", "expires_at")
                    },
                    "last_seen_at": value.get("last_seen_at"),
                    # Account claims: who signed in, and the code the owner compares.
                    **({"account": value["account"]} if value.get("account") else {}),
                    **(
                        {"code": value["code"]}
                        if value.get("code") and value["status"] == "pending"
                        else {}
                    ),
                    "capabilities": (
                        capabilities(value.get("capabilities"))
                        if value["status"] == "active"
                        else []
                    ),
                }
                for key, value in state["devices"].items()
            ]

    def approve(
        self,
        identifier: str,
        *,
        now: int | None = None,
        capabilities: list[str] | None = None,
    ) -> None:
        approved = _approval_capabilities(capabilities)
        now = int(time.time()) if now is None else now
        with self.locked(write=True) as state:
            device = state["devices"].get(identifier)
            if not device or device["status"] != "pending" or device["expires_at"] <= now:
                raise Denied("No unexpired pending device with that identifier")
            device["status"] = "active"
            device["expires_at"] = 0
            device["capabilities"] = approved
            device["authorization_revision"] = _revision(device) + 1

    def pending_invitation(self, invite: str, *, now: int | None = None) -> dict[str, Any] | None:
        """Only the phone which claimed this ceremony's invitation may be offered."""
        now = int(time.time()) if now is None else now
        with self.locked() as state:
            invitation = state["invites"].get(digest(invite))
            return _pending(state, invitation, now)

    def approve_invitation(
        self,
        invite: str,
        identifier: str,
        *,
        now: int | None = None,
        capabilities: list[str] | None = None,
        expected: dict[str, Any] | None = None,
        validate: Callable[[], None] | None = None,
    ) -> None:
        approved = _approval_capabilities(capabilities)
        now = int(time.time()) if now is None else now
        with self.locked(write=True) as state:
            invitation = state["invites"].get(digest(invite))
            device = state["devices"].get(identifier)
            pending = _pending(state, invitation, now)
            if (
                not pending
                or pending["id"] != identifier
                or (expected is not None and pending != expected)
            ):
                raise Denied("No unexpired pending device for this invitation")
            if validate is not None:
                validate()
            device.update(
                status="active",
                expires_at=0,
                capabilities=approved,
                authorization_revision=_revision(device) + 1,
            )
            invitation["approved"] = True

    def cancel_invitation(self, invite: str) -> None:
        with self.locked(write=True) as state:
            invitation = state["invites"].pop(digest(invite), None)
            if invitation:
                identifier = invitation.get("claimed_by")
                device = state["devices"].get(identifier)
                if device and device["status"] == "pending":
                    state["devices"].pop(identifier)

    def set_push_key(self, identifier: str, key: str, notify: dict[str, str] | None = None) -> None:
        """Keep an account phone's push key and, when it sends them, its notification
        settings; revoking the phone drops both with the record."""
        with self.locked() as state:
            device = state["devices"].get(identifier)
            if not device or device["status"] != "active" or not device.get("account"):
                raise Denied("Only an allowed account phone receives pushes")
            # The phone sends its key on every connection; write only when it changes.
            # A phone from before notification settings sends only its key: keep what's saved.
            changed = {"push_key": key, **({"notify": notify} if notify is not None else {})}
            if any(device.get(name) != value for name, value in changed.items()):
                device.update(changed)
                private_write(self.path, json.dumps(state))

    def push_targets(self) -> list[dict[str, Any]]:
        """Account phones the owner allowed here, with the key each seals its pushes under."""
        with self.locked() as state:
            return [
                {
                    "phone_id": device["account"]["phone_id"],
                    "push_key": device.get("push_key"),
                    "capabilities": capabilities(device.get("capabilities")),
                    "notify": device.get("notify") or {},
                }
                for device in state["devices"].values()
                if device["status"] == "active" and device.get("account")
            ]

    def revoke(self, identifier: str) -> None:
        with self.locked(write=True) as state:
            state["devices"].pop(identifier, None)


def _approval_capabilities(value: list[str] | None) -> list[str]:
    return capabilities(value, strict=True)


def _unrevealed(device: dict[str, Any]) -> bool:
    return bool(device["status"] == "pending" and device.get("commit") and not device.get("code"))


def _settle_account_claims(state: dict[str, Any], now: int) -> None:
    """Drop expired pending devices; an account claim left unrevealed is a strike,
    checked first so waiting out the expiry doesn't erase it."""
    strikes = [at for at in state.get("claim_strikes", []) if at > now - 86400]
    kept = {}
    for key, value in state["devices"].items():
        if _unrevealed(value) and value["created_at"] + REVEAL_SECONDS <= now:
            strikes.append(now)
            continue
        if value["status"] == "pending" and value["expires_at"] <= now:
            continue
        kept[key] = value
    state["devices"] = kept
    state["claim_strikes"] = strikes
