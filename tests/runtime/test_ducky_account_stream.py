"""The Mac app's account ceremonies over a real pipe and real grants, no network."""

import base64
import json
import secrets
import subprocess
import time
from functools import partial

import pytest
from tests.runtime.test_ducky_pairing_stream import pipe  # noqa: F401

from duckterm.helpers.private_files import private_write
from duckterm.mobile import account, account_stream
from duckterm.mobile.account import commitment, matching_code


@pytest.fixture
def frames(monkeypatch):
    events = []
    reactions = []

    def emit(state, **fields):
        events.append({"state": state, **fields})
        if reactions:
            reactions.pop(0)()

    monkeypatch.setattr(account_stream, "emit", emit)
    monkeypatch.setattr(account_stream, "WATCH_SECONDS", 0.01)
    return events, reactions


@pytest.fixture
def touch_id(tmp_path, monkeypatch):
    """A P-256 key standing in for the Secure Enclave one, bound like the app binds it."""
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("DUCKTERM_HOME", str(home))
    key = tmp_path / "enclave.pem"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key)],
        check=True,
        capture_output=True,
    )
    public = subprocess.run(
        ["openssl", "ec", "-in", str(key), "-pubout"], check=True, capture_output=True
    ).stdout.decode()
    private_write(home / "approval-key.pem", public)

    def sign(payload):
        der = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(key)],
            input=payload.encode(),
            check=True,
            capture_output=True,
        ).stdout
        return base64.b64encode(der).decode()

    return sign


def claim(grants, name="Utsav's iPhone", phone_id="phone-1"):
    token, phone_nonce = secrets.token_urlsafe(32), secrets.token_hex(16)
    claims = {
        "login": "octo",
        "phone_id": phone_id,
        "phone_name": name,
        "nonce": secrets.token_urlsafe(16),
        "expires_at": 4_000_000_000,
    }
    pending = grants.claim_account(token, claims, commitment(phone_nonce))
    grants.reveal_account(token, phone_nonce, "a" * 64)
    code = matching_code(token, "a" * 64, phone_nonce, pending["mac_nonce"])
    return pending, token, code


def test_watcher_reports_sign_in_and_each_waiting_phone_until_the_app_closes(
    tmp_path, pipe, frames  # noqa: F811
):
    events, reactions = frames
    grants = account_stream.Grants(tmp_path)
    waiting = {}

    def sign_in_and_claim():
        private_write(tmp_path / account.ACCOUNT_FILE, json.dumps({"login": "octo"}))
        # A QR invitation's pending phone is not an account claim and stays out.
        grants.claim(grants.invite()["invite"], secrets.token_urlsafe(32), "QR phone")
        waiting["claim"], _, waiting["code"] = claim(grants)

    reactions[:] = [sign_in_and_claim, pipe.close]
    assert account_stream.claims_json(tmp_path) == 0
    assert events[0] == {"state": "claims", "login": None, "devices": [], "paused_until": None}
    [phone] = events[1]["devices"]
    assert events[1]["login"] == "octo"
    assert phone == {
        "id": waiting["claim"]["id"],
        "name": "Utsav's iPhone",
        "expires_at": phone["expires_at"],
        "login": "octo",
        "code": waiting["code"],
    }
    assert events[2:] == [{"state": "cancelled"}]


@pytest.mark.parametrize("action", ["approve", "deny"])
def test_owner_allows_or_denies_one_waiting_phone(
    tmp_path, pipe, frames, touch_id, action  # noqa: F811
):
    events, reactions = frames
    grants = account_stream.Grants(tmp_path)
    pending, token, code = claim(grants)
    command = {"action": action, "device_id": pending["id"]}

    def answer():
        if action == "approve":
            command["capabilities"] = ["conversation:read", "session:send", "status:read"]
            # The app signs the window's challenge and the permissions chosen in it.
            command["signature"] = touch_id(
                events[0]["device"]["challenge"]
                + "\ncapabilities=conversation:read,session:send,status:read"
            )
        pipe.send(json.dumps(command).encode() + b"\n")

    reactions[:] = [answer]
    assert account_stream.claim_json(tmp_path, pending["id"]) == 0
    assert events[0]["state"] == "pending" and events[0]["device"]["code"] == code
    assert events[0]["device"]["challenge"].splitlines()[:5] == [
        "duckterm-allow-phone v1",
        f"device={pending['id']}",
        "name=Utsav's iPhone",
        "login=octo",
        f"code={code}",
    ]
    if action == "approve":
        assert events[1]["state"] == "approved"
        assert events[1]["device"]["capabilities"] == sorted(command["capabilities"])
        assert grants.authenticate(token)["capabilities"] == sorted(command["capabilities"])
    else:
        assert events[1] == {
            "state": "denied",
            "device": {"id": pending["id"], "name": "Utsav's iPhone"},
        }
        assert grants.devices() == []


