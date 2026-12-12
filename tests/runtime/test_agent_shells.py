"""Agents can snapshot only their own open shells; owner controls stay private."""

import asyncio
import io
import json
from urllib.error import HTTPError

import pytest
from tests.runtime import test_session_shells as shell_fixtures
from tests.runtime.test_session_api import dispatch, enroll
from tests.runtime.test_session_shells import wait_for

from duckterm import editions, session_client
from duckterm.agents import tmux
from duckterm.cli import build_parser
from duckterm.session_shells import target_for

rig = shell_fixtures.rig
ROOT = "/api/v1/session"


def identity(rig):
    rig.history.set_meta("shell-test", group="work")
    return enroll(rig.history, "shell-test")


def enable(rig):
    rig.edition = editions.EditionConfig("full", editions.FULL.features | {"multiple_shells"})


def test_agent_read_requires_live_credentials_flag_and_get(rig, monkeypatch):
    headers = identity(rig)
    for route in ("/shells", "/shell/read"):
        assert dispatch(rig, "GET", ROOT + route, {})[0] == 401
        assert dispatch(rig, "GET", ROOT + route, headers)[0] == 403
    enable(rig)
    for method in ("POST", "PATCH", "DELETE"):
        assert dispatch(rig, method, ROOT + "/shell/read", headers)[0] == 405
    assert dispatch(rig, "GET", ROOT + "/shell/read", headers, b'{"key":"other"}')[0] == 400
    for query in (
        "key=other",
        "host=remote",
        "lines=0",
        "lines=2001",
        "lines=-1",
        "lines=1&lines=2",
        "lines=",
        "command=ls",
        "shell=x&shell=y",
    ):
        assert dispatch(rig, "GET", ROOT + "/shell/read?" + query, headers)[0] == 400
    assert dispatch(rig, "GET", ROOT + "/shells?session=other", headers)[0] == 400
    for route in ("/sessions/shell-test/shell", "/sessions/shell-test/shell/1/terminal"):
        assert dispatch(rig, "GET", route, headers)[0] == 403
    monkeypatch.setattr(tmux, "has_tmux", lambda: False)
    assert dispatch(rig, "GET", ROOT + "/shells", headers)[0] == 503
    rig.history.delete_session("shell-test")
    assert dispatch(rig, "GET", ROOT + "/shells", headers)[0] == 401


