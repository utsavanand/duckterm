"""The public API contract: every stable route is listed in stable_routes.json
with an example request and the response fields it promises, and calling it
with that example still returns at least those fields.

Within 0.x a stable route never removes or renames a field, and never changes
what one means, without a release note and one release that serves both shapes.
Adding fields is always allowed, so a new field passes; a missing one fails.

After an intended change (a new stable route, or a release that retires a
field), regenerate the file and review its diff:

    DUCKTERM_UPDATE_CONTRACT=1 pytest tests/contract
"""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from tests.runtime.test_session_api import Writer, enroll

from duckterm import server as server_module
from duckterm.core.session_api import SessionAPI
from duckterm.persistence.history import HistoryStore
from duckterm.server import Server

SNAPSHOT = Path(__file__).with_name("stable_routes.json")
UPDATE = os.environ.get("DUCKTERM_UPDATE_CONTRACT") == "1"
AGENT = "/api/v1/session"


def route_path(route: server_module.Route) -> str:
    if route.prefix is None:
        return route.matcher
    name = "<folder>" if route.prefix == "/folders/" else "<key>"
    return route.prefix + name + (route.suffix or "")


def stable_routes() -> set[tuple[str, str]]:
    owner = {(r.method, route_path(r)) for r in server_module._ROUTES if r.stable}
    return owner | {(method, AGENT + path) for method, path in SessionAPI.STABLE}


# Objects keyed by data (a session key, say) rather than by field names.
MAPS = {"counts", "unanswered_counts"}


def shape(value: Any, field: str = "") -> Any:
    """Field names, recursively: an object's keys, and for a list of objects
    the union of its items' keys. A map in MAPS is {"<key>": its values'
    shape}. Values are not part of the contract."""
    if isinstance(value, dict) and field in MAPS:
        return {"<key>": shape(next(iter(value.values()))) if value else None}
    if isinstance(value, dict):
        return {key: shape(item, key) for key, item in sorted(value.items())}
    if isinstance(value, list):
        merged: dict[str, Any] = {}
        for item in value:
            if isinstance(item, dict):
                for key, sub in shape(item).items():
                    merged.setdefault(key, sub)
        return [merged] if merged else []
    return None


def missing(promised: Any, live: Any, at: str = "") -> list[str]:
    if isinstance(promised, dict):
        if not isinstance(live, dict):
            return [at or "<response>"]
        return [
            gone
            for key, sub in promised.items()
            for gone in (
                [f"{at}{key}"] if key not in live else missing(sub, live[key], f"{at}{key}.")
            )
        ]
    if isinstance(promised, list) and promised:
        if not isinstance(live, list) or not live:
            return []  # an empty list today cannot show its items' fields
        return missing(promised[0], live[0], f"{at}[].")
    return []


# Streams are part of the API but carry events, not one JSON body; their
# routes are listed so removing one fails, and their framing is documented.
STREAMS = {
    ("GET", "/stream"): "sse",
    ("GET", "/sessions/<key>/output"): "sse",
    ("GET", "/sessions/<key>/terminal"): "websocket",
    ("GET", "/ws"): "websocket",
}


async def call(app: Server, method: str, path: str, headers: dict, body: Any = None, cwd=""):
    writer = Writer()
    raw = b"" if body is None else json.dumps(body).replace("<cwd>", str(cwd)).encode()
    await app._dispatch(method, path, asyncio.StreamReader(), writer, headers, raw)
    head, data = writer.data.split(b"\r\n\r\n", 1)
    return int(head.split()[1]), json.loads(data)


