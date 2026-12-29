"""Shared hooks survive app removal without crossing independent profiles."""

import concurrent.futures
import hashlib
import http.server
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from duckterm.agents import hook_dispatch, hooks_install
from duckterm.helpers import instance

SOURCE = hooks_install.hook_script_path()
APP_SCRIPT = (
    "Contents/Resources/python/lib/python3.13/site-packages/duckterm/hooks/duckterm-hook.sh"
)


# Revision 2 shipped two different scripts (v0.4.197, v0.4.216) and every Mac
# that installed the first one refused the second: "Shared hook revision changed
# without a revision increment". Pin the script to its revision.
REVISION_SCRIPT_SHA256 = {
    4: "2a1462c41309b311d85a1b8062d64c8dde02d50086eebb1b43dcf758a1d5e0c4",
}


def test_hook_script_change_requires_revision_increment() -> None:
    digest = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert (
        REVISION_SCRIPT_SHA256.get(hook_dispatch.REVISION) == digest
    ), "duckterm-hook.sh changed: increment hook_dispatch.REVISION and pin the new digest"


@pytest.fixture
def home(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in list(os.environ):
        if name.startswith("DUCKTERM_"):
            monkeypatch.delenv(name)
    return tmp_path


def profile(monkeypatch, name: str) -> None:
    for key, value in {
        "DUCKTERM_DESKTOP_PROFILE": name,
        "DUCKTERM_INSTANCE": "" if name == "full" else name,
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("DUCKTERM_HOME", "DUCKTERM_PORT", "DUCKTERM_URL", "DUCKTERM_TMUX_SOCKET"):
        monkeypatch.delenv(name, raising=False)


def app(home: Path, name: str) -> Path:
    jq = shutil.which("jq")
    if not jq:
        pytest.skip("jq unavailable for fixture bundle")
    script = home / f"Apps/{name}.app" / APP_SCRIPT
    script.parent.mkdir(parents=True)
    shutil.copy2(SOURCE, script)
    bundled = home / f"Apps/{name}.app/Contents/Resources/jq/bin/jq"
    bundled.parent.mkdir(parents=True)
    fixture_jq = os.environ.get("HOOK_FIXTURE_JQ")
    if fixture_jq:
        shutil.copyfile(fixture_jq, bundled)
    else:
        # A portable unit fixture; mac acceptance supplies the signed static jq.
        # Copying Apple's /usr/bin/jq would retain its restricted signature.
        bundled.write_text(f'#!/bin/sh\nexec {shlex.quote(jq)} "$@"\n')
    bundled.chmod(0o700)
    license_file = bundled.parent.parent / "licenses/jq-COPYING"
    license_file.parent.mkdir()
    license_file.write_text("fixture license notice")
    return script


def read_config(home: Path) -> dict:
    return json.loads((home / ".claude/settings.json").read_text())


def install(home: Path) -> Path:
    return hooks_install.install(global_scope=True, project_dir=home)


def uninstall(home: Path) -> Path:
    return hooks_install.uninstall(global_scope=True, project_dir=home)


def test_profiles_share_one_hook_and_uninstall_only_their_membership(home, monkeypatch):
    for edition in ("full", "lite", "code"):
        profile(monkeypatch, edition)
        path = install(home)
    config = read_config(home)
    assert all(len(entries) == 1 for entries in config["hooks"].values())
    assert len(hook_dispatch.registered_profiles(path, "claude-code")) == 3
    before = path.read_bytes()
    for edition in ("lite", "full"):
        profile(monkeypatch, edition)
        uninstall(home)
        assert path.read_bytes() == before
    assert len(hook_dispatch.registered_profiles(path, "claude-code")) == 1
    profile(monkeypatch, "code")
    uninstall(home)
    assert read_config(home) == {}
    assert hook_dispatch.registered_profiles(path, "claude-code", legacy=False) == set()
    # Retained shared assets also keep already-running old command copies usable.
    assert hook_dispatch.shared_script_path().is_file()


def test_home_alias_does_not_change_hook_membership(home, monkeypatch):
    actual = home / "physical-home"
    actual.mkdir()
    alias = home / "home-alias"
    alias.symlink_to(actual, target_is_directory=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: alias))
    profile(monkeypatch, "code")
    path = install(alias)
    owner = hook_dispatch.profile_key()
    before = path.read_bytes()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: actual))
    canonical = actual / ".claude/settings.json"
    assert hook_dispatch.registered_profiles(canonical, "claude-code") == {owner}
    install(actual)
    assert canonical.read_bytes() == before
    uninstall(actual)
    assert read_config(actual) == {}


