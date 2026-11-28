"""Admission evicts LRU records after measuring a cacheable entry."""

import json
import time
import weakref
from pathlib import Path
from unittest.mock import patch

import pytest

from duckterm.runtimes.claude_code import _parse_message_lines
from duckterm.runtimes.codex import _parse_message_lines as parse_codex
from duckterm.runtimes.message_cache import MessageCache


def record(text: str) -> bytes:
    return (
        json.dumps({"type": "user", "message": {"role": "user", "content": text}}).encode() + b"\n"
    )


@pytest.mark.parametrize("limit", ["files", "bytes"])
def test_lru_records_are_freed_after_measured_admission(tmp_path: Path, limit: str) -> None:
    first, second, incoming = (tmp_path / name for name in ("first", "second", "incoming"))
    for path in (first, second, incoming):
        path.write_bytes(record("message"))
    probe = MessageCache(_parse_message_lines)
    probe.read(first)
    two_records = probe._states[first].retained_bytes * 2
    cache = MessageCache(
        _parse_message_lines,
        max_files=2 if limit == "files" else 8,
        max_bytes=two_records if limit == "bytes" else 128 << 20,
    )
    expected = cache.read(first)
    assert expected == [{"id": 0, "role": "user", "blocks": [{"type": "text", "text": "message"}]}]
    cache.read(second)
    oldest = weakref.ref(cache._states[first])
    newer = weakref.ref(cache._states[second])

    def checked_parser(lines, start):
        assert oldest() is not None, "peers must survive until admission is known"
        assert newer() is cache._states[second]
        return _parse_message_lines(lines, start)

    cache._parser = checked_parser
    assert cache.read(incoming) == expected
    assert oldest() is None
    assert list(cache._states) == [second, incoming]
    cache._parser = _parse_message_lines
    assert cache.read(first) == expected
    assert list(cache._states) == [incoming, first]


def test_growing_current_file_keeps_its_prefix_and_evicts_other_records(tmp_path: Path) -> None:
    current, other = tmp_path / "current", tmp_path / "other"
    content = record("message")
    current.write_bytes(content)
    other.write_bytes(content)
    probe = MessageCache(_parse_message_lines)
    probe.read(current)
    cache = MessageCache(_parse_message_lines, max_bytes=probe._states[current].retained_bytes * 2)
    cache.read(current)
    cache.read(other)
    evicted = weakref.ref(cache._states[other])
    current.write_bytes(content * 2)
    starts = []

    def checked_parser(lines, start):
        assert evicted() is not None
        starts.append(start)
        return _parse_message_lines(lines, start)

    cache._parser = checked_parser
    rows = cache.read(current)
    assert evicted() is None
    assert [row["id"] for row in rows] == [0, 1]
    assert starts[0] == 1
    assert list(cache._states) == [current]


@pytest.mark.parametrize(
    "runtime,parser", [("claude", _parse_message_lines), ("codex", parse_codex)]
)
@pytest.mark.parametrize("kind", ["parsed", "response"])
def test_uncacheable_real_transcript_keeps_warm_peers(tmp_path, monkeypatch, runtime, parser, kind):
    def line(text):
        message = {"role": "user", "content": text}
        item = (
            {"type": "user", "message": message}
            if runtime == "claude"
            else {"type": "response_item", "payload": {"type": "message", **message}}
        )
        return json.dumps(item).encode() + b"\n"

    first, second, incoming = [tmp_path / name for name in ("first", "second", "incoming")]
    for path in (first, second):
        path.write_bytes(line(path.name + "x" * 30_000))
    incoming.write_bytes(line("x") * 400 if kind == "parsed" else line("x" * 110_000))
    settled = max(path.stat().st_ctime_ns for path in (first, second, incoming)) + 3_000_000_000
    monkeypatch.setattr(time, "time_ns", lambda: settled)
    cache = MessageCache(parser, max_bytes=200_000)
    replies = {path: cache.response(path, runtime, path.name) for path in (first, second)}
    for _ in range(3):
        response = json.loads(cache.response(incoming, runtime, "incoming"))
        assert len(response["messages"]) == (400 if kind == "parsed" else 1)
        assert set(cache._states) == {first, second}
        assert sum(state.retained_bytes for state in cache._states.values()) <= 200_000
        with patch.object(Path, "open", side_effect=AssertionError("warm peer reopened")):
            for path, payload in replies.items():
                assert cache.response(path, runtime, path.name) is payload
