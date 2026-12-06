"""Push notifications: the APNs provider token, the curl request, and the service's routes."""

import base64
import json
import subprocess

import pytest
from tests.unit.test_cloud_accounts import call, cloud, mac_session, phone_session  # noqa: F401

from duckterm.cloud.apns import APNs
from duckterm.cloud.github import GitHubUser
from duckterm.cloud.jws import raw_signature
from duckterm.cloud.service import NOTIFIES_PER_MINUTE

TOKEN = "ab" * 32


@pytest.fixture
def key(tmp_path):
    path = tmp_path / "AuthKey.p8"
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(path)],
        check=True,
        capture_output=True,
    )
    return path


class Curl:
    """Real openssl for signing; curl is faked with APNs' answers."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.configs = []
        self.argv = []

    def __call__(self, argv, **kwargs):
        if argv[0] == "openssl":
            return subprocess.run(argv, **kwargs)
        self.argv.append(argv)
        self.configs.append(kwargs["input"].decode())
        return subprocess.CompletedProcess(argv, 0, self.answers.pop(0), b"")


def verify(token, key, tmp_path):
    """Check the JWS signature with openssl, the way Apple would."""
    signing_input, _, signature = token.rpartition(".")
    raw = base64.urlsafe_b64decode(signature + "==")

    def integer(value):
        value = value.lstrip(b"\0")
        if value[0] & 0x80:
            value = b"\0" + value
        return b"\x02" + bytes([len(value)]) + value

    body = integer(raw[:32]) + integer(raw[32:])
    (tmp_path / "sig.der").write_bytes(b"\x30" + bytes([len(body)]) + body)
    public = subprocess.run(
        ["openssl", "ec", "-in", str(key), "-pubout"], check=True, capture_output=True
    ).stdout
    (tmp_path / "pub.pem").write_bytes(public)
    checked = subprocess.run(
        ["openssl", "dgst", "-sha256", "-verify", str(tmp_path / "pub.pem")]
        + ["-signature", str(tmp_path / "sig.der")],
        input=signing_input.encode(),
        capture_output=True,
    )
    return checked.returncode == 0


def test_provider_token_is_a_valid_es256_jwt_renewed_only_after_forty_minutes(key, tmp_path):
    now = [1_800_000_000.0]
    sender = APNs(key, "KEY123", "TEAM45", "com.rubberduckhq.ducky", clock=lambda: now[0])
    token = sender.provider_token()
    header, claims, _ = token.split(".")
    assert json.loads(base64.urlsafe_b64decode(header + "==")) == {"alg": "ES256", "kid": "KEY123"}
    assert json.loads(base64.urlsafe_b64decode(claims + "==")) == {
        "iss": "TEAM45",
        "iat": 1_800_000_000,
    }
    assert verify(token, key, tmp_path)
    now[0] += 39 * 60
    assert sender.provider_token() == token
    now[0] += 2 * 60
    assert sender.provider_token() != token


def test_raw_signature_pads_short_integers_and_strips_sign_bytes():
    r, s = b"\x00" + b"\x81" * 32, b"\x01" * 31
    der = b"\x30" + bytes([4 + len(r) + len(s)]) + b"\x02" + bytes([len(r)]) + r
    der += b"\x02" + bytes([len(s)]) + s
    assert raw_signature(der) == b"\x81" * 32 + b"\x00" + b"\x01" * 31


def test_send_carries_fixed_text_and_keeps_the_token_out_of_argv(key):
    curl = Curl(b"\n200", b'{"reason":"BadDeviceToken"}\n400', b"\n410", b"\n500")
    sender = APNs(key, "KEY123", "TEAM45", "com.rubberduckhq.ducky", run=curl)
    assert sender.send(TOKEN, "development", "attention") == "sent"
    config = curl.configs[0]
    assert f'url = "https://api.sandbox.push.apple.com/3/device/{TOKEN}"' in config
    assert "http2" in config.splitlines()
    assert 'header = "apns-topic: com.rubberduckhq.ducky"' in config
    assert 'header = "apns-collapse-id: ducky-attention"' in config
    assert '\\"body\\": \\"An agent needs you\\"' in config
    assert curl.argv[0] == ["curl", "--config", "-"]
    assert sender.provider_token() in config
    assert sender.send(TOKEN, "production", "finished") == "gone"
    assert "https://api.push.apple.com/3/device/" in curl.configs[1]
    assert "An agent finished its turn" in curl.configs[1]
    assert sender.send(TOKEN, "production", "finished") == "gone"
    assert sender.send(TOKEN, "production", "finished") == "failed"


def test_an_expired_provider_token_is_renewed_on_the_next_push(key):
    curl = Curl(b'{"reason":"ExpiredProviderToken"}\n403')
    sender = APNs(key, "KEY123", "TEAM45", "com.rubberduckhq.ducky", run=curl)
    assert sender.send(TOKEN, "production", "attention") == "failed"
    assert sender.token is None


class FakeAPNs:
    def __init__(self, outcome="sent"):
        self.outcome = outcome
        self.sent = []

    def send(self, token, environment, kind, message=None):
        self.sent.append((token, environment, kind) + ((message,) if message else ()))
        return self.outcome


def test_a_mac_pushes_only_to_its_own_accounts_registered_phones(cloud):  # noqa: F811
    service, github = cloud
    service.apns = FakeAPNs()
    mac = mac_session(service, github)
    phone = phone_session(service, github)
    quiet = phone_session(service, github, name="iPad")
    stranger = phone_session(service, github, GitHubUser(8, "someone-else"))
    for session, token in ((phone, TOKEN), (stranger, "cd" * 32)):
        body = {"token": token, "environment": "production"}
        assert call(service, "PUT", "/v1/push", body, session["session_token"])[0] == 200
    assert call(
        service, "PUT", "/v1/push", {"token": TOKEN, "environment": "x"}, phone["session_token"]
    ) == (400, {"error": "invalid_push_token"}, {})
    assert (
        call(
            service,
            "PUT",
            "/v1/push",
            {"token": TOKEN, "environment": "production"},
            mac["session_token"],
        )[0]
        == 403
    )

    phones = [phone["device_id"], quiet["device_id"], stranger["device_id"]]
    status, answer, _ = call(
        service, "POST", "/v1/notify", {"phones": phones, "kind": "attention"}, mac["session_token"]
    )
    # The stranger's phone is on another account; the iPad never registered.
    assert (status, answer) == (200, {"sent": 1})
    assert service.apns.sent == [(TOKEN, "production", "attention")]

    assert (
        call(
            service,
            "POST",
            "/v1/notify",
            {"phones": phones, "kind": "attention"},
            phone["session_token"],
        )[0]
        == 403
    )
    assert (
        call(
            service,
            "POST",
            "/v1/notify",
            {"phones": phones, "kind": "Your build finished: secret.py"},
            mac["session_token"],
        )[0]
        == 400
    )


def test_a_dead_token_is_forgotten_and_a_runaway_mac_is_limited(cloud):  # noqa: F811
    service, github = cloud
    mac = mac_session(service, github)
    phone = phone_session(service, github)
    body = {"phones": [phone["device_id"]], "kind": "finished"}
    assert call(service, "POST", "/v1/notify", body, mac["session_token"])[0] == 503
    service.apns = FakeAPNs("gone")
    register = {"token": TOKEN, "environment": "production"}
    call(service, "PUT", "/v1/push", register, phone["session_token"])
    assert call(service, "POST", "/v1/notify", body, mac["session_token"])[1] == {"sent": 0}
    assert service.store.push_tokens(mac["account_id"], [phone["device_id"]]) == []
    for _ in range(NOTIFIES_PER_MINUTE - 1):
        assert call(service, "POST", "/v1/notify", body, mac["session_token"])[0] == 200
    assert call(service, "POST", "/v1/notify", body, mac["session_token"])[0] == 429


def test_signing_out_a_phone_drops_its_push_token(cloud):  # noqa: F811
    service, github = cloud
    service.apns = FakeAPNs()
    mac = mac_session(service, github)
    phone = phone_session(service, github)
    register = {"token": TOKEN, "environment": "production"}
    call(service, "PUT", "/v1/push", register, phone["session_token"])
    assert call(service, "POST", "/v1/session/sign-out", {}, phone["session_token"])[0] == 200
    body = {"phones": [phone["device_id"]], "kind": "attention"}
    assert call(service, "POST", "/v1/notify", body, mac["session_token"])[1] == {"sent": 0}


def test_one_apns_token_belongs_to_its_newest_registration_only(cloud):  # noqa: F811
    service, github = cloud
    service.apns = FakeAPNs()
    mac = mac_session(service, github)
    old = phone_session(service, github)
    new = phone_session(service, github, name="Utsav's iPhone (again)")
    register = {"token": TOKEN, "environment": "production"}
    for session in (old, new):
        assert call(service, "PUT", "/v1/push", register, session["session_token"])[0] == 200
    body = {"phones": [old["device_id"], new["device_id"]], "kind": "attention"}
    # The same phone signed in twice gets one push, through its newest registration.
    assert call(service, "POST", "/v1/notify", body, mac["session_token"])[1] == {"sent": 1}
    assert service.store.push_tokens(mac["account_id"], body["phones"]) == [
        {"device_id": new["device_id"], "token": TOKEN, "environment": "production"}
    ]


def test_a_missing_key_fails_the_push_without_raising(tmp_path):
    sender = APNs(tmp_path / "missing.p8", "KEY123", "TEAM45", "com.rubberduckhq.ducky")
    assert sender.send(TOKEN, "production", "attention") == "failed"


SEALED = "AWRlZmdoaWprbG1ub3BxcnM3vrmk0XCGb4CCD5Pm66b3P62PfsPGJJOMIZbquiKKu33kjRKn8mtW2iQJbBnF"


def test_a_sealed_message_rides_along_and_groups_by_its_opaque_agent_tag(key):
    curl = Curl(b"\n200")
    sender = APNs(key, "KEY123", "TEAM45", "com.rubberduckhq.ducky", run=curl)
    message = {"sealed": SEALED, "thread": "3df1fe6157397275"}
    assert sender.send(TOKEN, "production", "attention", message) == "sent"
    config = curl.configs[0]
    assert 'header = "apns-collapse-id: ducky-3df1fe6157397275"' in config
    data = next(line for line in config.splitlines() if line.startswith("data-binary"))
    payload = json.loads(json.loads(data.removeprefix("data-binary = ")))
    assert payload == {
        "aps": {
            "alert": {"title": "Ducky", "body": "An agent needs you"},
            "sound": "default",
            "mutable-content": 1,
            "thread-id": "3df1fe6157397275",
        },
        "sealed": SEALED,
    }


def test_the_service_forwards_only_well_formed_messages_for_listed_phones(cloud):  # noqa: F811
    service, github = cloud
    service.apns = FakeAPNs()
    mac = mac_session(service, github)
    phone = phone_session(service, github)
    register = {"token": TOKEN, "environment": "production"}
    call(service, "PUT", "/v1/push", register, phone["session_token"])
    message = {"sealed": SEALED, "thread": "3df1fe6157397275"}
    body = {"phones": [phone["device_id"]], "kind": "attention", "messages": {}}
    for messages in (
        {phone["device_id"]: {**message, "thread": "agent-session-key"}},
        {phone["device_id"]: {**message, "sealed": "Your build finished: secret.py"}},
        {phone["device_id"]: {**message, "extra": "x"}},
        {"f" * 32: message},
    ):
        answer = call(
            service, "POST", "/v1/notify", {**body, "messages": messages}, mac["session_token"]
        )
        assert answer[:2] == (400, {"error": "invalid_messages"})
    body["messages"] = {phone["device_id"]: message}
    assert call(service, "POST", "/v1/notify", body, mac["session_token"])[1] == {"sent": 1}
    assert service.apns.sent == [(TOKEN, "production", "attention", message)]
