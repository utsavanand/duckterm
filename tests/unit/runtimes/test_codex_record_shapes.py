"""Malformed JSON shapes cannot hide valid neighboring transcript records."""

import json
from pathlib import Path

import pytest

from duckterm.runtimes.codex import (
    CodexRuntime,
    _parse_message_lines,
    parse_codex_messages,
    parse_codex_transcript,
)
from duckterm.runtimes.message_cache import MessageCache

NON_OBJECTS = [None, [], ["unexpected"], "unexpected", 42, True]
BAD_RECORDS = NON_OBJECTS + [{"type": "response_item", "payload": value} for value in NON_OBJECTS]


def message(text):
    return json.dumps(
        {
            "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": text},
        }
    )


@pytest.mark.parametrize("bad", BAD_RECORDS)
def test_bad_record_preserves_neighbors_and_line_ids(tmp_path, bad):
    path = tmp_path / "rollout.jsonl"
    path.write_text(message("before") + "\n" + json.dumps(bad) + "\n" + message("after"))
    assert parse_codex_transcript(path) == [
        {"role": "user", "text": "before"},
        {"role": "user", "text": "after"},
    ]
    records = parse_codex_messages(path)
    assert [(row["id"], row["blocks"][0]["text"]) for row in records] == [
        (0, "before"),
        (2, "after"),
    ]


@pytest.mark.parametrize("bad", BAD_RECORDS)
def test_bad_append_keeps_cached_identity_and_later_messages(tmp_path, bad):
    path = tmp_path / "rollout.jsonl"
    path.write_text(message("before") + "\n")
    cache = MessageCache(_parse_message_lines)
    first = json.loads(cache.response(path, "codex", "test-native"))["messages"][0]
    with path.open("a") as stream:
        stream.write(json.dumps(bad) + "\n" + message("after"))
    records = json.loads(cache.response(path, "codex", "test-native"))["messages"]
    assert records[0] == first
    assert [(row["id"], row["blocks"][0]["text"]) for row in records] == [
        (0, "before"),
        (2, "after"),
    ]
    # A fresh cache must agree with the append path, including stable keys.
    assert (
        json.loads(MessageCache(_parse_message_lines).response(path, "codex", "test-native"))[
            "messages"
        ]
        == records
    )


@pytest.mark.parametrize(
    "bad", NON_OBJECTS + [{"type": "session_meta", "payload": value} for value in NON_OBJECTS]
)
def test_malformed_metadata_does_not_abort_transcript_discovery(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("HOME", str(tmp_path))
    day = tmp_path / ".codex" / "sessions" / "2026" / "12" / "13"
    day.mkdir(parents=True)
    valid = day / "rollout-2026-12-13T10-00-00-good.jsonl"
    valid.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": "/test-repo"}}))
    invalid = day / "rollout-2026-12-13T11-00-00-bad.jsonl"
    invalid.write_text(json.dumps(bad))
    assert CodexRuntime().latest_transcript(cwd=tmp_path / "other") is None
    assert CodexRuntime().latest_transcript(cwd=Path("/test-repo")) == valid
