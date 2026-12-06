"""Send Apple push notifications: fixed text, plus a message only the phone can open.

APNs only speaks HTTP/2 and wants an ES256-signed token, and the standard
library has neither, so this runs the VM's openssl (to sign) and curl (built
with nghttp2). Each push is one short curl run: fine at a few pushes a
minute. Switch to one kept HTTP/2 connection if pushes reach about one a second.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from duckterm.cloud.jws import Run, sign_es256

HOSTS = {
    "production": "https://api.push.apple.com",
    "development": "https://api.sandbox.push.apple.com",
}
# The only words this service writes. A sealed message from the Mac rides along;
# Ducky's notification extension opens it and shows the agent's name and reason
# instead, and these words stay when it can't.
TEXT = {
    "attention": "An agent needs you",
    "finished": "An agent finished its turn",
}
# Apple rejects tokens older than an hour and throttles renewals more often than every
# 20 minutes.
TOKEN_SECONDS = 40 * 60
# Reasons that mean the phone's token will never work again.
GONE = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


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
        token = sign_es256(
            self.run, self.key_file, self.key_id, {"iss": self.team_id, "iat": int(now)}
        )
        self.token = (now, token)
        return token

    def send(
        self, device_token: str, environment: str, kind: str, message: dict[str, str] | None = None
    ) -> str:
        """'sent', 'gone' when the phone's token is dead, or 'failed'."""
        try:
            provider_token = self.provider_token()
        except (OSError, subprocess.SubprocessError, ValueError):
            return "failed"  # A missing or unreadable key; the other pushes still go.
        aps: dict[str, object] = {
            "alert": {"title": "Ducky", "body": TEXT[kind]},
            "sound": "default",
        }
        content: dict[str, object] = {"aps": aps}
        # One notification per agent: a newer push about it replaces the older one.
        collapse = "ducky-" + kind
        if message is not None:
            aps.update({"mutable-content": 1, "thread-id": message["thread"]})
            content["sealed"] = message["sealed"]
            collapse = "ducky-" + message["thread"]
        payload = json.dumps(content)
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
                # A burst of the same kind, or about the same agent, shows as one notification.
                f"header = {_quoted('apns-collapse-id: ' + collapse)}",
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
