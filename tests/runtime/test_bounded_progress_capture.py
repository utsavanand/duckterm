"""Checkpoint capture streams the transcript and keeps whole-history facts exact."""

import asyncio
import json
import random
import tracemalloc
import uuid
from pathlib import Path

import pytest

from duckterm import memory_sources
from duckterm.core import progress
from duckterm.core.saved_progress import TranscriptSummary
from duckterm.core.session_api import APIError
from duckterm.handoff_review import source_manifest
from duckterm.persistence.history import HistoryStore
from duckterm.persistence.saved_state import fingerprint
from duckterm.runtimes import codex, transcript_lines
from duckterm.runtimes.claude_code import iter_transcript, parse_transcript
from duckterm.server import Server

SEPARATORS = [b"\n", b"\r", b"\r\n", b"\x0b", b"\x0c", b"\x1c", b"\x1d", b"\x1e", b"\xc2\x85"]
SEPARATORS += [b"\xe2\x80\xa8", b"\xe2\x80\xa9"]
NEAR_MISSES = [b"\x1f", b"\x85", b"\xc2", b"\xe2\x80", b"\xf0\x9f", b"\xff", b"\xed\xa0\x80"]


def codex_line(text: str, role: str = "assistant") -> bytes:
    payload = {"type": "message", "role": role, "content": [{"type": "output_text", "text": text}]}
    return json.dumps({"timestamp": "t", "type": "response_item", "payload": payload}).encode()


def compacted_line(size: int) -> bytes:
    history = json.dumps([{"type": "text", "text": "x" * size}])
    return f'{{"timestamp":"t","type":"compacted","payload":{{"history":{history}}}}}'.encode()


def old_prompt_tail(records: list[dict[str, str]]) -> str:
    return "\n".join(f"{r['role']}: {r['text']}" for r in records)[
        -progress._MAX_TRANSCRIPT_CHARS :
    ]


def old_excerpts(records: list[dict[str, str]]) -> list[dict[str, object]]:
    """The handoff manifest's excerpts as main computed them from the full list."""
    excerpts = []
    for index in sorted({0, *range(max(0, len(records) - 3), len(records))}):
        record = records[index]
        text = record["text"].encode()[:1500].decode(errors="ignore")
        excerpts.append(
            {
                "record_index": index,
                "role": record["role"],
                "text": text,
                "content_hash": fingerprint(record),
                "truncated": text != record["text"],
            }
        )
    return excerpts


def summarize(records: list[dict[str, str]]) -> TranscriptSummary:
    summary = TranscriptSummary()
    for record in records:
        summary.add(record)
    return summary


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 1 << 20])
def test_lines_match_replacement_decoding_and_splitlines(tmp_path, chunk) -> None:
    rng = random.Random(chunk)
    atoms = [b"a", b'{"k":1}', b"\xf0\x9f\xa6\x86", *SEPARATORS, *NEAR_MISSES]
    path = tmp_path / "t.jsonl"
    for _ in range(3000):
        data = b"".join(rng.choice(atoms) for _ in range(rng.randint(0, 24)))
        path.write_bytes(data)
        lines = list(transcript_lines.iter_lines(path, max_bytes=1 << 20, chunk_bytes=chunk))
        assert lines == data.decode(errors="replace").splitlines(), data


def test_oversized_line_reports_prefix_and_size_without_its_contents(tmp_path) -> None:
    path = tmp_path / "t.jsonl"
    big = b'{"type":"compacted",' + b"y" * 5000
    path.write_bytes(b"small\r\n" + big + b"\xe2\x80\xa8after")
    lines = list(transcript_lines.iter_lines(path, max_bytes=100, chunk_bytes=7))
    assert lines[0] == "small"
    assert lines[1] == transcript_lines.Oversized(big[: transcript_lines.PREFIX_BYTES], len(big))
    assert lines[2] == "after"


@pytest.mark.parametrize("character", ["a", "é", "🦆"])
def test_large_valid_chunks_keep_raw_sizes_and_unicode_separators(tmp_path, character) -> None:
    path = tmp_path / "valid.jsonl"
    huge = (character * 300_000).encode()
    parts = [b"small", huge, "café 🦆".encode(), huge, b"end"]
    separators = [b"\r\n", b"\xe2\x80\xa8", b"\xc2\x85", b"\x1e"]
    path.write_bytes(
        b"".join(p + s for p, s in zip(parts[:-1], separators, strict=True)) + parts[-1]
    )
    expected = [
        (
            transcript_lines.Oversized(p[: transcript_lines.PREFIX_BYTES], len(p))
            if len(p) > 4096
            else p.decode()
        )
        for p in parts
    ]
    assert list(transcript_lines.iter_lines(path, max_bytes=4096)) == expected


