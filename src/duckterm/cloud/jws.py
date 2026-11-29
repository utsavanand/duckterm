"""ES256 tokens signed by the VM's openssl, for APNs and Sign in with Apple.

Apple hands out one kind of key (.p8, P-256) for both, and the standard library
has no elliptic-curve signing, so openssl signs and this file only reshapes.
"""

from __future__ import annotations

import base64
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

Run = Callable[..., subprocess.CompletedProcess[bytes]]


def b64url(data: bytes) -> str:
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


def sign_es256(run: Run, key_file: Path, key_id: str, claims: dict[str, Any]) -> str:
    header = b64url(json.dumps({"alg": "ES256", "kid": key_id}).encode())
    signing_input = f"{header}.{b64url(json.dumps(claims).encode())}"
    signed = run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_file)],
        input=signing_input.encode(),
        capture_output=True,
        check=True,
        timeout=10,
    )
    return f"{signing_input}.{b64url(raw_signature(signed.stdout))}"
