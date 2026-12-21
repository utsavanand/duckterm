"""The phone ticket format: the account service mints it, this Mac verifies it."""

import base64
import json
import secrets

import pytest

from duckterm.mobile import tickets

HOST = "a" * 32


def test_tickets_reject_forgery_expiry_and_another_mac():
    secret = secrets.token_bytes(32)
    claims = {
        "account_id": "a",
        "login": "octo",
        "phone_id": "p",
        "phone_name": "Phone",
        "host_id": HOST,
    }
    ticket = tickets.mint(secret, claims, now=1000)
    assert tickets.verify(secret, ticket, HOST, now=1000)["phone_id"] == "p"
    with pytest.raises(ValueError, match="expired"):
        tickets.verify(secret, ticket, HOST, now=1000 + tickets.TICKET_SECONDS)
    with pytest.raises(ValueError, match="another Mac"):
        tickets.verify(secret, ticket, "c" * 32, now=1000)
    with pytest.raises(ValueError, match="signature"):
        tickets.verify(secrets.token_bytes(32), ticket, HOST, now=1000)
    body, signature = ticket.split(".")
    forged = json.loads(base64.urlsafe_b64decode(body + "=="))
    forged["phone_name"] = "Attacker"
    tampered = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
    with pytest.raises(ValueError):
        tickets.verify(secret, tampered + "." + signature, HOST, now=1000)


def test_tickets_carry_a_nonce_and_audience_and_have_one_spelling():
    secret = secrets.token_bytes(32)
    claims = {
        "account_id": "a",
        "login": "octo",
        "phone_id": "p",
        "phone_name": "Phone",
        "host_id": HOST,
    }
    first, second = (tickets.mint(secret, claims, now=1000) for _ in range(2))
    verified = tickets.verify(secret, first, HOST, now=1000)
    assert verified["aud"] == "ducky-pair"
    assert verified["nonce"] != tickets.verify(secret, second, HOST, now=1000)["nonce"]
    body, signature = first.split(".")
    # Padding, foreign characters and flipped unused low bits all decoded to the
    # same signature before; each is now a different, refused ticket.
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    flipped = alphabet[alphabet.index(signature[-1]) ^ 1]
    for variant in (first + "=", first + "!!", f"{body}.{signature[:-1]}{flipped}"):
        with pytest.raises(ValueError, match="Malformed"):
            tickets.verify(secret, variant, HOST, now=1000)
    other = json.loads(base64.urlsafe_b64decode(body + "=="))
    other["aud"] = "something-else"
    resigned = tickets._encode(json.dumps(other).encode())
    signed = tickets._encode(tickets.hmac.new(secret, resigned.encode(), "sha256").digest())
    with pytest.raises(ValueError, match="Malformed"):
        tickets.verify(secret, f"{resigned}.{signed}", HOST, now=1000)
