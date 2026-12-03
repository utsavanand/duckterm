"""Sign in with Apple: redeem an authorization code, and revoke it on account deletion.

The iPhone gets a code from Apple's native sheet (client id: the app's bundle
id); a Mac gets one through the browser (client id: the Services ID). Either
way the service redeems it here, so the identity token comes straight from
Apple over TLS and its signature needs no separate check (OpenID Connect Core
3.1.3.7). No scopes are requested: Apple tells the service only a stable user
id, no name and no email.

The refresh token is kept only so deleting the account can revoke it, which
App Review requires.
"""

from __future__ import annotations

import base64
import binascii
import json
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from duckterm.cloud.jws import Run, sign_es256

ISSUER = "https://appleid.apple.com"
# Apple accepts client secrets valid up to six months; a day keeps a leaked one short-lived.
SECRET_SECONDS = 24 * 3600

Post = Callable[[str, dict[str, str]], dict[str, Any]]


@dataclass(frozen=True)
class AppleUser:
    sub: str
    refresh_token: str


class AppleError(Exception):
    pass


def post(url: str, form: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(url, data=urlencode(form).encode(), method="POST")
    request.add_header("Accept", "application/json")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read(65536)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AppleError("Apple is unavailable or refused the request") from exc
    try:
        answer = json.loads(raw) if raw else {}
    except ValueError as exc:
        raise AppleError("Unexpected Apple answer") from exc
    if not isinstance(answer, dict):
        raise AppleError("Unexpected Apple answer")
    return answer


def _claims(id_token: object) -> dict[str, Any]:
    parts = id_token.split(".") if isinstance(id_token, str) else []
    if len(parts) != 3:
        raise AppleError("Apple sent no identity token")
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (binascii.Error, ValueError) as exc:
        raise AppleError("Unreadable identity token") from exc
    if not isinstance(claims, dict):
        raise AppleError("Unreadable identity token")
    return claims


class Apple:
    def __init__(
        self,
        key_file: Path,
        key_id: str,
        team_id: str,
        bundle_id: str,
        services_id: str,
        *,
        run: Run = subprocess.run,
        call: Post = post,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.key_file = key_file
        self.key_id = key_id
        self.team_id = team_id
        self.bundle_id = bundle_id
        self.services_id = services_id
        self.run = run
        self.call = call
        self.clock = clock
        self.secrets: dict[str, tuple[float, str]] = {}

    def authorize_url(self, redirect_uri: str, state: str) -> str:
        # With no scopes Apple may answer by query, the same shape as GitHub's callback.
        query = urlencode(
            {
                "client_id": self.services_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "response_mode": "query",
                "state": state,
            }
        )
        return ISSUER + "/auth/authorize?" + query

    def client_secret(self, client_id: str) -> str:
        now = self.clock()
        cached = self.secrets.get(client_id)
        # Renewed an hour early so a secret never expires mid-request.
        if cached is not None and now < cached[0] + SECRET_SECONDS - 3600:
            return cached[1]
        claims = {
            "iss": self.team_id,
            "iat": int(now),
            "exp": int(now) + SECRET_SECONDS,
            "aud": ISSUER,
            "sub": client_id,
        }
        try:
            secret = sign_es256(self.run, self.key_file, self.key_id, claims)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise AppleError("Can't sign the client secret") from exc
        self.secrets[client_id] = (now, secret)
        return secret

    def redeem(self, code: str, client_id: str, redirect_uri: str | None = None) -> AppleUser:
        """The Apple user behind a code issued to `client_id`; AppleError otherwise."""
        form = {
            "client_id": client_id,
            "client_secret": self.client_secret(client_id),
            "code": code,
            "grant_type": "authorization_code",
        }
        if redirect_uri is not None:
            form["redirect_uri"] = redirect_uri
        answer = self.call(ISSUER + "/auth/token", form)
        claims = _claims(answer.get("id_token"))
        sub, refresh = claims.get("sub"), answer.get("refresh_token")
        if (
            claims.get("iss") != ISSUER
            or claims.get("aud") != client_id
            or not isinstance(claims.get("exp"), int)
            or claims["exp"] <= self.clock()
            or not isinstance(sub, str)
            or not 0 < len(sub) <= 255
            or not isinstance(refresh, str)
        ):
            raise AppleError("Apple's answer doesn't identify a user of this app")
        return AppleUser(sub, refresh)

    def revoke(self, client_id: str, refresh_token: str) -> bool:
        try:
            self.call(
                ISSUER + "/auth/revoke",
                {
                    "client_id": client_id,
                    "client_secret": self.client_secret(client_id),
                    "token": refresh_token,
                    "token_type_hint": "refresh_token",
                },
            )
        except AppleError:
            return False
        return True