async def exercise(app: Server, history: HistoryStore, cwd: Path) -> dict:
    """Call every JSON route once, in an order where each has something to
    act on, and return {(method, path): (status, request, response)}."""
    owner = {"x-duckterm-token": app.token}
    seen: dict[tuple[str, str], tuple[int, Any, Any]] = {}

    async def hit(method, template, path, headers=owner, body=None):
        status, result = await call(app, method, path, headers, body, cwd)
        seen[(method, template)] = (status, body, result)
        return result

    await hit("GET", "/edition", "/edition")
    await hit("GET", "/feature-flags", "/feature-flags")
    await hit("POST", "/folders", "/folders", body={"name": "Contract", "parent": ""})
    await hit("GET", "/folders", "/folders")
    launched = await hit(
        "POST",
        "/sessions/launch",
        "/sessions/launch",
        body={
            "runtime": "generic",
            "command": "sh -c 'exec cat'",
            "cwd": "<cwd>",
            "name": "contract-agent",
            "group": "Contract",
            "in_terminal": False,
            "test": True,
        },
    )
    key = launched["session_key"]
    try:
        await asyncio.sleep(0.2)
        await hit("GET", "/sessions", "/sessions")
        await hit("GET", "/tree", "/tree")
        await hit("GET", "/sessions/<key>", f"/sessions/{key}")
        await hit("PATCH", "/sessions/<key>", f"/sessions/{key}", body={"name": "contract"})
        await hit("POST", "/sessions/<key>/input", f"/sessions/{key}/input", body={"text": "hello"})
        await hit(
            "POST",
            "/sessions/<key>/message",
            f"/sessions/{key}/message",
            body={"text": "Owner note for the contract test", "mode": "inbox"},
        )
        await hit("GET", "/sessions/<key>/messages", f"/sessions/{key}/messages")
        await hit("GET", "/sessions/<key>/events", f"/sessions/{key}/events")
        await hit("GET", "/session-inbox-counts", "/session-inbox-counts")

        # The agent half, from a session enrolled the way DuckTerm enrolls one.
        for peer in ("contract-a", "contract-b"):
            history.record(
                {
                    "_id": peer,
                    "_ts": 1,
                    "event_type": "SessionStart",
                    "session_key": peer,
                    "cwd": str(cwd),
                    "test": True,
                }
            )
            history.set_meta(peer, group="Contract", name=peer)
        agent = enroll(history, "contract-a", "Contract")
        other = enroll(history, "contract-b", "Contract")
        await hit("GET", AGENT + "/self", AGENT + "/self", agent)
        await hit("GET", AGENT + "/peers", AGENT + "/peers", agent)
        asked = await hit(
            "POST",
            AGENT + "/questions",
            AGENT + "/questions",
            {**agent, "idempotency-key": "contract-1"},
            {"target_session_id": "contract-b", "question": "Ready?", "timeout_seconds": 0},
        )
        qid = asked["id"]
        await hit("GET", AGENT + "/questions/<id>", f"{AGENT}/questions/{qid}", agent)
        await hit("GET", AGENT + "/inbox", AGENT + "/inbox", other)
        await hit(
            "POST",
            AGENT + "/questions/<id>/<transition>",
            f"{AGENT}/questions/{qid}/answer",
            other,
            {"text": "Yes"},
        )

        await hit("POST", "/sessions/<key>/stop", f"/sessions/{key}/stop")
        await hit("DELETE", "/sessions/<key>", f"/sessions/{key}")
        await hit("PATCH", "/folders/<folder>", "/folders/Contract", body={"name": "Contract 2"})
        await hit("DELETE", "/folders/<folder>", "/folders/Contract%202")
    finally:
        await app.orchestrator.stop(key)
    return seen


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DUCKTERM_SUMMARIZER", "off")
    monkeypatch.setenv("DUCKTERM_NO_TERMINAL", "1")
    history = HistoryStore(tmp_path / "db.sqlite")
    app = Server(history=history)
    cwd = tmp_path / "work"
    cwd.mkdir()
    try:
        yield asyncio.run(exercise(app, history, cwd))
    finally:
        history.purge_test_sessions()
        history.close()


def test_every_stable_route_is_in_the_contract_and_answers_with_its_fields(live):
    routes = stable_routes()
    assert set(live) | STREAMS.keys() == routes, "a stable route has no contract call"
    current = []
    for method, path in sorted(routes, key=lambda r: (r[1], r[0])):
        entry: dict[str, Any] = {"method": method, "path": path}
        if (method, path) in STREAMS:
            entry["transport"] = STREAMS[(method, path)]
        else:
            status, request, response = live[(method, path)]
            assert 200 <= status < 300, (method, path, status, response)
            entry["transport"] = "json"
            if request is not None:
                entry["request"] = request
            entry["response"] = shape(response)
        current.append(entry)
    if UPDATE:
        SNAPSHOT.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n")
    promised = json.loads(SNAPSHOT.read_text())
    listed = {(e["method"], e["path"]) for e in promised}
    assert listed == routes, "stable_routes.json and Route.stable / SessionAPI.STABLE differ"
    by_route = {(e["method"], e["path"]): e for e in current}
    for entry in promised:
        live_entry = by_route[(entry["method"], entry["path"])]
        assert live_entry["transport"] == entry["transport"], entry["path"]
        assert live_entry.get("request") == entry.get("request"), entry["path"]
        gone = missing(entry.get("response"), live_entry.get("response"))
        assert not gone, f"{entry['method']} {entry['path']} no longer returns {gone}"


def test_a_removed_field_is_reported():
    promised = {"sessions": [{"session_key": None, "name": None}], "total": None}
    live = {"sessions": [{"session_key": None}], "extra": None}
    assert missing(promised, live) == ["sessions.[].name", "total"]