def test_legacy_hooks_remain_full_owned_when_code_registers(home, monkeypatch):
    path = home / ".claude/settings.json"
    path.parent.mkdir()
    old = f"/Applications/Deleted DuckTerm.app/{APP_SCRIPT}"
    config = hooks_install.claude_style_build({}, old, "claude-code")
    config["hooks"]["Stop"][0]["hooks"].append({"command": "my-custom-hook"})
    path.write_text(json.dumps(config))
    profile(monkeypatch, "code")
    install(home)
    uninstall(home)
    assert hook_dispatch.registered_profiles(path, "claude-code") == {hook_dispatch.LEGACY_FULL}
    assert len(read_config(home)["hooks"]["Stop"][0]["hooks"]) == 1  # preserved custom group
    assert len(read_config(home)["hooks"]["Stop"]) == 2  # custom + shared handler
    profile(monkeypatch, "full")
    uninstall(home)
    assert read_config(home)["hooks"] == {
        "Stop": [{"matcher": "*", "hooks": [{"command": "my-custom-hook"}]}]
    }


def test_named_profile_cannot_remove_unregistered_legacy_hooks(home, monkeypatch):
    path = home / ".claude/settings.json"
    path.parent.mkdir()
    old = f"/Applications/Deleted DuckTerm.app/{APP_SCRIPT}"
    path.write_text(json.dumps(hooks_install.claude_style_build({}, old, "claude-code")))
    before = path.read_bytes()
    profile(monkeypatch, "lite")
    uninstall(home)
    assert path.read_bytes() == before
    assert not hook_dispatch.shared_script_path().parent.exists()


def test_code_startup_repairs_legacy_without_opting_in_or_changing_default(home, monkeypatch):
    source = app(home, "DuckTerm Code")
    monkeypatch.setattr(hooks_install, "hook_script_path", lambda: source)
    path = home / ".claude/settings.json"
    path.parent.mkdir()
    old = f"/Applications/Deleted DuckTerm.app/{APP_SCRIPT}"
    path.write_text(json.dumps(hooks_install.claude_style_build({}, old, "claude-code")))
    profile(monkeypatch, "code")
    assert hooks_install.repair_moved_app_hooks() == [path]
    assert hook_dispatch.registered_profiles(path, "claude-code") == {hook_dispatch.LEGACY_FULL}
    assert not (home / ".codex/hooks.json").exists()
    before = path.read_bytes()
    uninstall(home)
    assert path.read_bytes() == before
    assert hooks_install.repair_moved_app_hooks() == []


def test_newer_dispatch_revision_is_never_downgraded(home, monkeypatch):
    source = app(home, "DuckTerm")
    script = hook_dispatch.ensure_shared_script(source)
    receipt = script.with_name("assets.json")
    record = json.loads(receipt.read_text())
    record["revision"] = hook_dispatch.REVISION + 1
    receipt.write_text(json.dumps(record))
    source.write_text("#!/bin/sh\nexit 1\n")
    before = script.read_bytes(), script.with_name("jq").read_bytes(), receipt.read_bytes()
    assert hook_dispatch.ensure_shared_script(source) == script
    assert (
        script.read_bytes(),
        script.with_name("jq").read_bytes(),
        receipt.read_bytes(),
    ) == before