@pytest.mark.parametrize("signature", ["missing", "other-window", "garbage", "widened"])
def test_an_account_phone_is_never_allowed_without_the_owners_touch_id(
    tmp_path, pipe, frames, touch_id, signature  # noqa: F811
):
    events, reactions = frames
    grants = account_stream.Grants(tmp_path)
    pending, _, _ = claim(grants)
    command = {"action": "approve", "device_id": pending["id"], "capabilities": ["status:read"]}
    if signature == "other-window":
        # A signature the owner gave another window, for the same phone.
        [device] = account_stream._waiting(grants)
        command["signature"] = touch_id(account_stream.allow_challenge(device, "0" * 32))
    elif signature == "widened":
        # Touch ID allowed status only; the command asks for conversations too.
        command["capabilities"] = ["conversation:read", "status:read"]
        reactions[:] = [
            lambda: pipe.send(
                json.dumps(
                    {
                        **command,
                        "signature": touch_id(
                            events[0]["device"]["challenge"] + "\ncapabilities=status:read"
                        ),
                    }
                ).encode()
                + b"\n"
            )
        ]
    elif signature == "garbage":
        command["signature"] = base64.b64encode(b"\x30\x06\x02\x01\x01\x02\x01\x01").decode()
    if not reactions:
        reactions[:] = [lambda: pipe.send(json.dumps(command).encode() + b"\n")]
    assert account_stream.claim_json(tmp_path, pending["id"]) == 1
    assert events[-1] == {"state": "error", "code": "touch_id_required"}
    assert [d["status"] for d in grants.devices()] == ["pending"]


def test_claim_window_never_offers_a_qr_phone_or_a_phone_removed_while_open(
    tmp_path, pipe, frames  # noqa: F811
):
    events, reactions = frames
    grants = account_stream.Grants(tmp_path)
    qr = grants.claim(grants.invite()["invite"], secrets.token_urlsafe(32), "QR phone")
    assert account_stream.claim_json(tmp_path, qr["id"]) == 1
    assert events == [{"state": "expired", "phase": "pending"}]

    events.clear()
    pending, _, _ = claim(grants, phone_id="phone-2")
    reactions[:] = [lambda: grants.revoke(pending["id"])]
    assert account_stream.claim_json(tmp_path, pending["id"]) == 1
    assert events[-1] == {"state": "error", "code": "approval_unavailable"}


def test_closing_the_window_cancels_sign_in_and_service_failures_have_fixed_codes(
    tmp_path, pipe, frames, monkeypatch  # noqa: F811
):
    events, reactions = frames
    monkeypatch.setenv("DUCKY_GITHUB_CLIENT_ID", "client")

    def github(method, url, body, headers):
        if url.endswith("/device/code"):
            return {
                "device_code": "d",
                "user_code": "WDJB-MJHT",
                "verification_uri": "https://github.com/login/device",
            }
        return {"error": "authorization_pending"}

    monkeypatch.setattr(account, "sign_in", partial(account.sign_in, call=github))
    reactions[:] = [pipe.close]
    assert account_stream.signin_json(tmp_path, "Studio Mac") == 130
    assert events == [
        {
            "state": "code",
            "user_code": "WDJB-MJHT",
            "verification_uri": "https://github.com/login/device",
        },
        {"state": "cancelled"},
    ]
    assert not (tmp_path / account.ACCOUNT_FILE).exists()

    events.clear()
    monkeypatch.setenv("DUCKY_GITHUB_CLIENT_ID", "")
    assert account_stream.signin_json(tmp_path, "Studio Mac") == 1
    assert events == [{"state": "error", "code": "signin_unavailable"}]


def test_watcher_says_when_unfinished_requests_paused_account_pairing(
    tmp_path, pipe, frames  # noqa: F811
):
    events, reactions = frames
    grants = account_stream.Grants(tmp_path)
    private_write(tmp_path / account.ACCOUNT_FILE, json.dumps({"login": "octo"}))
    now = int(time.time())
    # Three requests in the last hour were never revealed.
    with grants.locked(write=True) as state:
        state["claim_strikes"] = [now - 3600, now - 3000, now - 2400]
    reactions[:] = [pipe.close]
    assert account_stream.claims_json(tmp_path) == 0
    assert events[0]["login"] == "octo"
    # Pairing resumes once the oldest strike is a day old.
    assert events[0]["paused_until"] == now - 3600 + 86400
    with grants.locked(write=True) as state:
        state["claim_strikes"] = [now - 3600, now - 3000]
    assert grants.account_paused_until() is None
