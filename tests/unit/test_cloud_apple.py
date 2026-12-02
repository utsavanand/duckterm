"""Sign in with Apple: the client secret, redeeming a code, and the service's routes."""

import base64
import json
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.unit.test_cloud_accounts import (  # noqa: F401
    HOST,
    call,
    cloud,
    mac_session,
    phone_session,
    register,
)
from tests.unit.test_cloud_push import key, verify  # noqa: F401

from duckterm.cloud import tickets
from duckterm.cloud.apple import Apple, AppleError, AppleUser
from duckterm.cloud.store import APPLE_LOGIN, challenge_for

BUNDLE, SERVICES = "com.rubberduckhq.ducky", "com.rubberduckhq.ducky.signin"
NOW = 1_800_000_000


def id_token(**claims):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    # The signature is never read: the token comes straight from Apple's token endpoint.
    return f"{part({'alg': 'RS256'})}.{part(claims)}.c2ln"


class Endpoint:
    """Apple's token and revoke endpoints, recording each form they get."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.forms = []

    def __call__(self, url, form):
        self.forms.append((url, form))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def apple(key, endpoint, now):  # noqa: F811
    return Apple(key, "SIWA12", "TEAM45", BUNDLE, SERVICES, call=endpoint, clock=lambda: now[0])


def test_client_secret_is_an_es256_jwt_for_one_client_renewed_within_a_day(
    key, tmp_path  # noqa: F811
):
    now = [float(NOW)]
    signer = apple(key, Endpoint(), now)
    secret = signer.client_secret(BUNDLE)
    header, claims, _ = secret.split(".")
    assert json.loads(base64.urlsafe_b64decode(header + "==")) == {"alg": "ES256", "kid": "SIWA12"}
    assert json.loads(base64.urlsafe_b64decode(claims + "==")) == {
        "iss": "TEAM45",
        "iat": NOW,
        "exp": NOW + 24 * 3600,
        "aud": "https://appleid.apple.com",
        "sub": BUNDLE,
    }
    assert verify(secret, key, tmp_path)
    assert signer.client_secret(SERVICES) != secret
    now[0] += 22 * 3600
    assert signer.client_secret(BUNDLE) == secret
    now[0] += 2 * 3600
    assert signer.client_secret(BUNDLE) != secret


def test_redeem_trusts_only_a_token_issued_to_this_client(key):  # noqa: F811
    valid = {"iss": "https://appleid.apple.com", "aud": BUNDLE, "sub": "001.abc", "exp": NOW + 600}
    endpoint = Endpoint(
        {"id_token": id_token(**valid), "refresh_token": "r1"},
        {"id_token": id_token(**{**valid, "aud": SERVICES}), "refresh_token": "r2"},
        {"id_token": id_token(**{**valid, "iss": "https://evil.example"}), "refresh_token": "r3"},
        {"id_token": id_token(**{**valid, "exp": NOW}), "refresh_token": "r4"},
        {"id_token": id_token(**valid)},
        {"error": "invalid_grant"},
    )
    signer = apple(key, endpoint, [float(NOW)])
    assert signer.redeem("c1", BUNDLE) == AppleUser("001.abc", "r1")
    url, form = endpoint.forms[0]
    assert url == "https://appleid.apple.com/auth/token"
    assert form["client_id"] == BUNDLE and form["code"] == "c1" and "redirect_uri" not in form
    assert form["grant_type"] == "authorization_code" and form["client_secret"].count(".") == 2
    # Another client's token, another issuer, an expired token, no refresh token, a refusal.
    for _ in range(5):
        with pytest.raises(AppleError):
            signer.redeem("c", BUNDLE)


def test_revoke_reports_failure_without_raising(key):  # noqa: F811
    endpoint = Endpoint({}, AppleError("down"))
    signer = apple(key, endpoint, [float(NOW)])
    assert signer.revoke(SERVICES, "r1") is True
    url, form = endpoint.forms[0]
    assert url == "https://appleid.apple.com/auth/revoke"
    assert (form["client_id"], form["token"], form["token_type_hint"]) == (
        SERVICES,
        "r1",
        "refresh_token",
    )
    assert signer.revoke(SERVICES, "r1") is False


def test_a_missing_key_is_an_apple_error_not_a_crash(tmp_path):
    signer = Apple(tmp_path / "missing.p8", "K", "T", BUNDLE, SERVICES, call=Endpoint())
    with pytest.raises(AppleError):
        signer.client_secret(BUNDLE)


class FakeApple:
    """Codes map to (Apple user id, the client the code was issued to)."""

    bundle_id, services_id = BUNDLE, SERVICES

    def __init__(self):
        self.codes = {}
        self.redirects = []
        self.revoked = []

    def authorize_url(self, redirect_uri, state):
        return f"https://appleid.example/authorize?state={state}&redirect_uri={redirect_uri}"

    def redeem(self, code, client_id, redirect_uri=None):
        sub, issued_to = self.codes.pop(code, (None, None))
        if issued_to != client_id:
            raise AppleError("bad code")
        self.redirects.append(redirect_uri)
        return AppleUser(sub, f"refresh-{client_id}-{secrets.token_hex(2)}")

    def revoke(self, client_id, token):
        self.revoked.append((client_id, token))
        return True


@pytest.fixture
def apple_cloud(cloud):  # noqa: F811
    service, github = cloud
    service.apple = FakeApple()
    return service, github


def apple_phone(service, sub="001.owner", name="Utsav's iPhone"):
    service.apple.codes["phone-code"] = (sub, BUNDLE)
    status, answer, _ = call(
        service, "POST", "/v1/session/apple", {"code": "phone-code", "name": name}
    )
    assert status == 200
    return answer


def apple_mac(service, sub="001.owner", name="Studio Mac"):
    verifier = secrets.token_urlsafe(48)
    poll = {"verifier": verifier, "name": name}
    status, _, headers = call(
        service, "GET", "/v1/auth/apple/start?challenge=" + challenge_for(verifier)
    )
    assert status == 302
    state = parse_qs(urlsplit(headers["Location"]).query)["state"][0]
    assert call(service, "POST", "/v1/session/apple/poll", poll)[:2] == (202, {"pending": True})
    service.apple.codes["web-code"] = (sub, SERVICES)
    status, page, headers = call(
        service, "GET", f"/v1/auth/apple/callback?code=web-code&state={state}"
    )
    assert status == 200 and "<h1" in page and "Signed in" in page
    assert headers["Content-Security-Policy"].startswith("default-src 'none'")
    status, answer, _ = call(service, "POST", "/v1/session/apple/poll", poll)
    assert status == 200
    # Collected once: a second poll with the same verifier finds nothing.
    assert call(service, "POST", "/v1/session/apple/poll", poll)[0] == 202
    return answer


def test_a_mac_in_the_browser_and_a_phone_in_the_app_share_one_apple_account(apple_cloud):
    service, _ = apple_cloud
    mac = apple_mac(service)
    secret = register(service, mac)
    phone = apple_phone(service)
    assert phone["account_id"] == mac["account_id"] and phone["login"] == APPLE_LOGIN
    assert service.apple.redirects == ["https://cloud.example/v1/auth/apple/callback", None]
    status, answer, _ = call(
        service, "POST", "/v1/tickets", {"host_id": HOST}, phone["session_token"]
    )
    assert status == 200
    assert tickets.verify(secret, answer["ticket"], HOST)["login"] == APPLE_LOGIN
    # Another Apple user, or the same person through GitHub, is another account.
    assert apple_phone(service, sub="001.someone-else")["account_id"] != mac["account_id"]
    _, github = apple_cloud
    assert phone_session(service, github)["account_id"] != mac["account_id"]


def test_codes_for_the_wrong_client_or_an_unknown_state_sign_nobody_in(apple_cloud):
    service, _ = apple_cloud
    # A web code sent as if from the app, and an app code sent through the browser.
    service.apple.codes["web"] = ("001.owner", SERVICES)
    assert call(service, "POST", "/v1/session/apple", {"code": "web", "name": "x"})[:2] == (
        502,
        {"error": "apple_unavailable"},
    )
    service.apple.codes["app"] = ("001.owner", BUNDLE)
    state = "s" * 43
    status, page, _ = call(service, "GET", f"/v1/auth/apple/callback?code=app&state={state}")
    assert status == 200 and "didn’t finish" in page
    service.apple.codes["web"] = ("001.owner", SERVICES)
    status, page, _ = call(service, "GET", f"/v1/auth/apple/callback?code=web&state={state}")
    assert "didn’t finish" in page
    poll = {"verifier": secrets.token_urlsafe(48), "name": "Mac"}
    assert call(service, "POST", "/v1/session/apple/poll", poll)[0] == 202
    assert call(service, "POST", "/v1/session/apple/poll", {**poll, "verifier": "short"})[0] == 400


def test_apple_routes_answer_503_until_the_vm_has_a_key(cloud):  # noqa: F811
    service, _ = cloud
    assert call(service, "POST", "/v1/session/apple", {"code": "c", "name": "x"})[:2] == (
        503,
        {"error": "apple_unavailable"},
    )


def test_polling_has_its_own_budget_and_spares_sign_ins(apple_cloud):
    service, _ = apple_cloud
    poll = {"verifier": secrets.token_urlsafe(48), "name": "Mac"}
    for _ in range(30):
        assert call(service, "POST", "/v1/session/apple/poll", poll)[0] == 202
    assert call(service, "POST", "/v1/session/apple/poll", poll)[0] == 429
    assert apple_phone(service)["login"] == APPLE_LOGIN


def test_deleting_the_account_removes_every_device_and_revokes_apples_grants(apple_cloud):
    service, github = apple_cloud
    mac = apple_mac(service)
    phone = apple_phone(service)
    other = apple_phone(service, sub="001.someone-else")
    push = {"token": "ab" * 32, "environment": "production"}
    assert call(service, "PUT", "/v1/push", push, phone["session_token"])[0] == 200
    status, answer, _ = call(service, "DELETE", "/v1/account", token=phone["session_token"])
    assert (status, answer) == (200, {"removed": True})
    assert sorted(client for client, _ in service.apple.revoked) == [BUNDLE, SERVICES]
    for session in (mac, phone):
        assert call(service, "GET", "/v1/me", token=session["session_token"])[0] == 401
    assert service.store.db.execute("SELECT COUNT(*) FROM push_tokens").fetchone()[0] == 0
    assert service.store.apple_tokens(mac["account_id"]) == []
    assert call(service, "GET", "/v1/me", token=other["session_token"])[0] == 200
    # The same Apple user signing in again gets a new, empty account.
    again = apple_phone(service)
    assert again["account_id"] != phone["account_id"]
    assert call(service, "GET", "/v1/macs", token=again["session_token"])[1] == {"macs": []}


PHASE_4_SCHEMA = """
CREATE TABLE accounts (id TEXT PRIMARY KEY, github_id INTEGER NOT NULL UNIQUE,
    login TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE devices (id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('mac', 'phone')), name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE, created_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL);
