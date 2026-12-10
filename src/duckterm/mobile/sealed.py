"""Seal what a push says so only the phone that owns the key can read it.

Each account phone hands this Mac a random 32-byte push key over the pinned
bridge connection. The relay and Apple carry the sealed bytes and never see
the agent's name or why it needs the owner.

The server is standard library only, which has no AES, so this is
encrypt-then-MAC built from HMAC-SHA256: HKDF gives separate encryption and
authentication keys, HMAC(enc, nonce || counter) is the keystream, and a full
32-byte HMAC tag covers version, nonce and ciphertext. Ducky's Swift side
(PushSeal.swift) does the same, checked against a shared test vector.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct

VERSION = 1
KEY_BYTES = 32
NONCE_BYTES = 16
TAG_BYTES = 32


def _hkdf(key: bytes, label: bytes) -> bytes:
    # RFC 5869 with no salt (HashLen zero bytes) and one output block.
    prk = hmac.digest(bytes(32), key, hashlib.sha256)
    return hmac.digest(prk, label + b"\x01", hashlib.sha256)


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = (
        hmac.digest(key, nonce + struct.pack(">I", counter), hashlib.sha256)
        for counter in range((length + 31) // 32)
    )
    return b"".join(blocks)[:length]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def decode_key(text: str) -> bytes:
    """The phone's push key from its base64url text; ValueError if it isn't 32 bytes."""
    if not isinstance(text, str) or len(text) != 43:
        raise ValueError("Invalid push key")
    key = base64.urlsafe_b64decode(text + "=")
    if len(key) != KEY_BYTES or _b64(key) != text:
        raise ValueError("Invalid push key")
    return key


def seal(key: bytes, plaintext: bytes, *, nonce: bytes | None = None) -> str:
    nonce = secrets.token_bytes(NONCE_BYTES) if nonce is None else nonce
    stream = _keystream(_hkdf(key, b"ducky push enc v1"), nonce, len(plaintext))
    body = bytes([VERSION]) + nonce + bytes(a ^ b for a, b in zip(plaintext, stream, strict=True))
    tag = hmac.digest(_hkdf(key, b"ducky push mac v1"), body, hashlib.sha256)
    return _b64(body + tag)


def unseal(key: bytes, sealed: str) -> bytes:
    raw = base64.urlsafe_b64decode(sealed + "=" * (-len(sealed) % 4))
    if len(raw) < 1 + NONCE_BYTES + TAG_BYTES or raw[0] != VERSION:
        raise ValueError("Unreadable push")
    body, tag = raw[:-TAG_BYTES], raw[-TAG_BYTES:]
    expected = hmac.digest(_hkdf(key, b"ducky push mac v1"), body, hashlib.sha256)
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Unreadable push")
    nonce, ciphertext = body[1 : 1 + NONCE_BYTES], body[1 + NONCE_BYTES :]
    stream = _keystream(_hkdf(key, b"ducky push enc v1"), nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))


def thread(key: bytes, session_key: str, day: str) -> str:
    """A per-agent tag that groups and replaces pushes without telling the relay which agent.

    It changes every UTC day (`day` is YYYY-MM-DD), so the relay can tell that pushes
    belong to the same agent only within one day, not across the owner's whole history.
    """
    label = b"ducky push thread v1 " + day.encode()
    tag = hmac.digest(_hkdf(key, label), session_key.encode(), hashlib.sha256)
    return tag[:8].hex()