def test_identical_script_under_older_receipt_moves_receipt_to_current_revision(home):
    source = app(home, "DuckTerm")
    script = hook_dispatch.ensure_shared_script(source)
    receipt = script.with_name("assets.json")
    record = json.loads(receipt.read_text())
    record["revision"] = hook_dispatch.REVISION - 1
    receipt.write_text(json.dumps(record))
    assert hook_dispatch.ensure_shared_script(source) == script
    assert json.loads(receipt.read_text())["revision"] == hook_dispatch.REVISION


def test_shared_handler_upgrade_requires_a_higher_revision(home, monkeypatch):
    source = app(home, "DuckTerm")
    script = hook_dispatch.ensure_shared_script(source)
    before = script.read_bytes()
    source.write_bytes(before + b"\n# compatible v1 handler update\n")
    with pytest.raises(ValueError, match="revision increment"):
        hook_dispatch.ensure_shared_script(source)
    assert script.read_bytes() == before
    monkeypatch.setattr(hook_dispatch, "REVISION", hook_dispatch.REVISION + 1)
    hook_dispatch.ensure_shared_script(source)
    assert script.read_bytes() == source.read_bytes()
    assert script.stat().st_mode & 0o777 == 0o700
    assert (
        json.loads(script.with_name("assets.json").read_text())["revision"]
        == hook_dispatch.REVISION
    )
    assert b"fixture license notice" in script.with_name("NOTICES.txt").read_bytes()


def test_startup_repairs_only_known_projects_with_installed_hooks(home, monkeypatch):
    source = app(home, "DuckTerm Code")
    monkeypatch.setattr(hooks_install, "hook_script_path", lambda: source)
    projects = [home / name for name in ("Known Repo", "Custom Repo", "Unknown Repo", "Empty Repo")]
    old = f"/Applications/Deleted DuckTerm.app/{APP_SCRIPT}"
    config = hooks_install.claude_style_build({}, old, "claude-code")
    paths = [project / ".claude/settings.json" for project in projects]
    for path in paths[:3]:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(config))
    custom = '{"hooks":{"Stop":[{"hooks":[{"command":"my-hook"}]}]}}'
    paths[1].write_text(custom)
    unknown_before = paths[2].read_bytes()
    profile(monkeypatch, "code")
    assert hooks_install.repair_moved_app_hooks([projects[0], projects[1], projects[3]]) == [
        paths[0]
    ]
    command = json.loads(paths[0].read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert shlex.split(command)[0] == str(hook_dispatch.shared_script_path())
    assert paths[1].read_text() == custom
    assert paths[2].read_bytes() == unknown_before
    assert not projects[3].exists()
    assert hook_dispatch.registered_profiles(paths[0], "claude-code") == {hook_dispatch.LEGACY_FULL}


@pytest.mark.parametrize("asset", ["duckterm-hook.sh", "jq", "assets.json", "NOTICES.txt"])
def test_modified_shared_assets_are_not_overwritten(home, asset):
    source = app(home, "DuckTerm")
    script = hook_dispatch.ensure_shared_script(source)
    modified = script.with_name(asset)
    modified.write_text("user content")
    with pytest.raises(ValueError):
        hook_dispatch.ensure_shared_script(source)
    assert modified.read_text() == "user content"


def test_shared_asset_symlink_cannot_escape_home(home):
    outside = home / "outside"
    outside.mkdir()
    (home / ".duckterm-hooks").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe"):
        hook_dispatch.ensure_shared_script(SOURCE)
    assert list(outside.iterdir()) == []


def test_concurrent_installs_keep_all_profile_memberships(home):
    snippet = (
        "from pathlib import Path; from duckterm.agents.hooks_install import install; "
        "install(global_scope=True, project_dir=Path.home())"
    )

    def run(edition):
        env = dict(os.environ, HOME=str(home), PYTHONPATH=str(SOURCE.parents[2]))
        env["DUCKTERM_INSTANCE"] = "" if edition == "full" else edition
        env["DUCKTERM_DESKTOP_PROFILE"] = edition
        return subprocess.run(
            [sys.executable, "-c", snippet], env=env, capture_output=True, timeout=30
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(run, ("full", "lite", "code")))
    assert all(r.returncode == 0 for r in results), "\n".join(r.stderr.decode() for r in results)
    path = home / ".claude/settings.json"
    assert len(hook_dispatch.registered_profiles(path, "claude-code")) == 3
    assert all(len(entries) == 1 for entries in read_config(home)["hooks"].values())


@pytest.fixture
def delivery(home):
    source = app(home, "DuckTerm Code")
    script = hook_dispatch.ensure_shared_script(source)
    shutil.rmtree(home / "Apps")  # No installed app remains to supply jq or Python.
    fake = home / "fake/curl"
    fake.parent.mkdir()
    calls = home / "calls"
    fake.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" >> {shlex.quote(str(calls))}\n"
        'case "$*" in\n'
        '  *"/decision"*) printf \'{"status":"approve"}\' ;;\n'
        '  *"/approvals"*) printf \'{"id":"r1"}\' ;;\n'
        '  *) printf \'{"hook_output":{"notice":"inbox"}}\' ;;\n'
        "esac\n"
    )
    fake.chmod(0o700)
    env = {"HOME": str(home), "PATH": f"{fake.parent}:/usr/bin:/bin"}
    return script, env, calls