CREATE TABLE sign_ins (state TEXT PRIMARY KEY, challenge TEXT NOT NULL, code_hash TEXT UNIQUE,
    account_id TEXT REFERENCES accounts(id) ON DELETE CASCADE, expires_at INTEGER NOT NULL);
INSERT INTO accounts VALUES ('acct', 7, 'octo', 1);
INSERT INTO devices VALUES ('dev', 'acct', 'mac', 'Studio Mac', 'hash', 1, 4000000000);
INSERT INTO sign_ins VALUES ('s1', 'same', NULL, NULL, 4000000000);
INSERT INTO sign_ins VALUES ('s2', 'same', NULL, NULL, 4000000000);
"""


def test_a_github_only_database_gains_apple_accounts_and_keeps_its_devices(tmp_path):
    import sqlite3

    from duckterm.cloud.store import Store

    path = tmp_path / "accounts.sqlite"
    old = sqlite3.connect(path)
    old.executescript(PHASE_4_SCHEMA)
    old.close()
    store = Store(path)
    try:
        assert store.account(7, "octo") == "acct"
        assert [row["name"] for row in store.devices("acct")] == ["Studio Mac"]
        apple_id = store.apple_account("001.owner", BUNDLE, "r1")
        assert store.login(apple_id) == APPLE_LOGIN
        # The rebuilt table still cascades: removing the account removes its device.
        store.remove_account("acct")
        assert store.devices("acct") == []
        assert store.db.execute("SELECT COUNT(*) FROM sign_ins").fetchone()[0] == 1
    finally:
        store.close()
    # Opening it again finds nothing left to migrate.
    Store(path).close()


def test_a_live_challenge_starts_one_sign_in_and_a_dead_state_never_reaches_apple(apple_cloud):
    service, _ = apple_cloud
    challenge = challenge_for(secrets.token_urlsafe(48))
    assert call(service, "GET", "/v1/auth/apple/start?challenge=" + challenge)[0] == 302
    # Someone who learned the Mac's challenge can't start a sign-in the Mac would collect.
    assert call(service, "GET", "/v1/auth/apple/start?challenge=" + challenge)[:2] == (
        409,
        {"error": "challenge_in_use"},
    )
    service.apple.codes["web-code"] = ("001.owner", SERVICES)
    status, page, _ = call(service, "GET", "/v1/auth/apple/callback?code=web-code&state=gone")
    assert "didn’t finish" in page and "web-code" in service.apple.codes
    assert service.store.db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
