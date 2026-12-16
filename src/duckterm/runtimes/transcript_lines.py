"""Stream a JSONL transcript one line at a time with bounded allocation.

Lines match path.read_text(errors="replace").splitlines() one for one, so
record order and line identity stay those of the whole-file readers. A line
longer than max_bytes is never materialized: the caller gets its first bytes,
to recognize a record it may skip, and its length.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

CHUNK_BYTES = 1 << 20
PREFIX_BYTES = 512
# Every separator str.splitlines honours, as UTF-8. U+2028/U+2029 and NEL can
# appear raw inside JSON strings, and splitlines splits there too.
_BREAK = re.compile(rb"\r\n|[\n\r\v\f\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9]")


class RecordTooLarge(Exception):
    """A record the reader must not skip exceeds the line bound."""


@dataclass(frozen=True)
class Oversized:
    prefix: bytes
    size: int


def iter_lines(
    path: Path, *, max_bytes: int, chunk_bytes: int = CHUNK_BYTES
) -> Iterator[str | Oversized]:
    line = bytearray()
    prefix = b""
    size = 0

    def add(data: bytes) -> None:
        nonlocal prefix, size
        size += len(data)
        if not prefix and size <= max_bytes:
            line.extend(data)
            return
        if not prefix:
            prefix = bytes(line[:PREFIX_BYTES])
            line.clear()
        prefix += data[: max(0, PREFIX_BYTES - len(prefix))]

    def take() -> str | Oversized:
        nonlocal prefix, size
        result: str | Oversized = (
            Oversized(prefix, size) if prefix else line.decode(errors="replace")
        )
        line.clear()
        prefix, size = b"", 0
        return result

    with path.open("rb") as source:
        carry = b""
        while True:
            chunk = source.read(chunk_bytes)
            buffer = carry + chunk
            # Hold back two bytes so CRLF and three-byte separators are never split.
            limit = max(0, len(buffer) - 2) if chunk else len(buffer)
            start = 0
            for match in _BREAK.finditer(buffer):
                if match.start() >= limit:
                    break
                add(buffer[start : match.start()])
                yield take()
                start = match.end()
            if start < limit:
                add(buffer[start:limit])
                start = limit
            carry = buffer[start:]
            if not chunk:
                break
        if size:
            yield take()
