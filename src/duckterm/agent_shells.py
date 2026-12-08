"""Credential-scoped, one-shot reads of already-open companion shells."""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from duckterm.agents import tmux
from duckterm.core.session_api import APIError
from duckterm.session_shells import inspect_shell

if TYPE_CHECKING:
    from duckterm.server import Server

# capture-pane omits styling without -e. Strip any remaining escape/control
# sequences too: shell output is untrusted text, never terminal instructions.
_ESCAPE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[PX^_].*?\x1b\\|[@-_])", re.DOTALL
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {field: row[field] for field in ("id", "name", "cwd", "foreground")}


def _capture(key: str, shell_id: str, lines: int) -> str:
    row = inspect_shell(key, shell_id)
    if not row["open"]:
        raise APIError(404, "Shell is closed")
    # Use the verified pane identity, never a caller-supplied tmux target. Pane
    # IDs are not reused during a server lifetime. Closing/replacing a window
    # therefore fails rather than capturing its replacement.
    ok, output = tmux._tmux("capture-pane", "-p", "-t", row["pane_id"], "-S", str(-lines))
    if not ok:
        raise APIError(409, "Shell closed or became unavailable; list shells and retry")
    clean = _CONTROL.sub("", _ESCAPE.sub("", output))
    clean = "".join(char for char in clean if unicodedata.category(char) != "Cf")
    return "\n".join(clean.rstrip("\n").splitlines()[-lines:])


async def request(
    server: Server, method: str, path: str, headers: dict[str, str], body: bytes
) -> dict[str, Any]:
    key = server.history.session_api.authenticate(headers)
    server.require_feature("multiple_shells")
    server.require_feature("shell")
    if method != "GET":
        raise APIError(405, "Companion-shell access is read-only")
    if body:
        raise APIError(400, "Shell reads do not accept a request body")
    parsed = urlsplit(path)
    listing = parsed.path == "/api/v1/session/shells"
    query = parse_qs(parsed.query, keep_blank_values=True)
    allowed = set() if listing else {"shell", "lines"}
    if set(query) - allowed or any(len(values) != 1 for values in query.values()):
        raise APIError(400, "Unsupported shell-read parameters")
    count = query.get("lines", ["200"])[0]
    if not re.fullmatch(r"[0-9]{1,4}", count) or not 1 <= int(count) <= 2000:
        raise APIError(400, "lines must be between 1 and 2000")
    async with server.shells.lock(key):
        rows = (await server.shells.status(key))["shells"]
        if not rows:
            raise APIError(404, "No open companion shells; the owner can open one in Shell")
        if listing:
            return {"shells": [_public(row) for row in rows]}
        selector = query.get("shell", [None])[0]
        matches = rows[:1] if selector is None else [row for row in rows if row["id"] == selector]
        if not matches:
            matches = [row for row in rows if row["name"] == selector]
        if not matches:
            raise APIError(404, "No matching shell in your session")
        if len(matches) != 1:
            raise APIError(409, "Shell name is ambiguous; use an ID from session shells")
        row = matches[0]
        text = await asyncio.to_thread(_capture, key, row["id"], int(count))
        return {"shell": _public(row), "text": text, "lines": int(count)}
