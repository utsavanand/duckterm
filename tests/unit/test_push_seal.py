"""Sealed push messages: the same bytes Ducky's PushSeal.swift opens (PushSealTests)."""

import pytest

from duckterm.mobile import sealed

KEY = bytes(range(32))
NONCE = bytes(range(100, 116))
PLAINTEXT = (
    b'{"kind":"attention","name":"main-qa-2",'
    b'"reason":"Asked: Run the full journey again on build 12, or only the chat tests?"}'
)
# Shared with ios/Tests/DuckyCoreTests/PushSealTests.swift; change both or neither.
VECTOR = (
    "AWRlZmdoaWprbG1ub3BxcnM3vrmk0XCGb4CCD5Pm66b3P62PfsPGJJOMIZbquiKKu33kjRKn8mtW2iQJbBnF"
    "IRCb6w5vKXPmwr9s4IEIKfCwlJDdX7MQs_0rleym4JkplDfg0MecM3sd7OFqNjhBBx4nWjxeLup_pCPV6ZrK"
    "7ll8tt14F7U8fZXPTTJC441tIsd1x01t7RlOfxzQCCKKsVH83ZKFGynqOnc"
)


def test_known_answer_matches_the_phone():
    assert sealed.seal(KEY, PLAINTEXT, nonce=NONCE) == VECTOR
    assert sealed.unseal(KEY, VECTOR) == PLAINTEXT
    agent = "5bf30df4142c40f1b72873a988c28260"
    # The per-agent tag changes each UTC day, so the relay can't link a day to the next.
    assert sealed.thread(KEY, agent, "2026-11-29") == "895259a0fd55507a"
    assert sealed.thread(KEY, agent, "2026-11-30") == "e422ba83c3435710"


def test_the_message_hides_its_text_and_changes_every_time():
    first, second = sealed.seal(KEY, PLAINTEXT), sealed.seal(KEY, PLAINTEXT)
    assert first != second
    assert b"main-qa-2" not in first.encode() and sealed.unseal(KEY, second) == PLAINTEXT


@pytest.mark.parametrize("position", [0, 5, 40, -1])
def test_any_changed_byte_or_another_key_is_refused(position):
    raw = bytearray(sealed.base64.urlsafe_b64decode(VECTOR + "=" * (-len(VECTOR) % 4)))
    raw[position] ^= 1
    with pytest.raises(ValueError):
        sealed.unseal(KEY, sealed._b64(bytes(raw)))
    with pytest.raises(ValueError):
        sealed.unseal(bytes(32), VECTOR)


@pytest.mark.parametrize(
    "text", ["", "short", "A" * 44, "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh+"]
)
def test_only_a_32_byte_base64url_key_is_accepted(text):
    with pytest.raises(ValueError):
        sealed.decode_key(text)
    assert sealed.decode_key("AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8") == KEY
