"""Send Apple push notifications with fixed text and nothing about the agent.

APNs only speaks HTTP/2 and wants an ES256-signed token, and the standard
library has neither, so this runs the VM's openssl (to sign) and curl (built
with nghttp2). Each push is one short curl run: fine at a few pushes a
minute. Switch to one kept HTTP/2 connection if pushes reach about one a second.
"""

from __future__ import annotations

import base64
import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

HOSTS = {
    "production": "https://api.push.apple.com",
    "development": "https://api.sandbox.push.apple.com",
}
# The only words a push carries. Tapping it opens Ducky, which fetches the rest
# from the Mac over its own encrypted connection.
TEXT = {
    "attention": "An agent needs you",
    "finished": "An agent finished its turn",
}
# Apple rejects tokens older than an hour and throttles renewals more often than every
# 20 minutes.
TOKEN_SECONDS = 40 * 60
# Reasons that mean the phone's token will never work again.
GONE = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}

Run = Callable[..., subprocess.CompletedProcess[bytes]]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def raw_signature(der: bytes) -> bytes:
    """openssl writes ECDSA signatures as DER; JWS wants r and s as 32 bytes each."""
    if len(der) < 8 or der[0] != 0x30 or der[2] != 0x02:
        raise ValueError("Unexpected ECDSA signature")
    r_length = der[3]
    r = der[4 : 4 + r_length]
    if der[4 + r_length] != 0x02:
        raise ValueError("Unexpected ECDSA signature")
    s_length = der[5 + r_length]
    s = der[6 + r_length : 6 + r_length + s_length]
    return r.lstrip(b"\0").rjust(32, b"\0") + s.lstrip(b"\0").rjust(32, b"\0")


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class APNs:
    def __init__(
        self,
        key_file: Path,
        key_id: str,
        team_id: str,
        topic: str,
        *,
        run: Run = subprocess.run,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.key_file = key_file
        self.key_id = key_id
        self.team_id = team_id
        self.topic = topic
        self.run = run
        self.clock = clock
        self.token: tuple[float, str] | None = None

    def provider_token(self) -> str:
        now = self.clock()
        if self.token is not None and now - self.token[0] < TOKEN_SECONDS:
            return self.token[1]
        header = _b64(json.dumps({"alg": "ES256", "kid": self.key_id}).encode())
        claims = _b64(json.dumps({"iss": self.team_id, "iat": int(now)}).encode())
        signing_input = f"{header}.{claims}"
        signed = self.run(
            ["openssl", "dgst", "-sha256", "-sign", str(self.key_file)],
            input=signing_input.encode(),
            capture_output=True,
            check=True,
            timeout=10,
        )
        token = f"{signing_input}.{_b64(raw_signature(signed.stdout))}"
        self.token = (now, token)
        return token

    def send(self, device_token: str, environment: str, kind: str) -> str:
        """'sent', 'gone' when the phone's token is dead, or 'failed'."""
        try:
            provider_token = self.provider_token()
        except (OSError, subprocess.SubprocessError, ValueError):
            return "failed"  # A missing or unreadable key; the other pushes still go.
        payload = json.dumps(
            {"aps": {"alert": {"title": "Ducky", "body": TEXT[kind]}, "sound": "default"}}
        )
        # Headers and body go through stdin so the provider token never shows in ps.
        config = "\n".join(
            [
                f"url = {_quoted(HOSTS[environment] + '/3/device/' + device_token)}",
                "http2",
                "silent",
                "max-time = 10",
                f"header = {_quoted('authorization: bearer ' + provider_token)}",
                f"header = {_quoted('apns-topic: ' + self.topic)}",
                'header = "apns-push-type: alert"',
                # A burst of the same kind shows as one notification on the phone.
                f"header = {_quoted('apns-collapse-id: ducky-' + kind)}",
                f"data-binary = {_quoted(payload)}",
                'write-out = "\\n%{http_code}"',
            ]
        )
        try:
            answer = self.run(
                ["curl", "--config", "-"],
                input=config.encode(),
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "failed"
        body, _, status = answer.stdout.decode(errors="replace").rpartition("\n")
        if status == "200":
            return "sent"
        try:
            reason = json.loads(body).get("reason") if body else None
        except ValueError:
            reason = None
        if status == "410" or reason in GONE:
            return "gone"
        if reason in {"ExpiredProviderToken", "InvalidProviderToken"}:
            self.token = None
        return "failed"