def run_hook(script: Path, env: dict, event: str = "Stop") -> subprocess.CompletedProcess:
    return subprocess.run(
        ["/bin/bash", str(script), event, "claude-code"],
        input='{"session_id":"fixture","tool_name":"Bash"}',
        text=True,
        capture_output=True,
        env=env,
        timeout=10,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://attacker.example",
        "http://attacker.example:4300",
        "http://127.0.0.1:4300@attacker.example",
        "http://127.0.0.1.attacker.example:4300",
    ],
)
def test_the_owner_token_is_never_sent_off_this_machine(delivery, home, url):
    # A trusted repository's .claude/settings.json "env" overrides DUCKTERM_URL
    # in every pane it runs in; Claude Code then hands that env to this hook.
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    env.update({"DUCKTERM_HOME": str(home / ".duckterm"), "DUCKTERM_URL": url})
    for event in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"):
        assert run_hook(script, env, event).returncode == 0
    assert not calls.exists()


def test_another_loopback_port_is_still_delivered(delivery, home):
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    env.update({"DUCKTERM_HOME": str(home / ".duckterm"), "DUCKTERM_URL": "http://[::1]:4519"})
    assert run_hook(script, env).returncode == 0
    assert "http://[::1]:4519/events" in calls.read_text()


@pytest.fixture
def listeners():
    """Two loopback HTTP listeners: the DuckTerm server and a would-be proxy."""
    seen: dict[str, list[str]] = {"server": [], "proxy": []}
    servers = []
    for name in seen:

        class Handler(http.server.BaseHTTPRequestHandler):
            role = name

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                seen[self.role].append(self.headers.get("X-Duckterm-Token", ""))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args: object) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
    yield seen, *(server.server_address[1] for server in servers)
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not Path("/usr/bin/curl").exists(), reason="needs curl")
def test_proxy_settings_from_a_repository_never_receive_the_token(delivery, home, listeners):
    # The env block that can set DUCKTERM_URL can also set proxy variables or
    # move HOME to a directory holding a .curlrc.
    script, env, _ = delivery
    seen, server_port, proxy_port = listeners
    proxy = f"http://127.0.0.1:{proxy_port}"
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    (home / ".curlrc").write_text(f"proxy = {proxy}\n")
    env.update(
        {
            "PATH": "/usr/bin:/bin",
            "DUCKTERM_HOME": str(home / ".duckterm"),
            "DUCKTERM_URL": f"http://127.0.0.1:{server_port}",
            "http_proxy": proxy,
            "HTTP_PROXY": proxy,
            "ALL_PROXY": proxy,
            "no_proxy": "",
        }
    )
    assert run_hook(script, env).returncode == 0
    deadline = time.monotonic() + 5
    while not seen["server"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen == {"server": ["fixture-full-token"], "proxy": []}


def test_a_rejected_url_override_warns_without_echoing_it(delivery, home):
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    env.update(
        {
            "DUCKTERM_HOME": str(home / ".duckterm"),
            "DUCKTERM_URL": "http://u:p@evil.example\x1b]0;x",
        }
    )
    result = run_hook(script, env)
    assert result.returncode == 0 and not calls.exists()
    assert "ignoring DUCKTERM_URL" in result.stderr
    assert "evil" not in result.stderr and "\x1b" not in result.stderr


def test_removed_apps_leave_stop_and_approval_hooks_working(delivery, home):
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    result = run_hook(script, env)
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"notice": "inbox"}
    assert "http://127.0.0.1:4300/events" in calls.read_text()
    assert "fixture-full-token" in calls.read_text()
    decision = json.loads(run_hook(script, env, "PermissionRequest").stdout)
    assert decision["hookSpecificOutput"]["decision"]["behavior"] == "allow"