def test_codex_stream_matches_whole_file_parser(tmp_path) -> None:
    path = tmp_path / "rollout.jsonl"
    data = b"\n".join(
        [
            b'{"timestamp":"t","type":"session_meta","payload":{"cwd":"/x"}}',
            codex_line("café \U0001f986"),
            codex_line("bad", role="user").replace(b"bad", b"bad\\u0000"),
            codex_line("split inside"),  # splitlines breaks inside the JSON string
            b'{"type":"response_item","payload":"not a dict"}',
            b"[1, 2]",
            b'{"type": "response_item", "payload": {"type": "message", "role": "user", '
            b'"content": "raw \xff byte"}}',
            b"",
            codex_line("unterminated final record"),
        ]
    )
    path.write_bytes(data)
    expected = codex.parse_codex_transcript(path)
    assert expected[-1]["text"] == "unterminated final record"
    assert list(codex.iter_codex_transcript(path)) == expected


def test_codex_skips_only_oversized_compaction_copies(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(memory_sources, "MAX_LINE_BYTES", 4096)
    path = tmp_path / "rollout.jsonl"
    path.write_bytes(
        b"\n".join([codex_line("before"), compacted_line(50_000), codex_line("after")])
    )
    assert list(codex.iter_codex_transcript(path)) == codex.parse_codex_transcript(path)

    # The same payload with "type" after a container is not the proven writer shape.
    reordered = b'{"payload":{"history":["' + b"x" * 50_000 + b'"]},"type":"compacted"}'
    path.write_bytes(b"\n".join([codex_line("before"), reordered]))
    with pytest.raises(transcript_lines.RecordTooLarge):
        list(codex.iter_codex_transcript(path))

    path.write_bytes(b"\n".join([codex_line("before"), codex_line("z" * 50_000)]))
    with pytest.raises(transcript_lines.RecordTooLarge):
        list(codex.iter_codex_transcript(path))


def test_claude_stream_matches_parser_and_replaces_invalid_bytes(tmp_path, monkeypatch) -> None:
    path = tmp_path / "claude.jsonl"
    rows = [
        {"type": "user", "message": {"role": "user", "content": "hello é"}},
        {
            "type": "assistant",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
        },
        {"type": "summary", "summary": "ignored"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    assert list(iter_transcript(path)) == parse_transcript(path)

    path.write_bytes(
        path.read_bytes() + json.dumps(rows[0]).encode().replace(b"hello", b"he\xffllo")
    )
    with pytest.raises(UnicodeDecodeError):
        parse_transcript(path)
    assert list(iter_transcript(path))[-1]["text"] == "he�llo é"

    monkeypatch.setattr(memory_sources, "MAX_LINE_BYTES", 64)
    with pytest.raises(transcript_lines.RecordTooLarge):
        list(iter_transcript(path))


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4, 9])
def test_summary_equals_full_list_computation(count) -> None:
    rng = random.Random(count)
    records = [
        {
            "role": rng.choice(["user", "assistant"]),
            "text": rng.choice(["short", "é\U0001f986 " * 900, "x" * 2500, "line\nbreak"]),
        }
        for _ in range(count)
    ]
    summary = summarize(records)
    full = "\n".join(f"{r['role']}: {r['text']}" for r in records)
    assert summary.digest() == fingerprint(records)
    assert summary.chars == len(full)
    assert summary.count == len(records)
    assert summary.tail == old_prompt_tail(records)
    assert progress.build_prompt(summary.tail, None, "g") == progress.build_prompt(
        old_prompt_tail(records), None, "g"
    )
    assert summary.excerpts() == (old_excerpts(records) if records else [])
    assert summary.terminal is False
    assert summarize([{"role": "terminal", "text": "$ ls"}]).terminal is True


def test_older_change_with_identical_tail_changes_whole_history_facts() -> None:
    tail = [{"role": "assistant", "text": "z" * 9000}]
    original = summarize([{"role": "user", "text": "Never publish without review."}, *tail])
    rewritten = summarize([{"role": "user", "text": "Always publish without review."}, *tail])
    grown = summarize([{"role": "user", "text": "Never publish without review. Also X."}, *tail])
    assert original.tail == rewritten.tail == grown.tail
    assert len({original.digest(), rewritten.digest(), grown.digest()}) == 3
    assert grown.chars > original.chars > progress._MAX_TRANSCRIPT_CHARS


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HOME", str(tmp_path))
    session_id = str(uuid.uuid4())
    rollout = tmp_path / ".codex" / "sessions" / "2026" / f"rollout-2026-{session_id}.jsonl"
    rollout.parent.mkdir(parents=True)
    history = HistoryStore(tmp_path / "db.sqlite")
    server = Server(history=history)
    server.bus.publish(
        {
            "event_type": "SessionStart",
            "session_key": "test-capture",
            "runtime": "codex",
            "session_id": session_id,
            "test": True,
            "cwd": str(tmp_path),
        }
    )
    try:
        yield server, rollout
    finally:
        server.history.purge_test_sessions()
        history.close()


def test_capture_streams_with_bounded_memory_and_full_history_facts(rig, monkeypatch) -> None:
    server, rollout = rig
    monkeypatch.setattr(memory_sources, "MAX_LINE_BYTES", 1 << 20)
    lines = [codex_line(f"message {i} " + "m" * 2000) for i in range(2000)]
    lines[1000:1000] = [compacted_line(4 << 20)] * 3
    rollout.write_bytes(b"\n".join(lines) + b"\n")
    expected = codex.parse_codex_transcript(rollout)

    def refuse(*_args, **_kwargs):
        raise AssertionError("capture read the whole transcript")

    monkeypatch.setattr(Path, "read_text", refuse)
    tracemalloc.start()
    try:
        captured = asyncio.run(server.progress_coordinator.capture("test-capture"))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert rollout.stat().st_size > 16 << 20
    # Reading the whole file would hold more than its 16 MiB at once.
    assert peak < 8 << 20
    assert captured is not None
    source = captured["source"]
    assert source["transcript_hash"] == fingerprint(expected)
    assert source["transcript_chars"] == len(
        "\n".join(f"{r['role']}: {r['text']}" for r in expected)
    )
    assert source["transcript_used_chars"] == progress._MAX_TRANSCRIPT_CHARS
    assert captured["transcript_records"] == len(expected) == 2000
    assert captured["transcript_tail"] == old_prompt_tail(expected)
    manifest = source_manifest("test-capture", captured)["conversation"]
    assert manifest["record_count"] == 2000
    assert manifest["excerpts"] == old_excerpts(expected)
    assert [e["record_index"] for e in manifest["excerpts"]] == [0, 1997, 1998, 1999]


def test_capture_fails_explicitly_on_an_oversized_message(rig, monkeypatch) -> None:
    server, rollout = rig
    monkeypatch.setattr(memory_sources, "MAX_LINE_BYTES", 4096)
    rollout.write_bytes(codex_line("ok") + b"\n" + codex_line("w" * 10_000) + b"\n")
    with pytest.raises(APIError) as error:
        asyncio.run(server.progress_coordinator.capture("test-capture"))
    assert error.value.status == 413


def test_capture_preserves_escaped_surrogates_in_canonical_history(rig) -> None:
    server, rollout = rig
    text = "high: " + chr(0xD800) + " low: " + chr(0xDC00) + " valid: 🦆"
    rollout.write_bytes(codex_line(text) + b"\n")
    records = codex.parse_codex_transcript(rollout)
    captured = asyncio.run(server.progress_coordinator.capture("test-capture"))
    assert captured is not None
    assert captured["source"]["transcript_hash"] == fingerprint(records)
    assert captured["source"]["transcript_chars"] == len("assistant: " + text)
    assert captured["transcript_tail"] == "assistant: " + text
    excerpt = captured["transcript_excerpts"][0]
    assert excerpt["content_hash"] == fingerprint(records[0])
    assert excerpt["text"] == "high: ? low: ? valid: 🦆"
    assert excerpt["truncated"] is True


def test_claude_escaped_surrogates_only_change_display_excerpt(tmp_path) -> None:
    path = tmp_path / "claude.jsonl"
    text = chr(0xD800) + chr(0xDC01) + " 🦆 " + chr(0xDC00)
    path.write_text(json.dumps({"role": "user", "content": text}) + "\n")
    records = parse_transcript(path)
    summary = summarize(list(iter_transcript(path)))
    assert summary.digest() == fingerprint(records)
    assert summary.tail == old_prompt_tail(records)
    assert summary.chars == len("user: " + records[0]["text"])
    assert summary.excerpts()[0]["text"].endswith(" 🦆 ?")


def test_capture_discards_a_transcript_that_changes_during_the_read(rig, monkeypatch) -> None:
    server, rollout = rig
    rollout.write_bytes(b"\n".join(codex_line(f"m{i}") for i in range(5)) + b"\n")
    real = codex.iter_codex_transcript
    appended = []

    def appending(path):
        for index, record in enumerate(real(path)):
            if index == 2 and not appended:
                with path.open("ab") as output:
                    output.write(codex_line("written mid-read") + b"\n")
                appended.append(index)
            yield record

    monkeypatch.setattr(codex, "iter_codex_transcript", appending)
    attempts = [asyncio.run(server.progress_coordinator.capture("test-capture")) for _ in range(2)]
    # The read that saw the file change is discarded; the retry covers the new record.
    assert [a and a["transcript_records"] for a in attempts] == [None, 6]
    assert attempts[1]["transcript_excerpts"][-1]["text"] == "written mid-read"
