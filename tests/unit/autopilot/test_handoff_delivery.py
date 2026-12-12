"""The server hands each waiting pull request to its agent's inbox once, on
its own thread, and tells the run how it went."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from duckterm import server
from duckterm.autopilot import api as ap_api
from duckterm.core.session_api import APIError


def test_each_waiting_hand_off_goes_to_its_agent_and_the_run_hears_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting = [
        {"run_id": "r1", "key": "9e0f", "workspace": "work", "text": "Please merge o/r#5."},
        {"run_id": "r2", "key": "gone", "workspace": "work", "text": "Please merge o/r#6."},
        {"run_id": "r3", "key": "left", "workspace": "work", "text": "Please merge o/r#7."},
    ]
    sent: list[tuple[str, str, str, str]] = []
    heard: list[tuple[str, str | None, str]] = []

    def owner_message(key: str, text: str, *, request_key: str, sender: str) -> str:
        if key == "gone":
            raise APIError(404, "session not found")
        sent.append((key, text, request_key, sender))
        return "q-1"

    monkeypatch.setattr(ap_api, "handoffs", lambda: waiting)
    monkeypatch.setattr(ap_api, "handed", lambda *a: heard.append(a))
    # "left" moved out of the workspace after the autopilot was saved
    targets = [
        {"session_id": "9e0f", "name": "release-dev", "eligible": True},
        {"session_id": "gone", "name": "gone", "eligible": True},
        {"session_id": "left", "name": "left", "eligible": False},
    ]
    api = SimpleNamespace(owner_message=owner_message, broadcast_targets=lambda w: targets)
    app: Any = SimpleNamespace(history=SimpleNamespace(session_api=api))
    app._merge_target = lambda w, k: server.Server._merge_target(app, w, k)
    asyncio.run(server.Server._autopilot_handoffs(app))
    assert sent == [("9e0f", "Please merge o/r#5.", "autopilot-r1", "autopilot")]
    assert heard == [
        ("r1", "q-1", ""),
        ("r2", None, "session not found"),
        ("r3", None, "it is no longer a session in work with an inbox"),
    ]