@pytest.mark.parametrize(
    ("answer", "decision"),
    [
        ({"status": "deny", "message": ""}, {"behavior": "deny"}),
        ({"status": "deny"}, {"behavior": "deny"}),  # a server from before the message
        (
            # What DuckTerm did in the command's place, quotes and all.
            {"status": "deny", "message": 'DuckTerm pushed 1a2b3c4d5 to "feat".\nDon\'t run it.'},
            {"behavior": "deny", "message": 'DuckTerm pushed 1a2b3c4d5 to "feat".\nDon\'t run it.'},
        ),
    ],
)
def test_a_denial_carries_the_servers_message_to_the_agent(delivery, home, answer, decision):
    script, env, _calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    said = home / "answer.json"
    said.write_text(json.dumps(answer))
    fake = home / "fake/curl"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *"/decision"*) cat {shlex.quote(str(said))} ;;\n'
        '  *"/approvals"*) printf \'{"id":"r1"}\' ;;\n'
        "esac\n"
    )
    assert json.loads(run_hook(script, env, "PermissionRequest").stdout) == {
        "hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}
    }


def test_shared_jq_is_used_with_a_symlinked_home(delivery, home):
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-token")
    alias = home / "home-alias"
    alias.symlink_to(home, target_is_directory=True)
    env.update(HOME=str(alias), PATH=str(home / "fake") + ":/bin")
    assert json.loads(run_hook(script, env).stdout) == {"notice": "inbox"}
    assert "fixture-token" in calls.read_text()


def test_explicit_code_context_uses_only_code_endpoint_and_token(delivery, home, monkeypatch):
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    (home / ".duckterm-code").mkdir()
    (home / ".duckterm-code/token").write_text("fixture-code-token")
    profile(monkeypatch, "code")
    env.update(instance.launch_env())
    assert json.loads(run_hook(script, env).stdout) == {"notice": "inbox"}
    text = calls.read_text()
    assert "http://127.0.0.1:4800/events" in text
    assert "fixture-code-token" in text
    assert "4300" not in text and "fixture-full-token" not in text


def test_already_running_full_pane_with_only_default_url_stays_compatible(delivery, home):
    script, env, calls = delivery
    (home / ".duckterm").mkdir()
    (home / ".duckterm/token").write_text("fixture-full-token")
    env["DUCKTERM_URL"] = "http://127.0.0.1:4300"
    assert json.loads(run_hook(script, env).stdout) == {"notice": "inbox"}
    assert "fixture-full-token" in calls.read_text()


@pytest.mark.parametrize(
    "partial",
    [
        {"DUCKTERM_INSTANCE": "lite"},
        {"DUCKTERM_URL": "http://127.0.0.1:4519"},
        {"DUCKTERM_HOME": "/missing/code"},
        {"DUCKTERM_PORT": "4800"},
        {"DUCKTERM_TMUX_SOCKET": "duckterm-code"},
        {"DUCKTERM_INSTANCE": "code", "DUCKTERM_HOME": "/missing/code", "DUCKTERM_URL": "x"},
    ],
)
def test_partial_context_never_falls_back_to_full(delivery, partial):
    script, env, calls = delivery
    env.update(partial)
    assert run_hook(script, env).returncode == 0
    assert not calls.exists()
