"""Independent owner-shell windows preserve process and parent boundaries."""

import asyncio
import json

import pytest
from tests.runtime import test_session_shells as shell_fixtures
from tests.runtime.test_session_api import dispatch
from tests.runtime.test_session_shells import wait_for

from duckterm import editions
from duckterm.agents import tmux
from duckterm.core.session_api import APIError
from duckterm.session_shells import SessionShells, target_for

rig = shell_fixtures.rig


def test_independent_shells_survive_switch_restart_and_close(rig):
    if not tmux.has_tmux():
        pytest.skip("tmux unavailable")

    async def scenario():
        first = await rig.shells.open("shell-test")
        second = await rig.shells.open("shell-test", create=True)
        second_id = second["selected_id"]
        assert first["id"] != second_id
        assert len(second["shells"]) == 2
        assert (await rig.shells.open("shell-test"))["id"] == first["id"]
        assert len((await rig.shells.status("shell-test"))["shells"]) == 2
        terminal = await rig.shells.terminal("shell-test", second_id)
        await terminal.write(b"sleep 60\n")

        async def running():
            rows = (await rig.shells.status("shell-test"))["shells"]
            return rows[1]["foreground"] == "sleep" and rows[1]["confirmation_required"]

        await wait_for(running)
        await rig.shells.rename("shell-test", second_id, "Server")
        rig.shells = SessionShells(rig)
        rows = (await rig.shells.status("shell-test"))["shells"]
        assert rows[1]["name"] == "Server"
        assert rows[1]["foreground"] == "sleep"
        assert not rows[0]["confirmation_required"]
        closed = await rig.shells.close("shell-test", shell_id=first["id"])
        assert closed["closed"] and closed["open"] and len(closed["shells"]) == 1
        assert closed["id"] == second_id
        blocked = await rig.shells.close("shell-test", shell_id=second_id)
        assert not blocked["closed"]
        stale = await rig.shells.close(
            "shell-test", shell_id=second_id, force=True, expected="stale"
        )
        assert not stale["closed"]
        result = await rig.shells.close(
            "shell-test", shell_id=second_id, force=True, expected=blocked["confirmation_token"]
        )
        assert result["closed"] and not result["open"]

    asyncio.run(scenario())


def test_shell_identity_cannot_attach_or_close_foreign_window(rig, tmp_path):
    if not tmux.has_tmux():
        pytest.skip("tmux unavailable")

    async def scenario():
        await rig.shells.open("shell-test")
        foreign = tmux.spawn("foreign-shell-test", "cat", str(tmp_path))
        try:
            ok, window = tmux._tmux(
                "display-message", "-p", "-t", "=" + foreign + ":", "#{window_id}"
            )
            assert ok
            shell_id = window.strip()[1:]
            for operation in [
                rig.shells.terminal("shell-test", shell_id),
                rig.shells.rename("shell-test", shell_id, "Wrong"),
                rig.shells.close("shell-test", shell_id=shell_id, force=True, expected="x"),
            ]:
                with pytest.raises(APIError):
                    await operation
            assert tmux.session_exists(foreign)
        finally:
            tmux.kill_session("=" + foreign)

    asyncio.run(scenario())


def test_limit_and_parent_cleanup_cover_all_shells(rig):
    if not tmux.has_tmux():
        pytest.skip("tmux unavailable")

    async def scenario():
        for _ in range(8):
            await rig.shells.open("shell-test", create=True)
        with pytest.raises(APIError, match="eight"):
            await rig.shells.open("shell-test", create=True)
        assert len((await rig.shells.status("shell-test"))["shells"]) == 8
        assert await rig._teardown_session("shell-test", rig.history.session("shell-test"))
        assert not tmux.session_exists(target_for("shell-test"))

    asyncio.run(scenario())


def test_new_routes_are_owner_only_and_default_off(rig):
    owner = {"x-duckterm-token": rig.token}
    root = "/sessions/shell-test/shell"
    assert dispatch(rig, "POST", root, owner, b'{"create":true}')[0] == 403
    for method in ("GET", "PATCH", "DELETE"):
        assert dispatch(rig, method, root + "/1", owner)[0] == 403
        assert dispatch(rig, method, root + "/1", {})[0] == 401
    rig.edition = editions.EditionConfig("full", editions.FULL.features | {"multiple_shells"})
    for name in ("", "x\nInjected", "x" * 33, 42):
        assert (
            dispatch(rig, "PATCH", root + "/1", owner, json.dumps({"name": name}).encode())[0]
            == 400
        )
    for payload in ({"create": 1}, {"create": True, "command": "bad"}, {"cwd": "/"}):
        assert dispatch(rig, "POST", root, owner, json.dumps(payload).encode())[0] == 400


def test_renames_keep_names_unique_and_allow_unchanged_names(rig):
    if not tmux.has_tmux():
        pytest.skip("tmux unavailable")

    async def scenario():
        first = await rig.shells.open("shell-test")
        second = await rig.shells.open("shell-test", create=True)
        first_id, second_id = first["id"], second["selected_id"]
        await rig.shells.rename("shell-test", first_id, "Build")
        await rig.shells.rename("shell-test", first_id, " Build ")
        with pytest.raises(APIError, match="already uses"):
            await rig.shells.rename("shell-test", second_id, " Build ")
        results = await asyncio.gather(
            rig.shells.rename("shell-test", first_id, "Shared"),
            rig.shells.rename("shell-test", second_id, "Shared"),
            return_exceptions=True,
        )
        assert sum(isinstance(result, APIError) for result in results) == 1
        names = [row["name"] for row in (await rig.shells.status("shell-test"))["shells"]]
        assert len(names) == len(set(names)) == 2

    asyncio.run(scenario())
