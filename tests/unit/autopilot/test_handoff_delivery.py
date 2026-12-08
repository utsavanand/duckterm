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
        {"run_id": "r1", "key": "9e0f", "text": "Please merge o/r#5."},
        {"run_id": "r2", "key": "gone", "text": "Please merge o/r#6."},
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
    app: Any = SimpleNamespace(
        history=SimpleNamespace(session_api=SimpleNamespace(owner_message=owner_message))
    )
    asyncio.run(server.Server._autopilot_handoffs(app))
    assert sent == [("9e0f", "Please merge o/r#5.", "autopilot-r1", "autopilot")]
    assert heard == [("r1", "q-1", ""), ("r2", None, "session not found")]