def test_real_capture_is_bounded_plain_text_and_own_session_only(rig, tmp_path):
    if not tmux.has_tmux():
        pytest.skip("tmux unavailable")
    headers = identity(rig)
    enable(rig)
    assert dispatch(rig, "GET", ROOT + "/shells", headers)[0] == 404
    first = asyncio.run(rig.shells.open("shell-test"))
    owner = {"x-duckterm-token": rig.token}
    assert dispatch(rig, "GET", "/sessions/shell-test/shell", owner)[1]["agent_read"] is True
    second = asyncio.run(rig.shells.open("shell-test", create=True))
    second_id = second["selected_id"]
    asyncio.run(rig.shells.rename("shell-test", second_id, "Build log"))

    async def emit():
        terminal = await rig.shells.terminal("shell-test", second_id)
        await terminal.write(b"printf '\\033[31mOWN_MARKER\\033[0m\\n'\n")

        async def ready():
            from duckterm.agent_shells import _capture

            return "OWN_MARKER" in _capture("shell-test", second_id, 200)

        await wait_for(ready)

    asyncio.run(emit())
    code, listing = dispatch(rig, "GET", ROOT + "/shells", headers)
    assert code == 200 and len(listing["shells"]) == 2
    assert set(listing["shells"][0]) == {"id", "name", "cwd", "foreground"}
    code, read = dispatch(rig, "GET", ROOT + "/shell/read?shell=Build+log&lines=2", headers)
    assert code == 200 and read["shell"]["id"] == second_id
    assert len(read["text"].splitlines()) <= 2 and "\x1b" not in read["text"]
    assert (
        "OWN_MARKER"
        in dispatch(rig, "GET", ROOT + "/shell/read?shell=" + second_id, headers)[1]["text"]
    )
    assert dispatch(rig, "GET", ROOT + "/shell/read", headers)[1]["shell"]["id"] == first["id"]
    foreign = tmux.spawn("other-agent", "cat", str(tmp_path))
    try:
        ok, window = tmux._tmux("display-message", "-p", "-t", "=" + foreign + ":", "#{window_id}")
        assert ok
        for selector in (window.strip()[1:], "other-agent", "rd_other-agent", "%0", "../../other"):
            from urllib.parse import quote

            assert (
                dispatch(rig, "GET", ROOT + "/shell/read?shell=" + quote(selector), headers)[0]
                == 404
            )
        # Credential scope is independent of the peer's sidebar membership.
        rig.history.record(
            {
                "_id": "other",
                "_ts": 1,
                "event_type": "SessionStart",
                "session_key": "other",
                "launched": True,
                "test": True,
                "cwd": str(tmp_path),
            }
        )
        rig.history.set_meta("other", group="work")
        other_headers = enroll(rig.history, "other")
        assert (
            dispatch(rig, "GET", ROOT + "/shell/read?shell=" + second_id, other_headers)[0] == 404
        )
    finally:
        tmux.kill_session("=" + foreign)
        rig.history.delete_session("other")
    # Existing/externally renamed shells still fail closed on ambiguous names.
    assert tmux._tmux(
        "set-window-option",
        "-t",
        "=" + target_for("shell-test") + ":@" + first["id"],
        "@duckterm_shell_label",
        "Build log",
    )[0]
    assert dispatch(rig, "GET", ROOT + "/shell/read?shell=Build+log", headers)[0] == 409
    # A window re-tagged outside ownership must not be readable.
    assert tmux._tmux(
        "set-option", "-t", "=" + target_for("shell-test") + ":^", "@duckterm_owner_shell", "other"
    )[0]
    assert dispatch(rig, "GET", ROOT + "/shell/read", headers)[0] == 409


def test_cli_read_prints_text_and_returns_nonzero_for_no_shell(monkeypatch, capsys):
    monkeypatch.setattr(
        session_client, "client_credentials", lambda: ("http://127.0.0.1:1", "test")
    )
    requests = []

    def respond(req, **_):
        requests.append(req)
        return io.BytesIO(json.dumps({"text": "build passed\n"}).encode())

    monkeypatch.setattr(session_client.instance, "open_local", respond)
    args = build_parser().parse_args(["session", "shell", "read", "Build log", "--lines", "25"])
    assert session_client.main(args) == 0
    assert capsys.readouterr().out == "build passed\n"
    assert requests[0].full_url.endswith("/shell/read?lines=25&shell=Build+log")
    assert requests[0].method == "GET" and requests[0].data is None
    args.lines = 2001
    assert session_client.main(args) == 1
    assert len(requests) == 1

    def missing(req, **_):
        raise HTTPError(
            req.full_url, 404, "No shells", {}, io.BytesIO(b'{"error":"No open companion shells"}')
        )

    monkeypatch.setattr(session_client.instance, "open_local", missing)
    args = build_parser().parse_args(["session", "shells"])
    assert session_client.main(args) == 1
    assert "No open companion shells" in capsys.readouterr().err


def test_capture_removes_unicode_format_controls_without_losing_readable_text(monkeypatch):
    from duckterm import agent_shells

    monkeypatch.setattr(agent_shells, "inspect_shell", lambda *_: {"open": True, "pane_id": "%7"})
    controls = (
        "\u00ad\u061c\u200b\u200c\u200d\u200e\u200f\u202a\u202b"
        "\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"
    )
    monkeypatch.setattr(
        tmux, "_tmux", lambda *_: (True, "first\n" + controls + "café 日本語\tOK\n")
    )
    assert agent_shells._capture("own", "1", 1) == "café 日本語\tOK"
