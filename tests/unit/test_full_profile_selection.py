"""A selectable edition changes capabilities, never installation ownership."""

import io
import json
import os

import pytest

from duckterm import cli, editions
from duckterm.helpers import instance


@pytest.fixture
def full_home(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.startswith("DUCKTERM_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DUCKTERM_DESKTOP_PROFILE", "full")
    home = tmp_path / ".duckterm"
    home.mkdir()
    return home


@pytest.mark.parametrize(
    "saved", [None, '{"id":"code"}', '{"id":"lite"}', "{", "null", "[]", '{"id":"unknown"}']
)
def test_full_profile_defaults_safely_without_rewriting_selection(full_home, saved):
    if saved is not None:
        (full_home / "edition.json").write_text(saved)
    assert editions.configured() is editions.CODE
    if saved is None:
        assert not list(full_home.iterdir())
    else:
        assert (full_home / "edition.json").read_text() == saved


def test_existing_full_keeps_capabilities_and_explicit_selection_wins(full_home, monkeypatch):
    (full_home / "edition.json").write_text('{"id":"full"}')
    assert editions.configured() is editions.FULL
    monkeypatch.setenv("DUCKTERM_EDITION", "code")
    assert editions.configured() is editions.CODE
    assert editions.configured(prefer_saved=True) is editions.FULL
    assert (full_home / "edition.json").read_text() == '{"id":"full"}'


@pytest.mark.parametrize("selected", ["lite", "unknown", ""])
def test_full_profile_rejects_invalid_explicit_selection(full_home, monkeypatch, selected):
    monkeypatch.setenv("DUCKTERM_EDITION", selected)
    with pytest.raises(ValueError):
        editions.configured()
    assert not list(full_home.iterdir())


@pytest.mark.parametrize(
    "field,value",
    [
        ("DUCKTERM_HOME", "/tmp/foreign"),
        ("DUCKTERM_TMUX_SOCKET", "other"),
        ("DUCKTERM_PORT", "4567"),
        ("DUCKTERM_INSTANCE", "code"),
        ("DUCKTERM_URL", "http://127.0.0.1:4567"),
    ],
)
@pytest.mark.parametrize("selected", ["code", "full"])
def test_selected_edition_never_relaxes_profile_facets(
    full_home, monkeypatch, field, value, selected
):
    monkeypatch.setenv("DUCKTERM_EDITION", selected)
    monkeypatch.setenv(field, value)
    with pytest.raises(ValueError):
        editions.configured()


@pytest.mark.parametrize("edition", ["lite", "code", "full"])
@pytest.mark.parametrize("test", [False, True])
def test_legacy_and_test_profiles_remain_fixed(full_home, monkeypatch, edition, test):
    profile = instance.desktop_profile(edition, test=test)
    if profile["profile_id"] == "full":
        return
    monkeypatch.setenv("DUCKTERM_DESKTOP_PROFILE", profile["profile_id"])
    monkeypatch.setenv("DUCKTERM_INSTANCE", profile["instance_id"] or "")
    home = instance.home()
    home.mkdir(exist_ok=True)
    (home / "edition.json").write_text('{"id":"full"}')
    assert editions.configured() is editions.PRESETS[edition]
    monkeypatch.setenv("DUCKTERM_EDITION", "code" if edition == "full" else "full")
    with pytest.raises(ValueError):
        editions.configured()


def test_restart_accepts_selected_code_only_with_exact_identity(full_home, monkeypatch):
    (full_home / "token").write_text("isolated-test-token")
    identity = instance.description()
    payload = {"id": "code", "instance": identity}
    monkeypatch.setattr(instance, "open_local", lambda *a, **kw: io.StringIO(json.dumps(payload)))
    assert cli._restart_identity_matches("127.0.0.1", 4300)
    for key, value in [
        ("profile_id", "code"),
        ("instance_id", "code"),
        ("home", "/tmp/foreign"),
        ("tmux_socket", "other"),
        ("port", 4567),
        ("identity_version", 2),
    ]:
        payload["instance"] = {**identity, key: value}
        assert not cli._restart_identity_matches("127.0.0.1", 4300)
    payload["instance"] = identity
    for value in ["lite", "other", None, [], {}]:
        payload["id"] = value
        assert not cli._restart_identity_matches("127.0.0.1", 4300)


def test_app_local_cli_does_not_overwrite_saved_selection(full_home, monkeypatch):
    from duckterm.helpers.desktop_cli import apply_app_profile

    monkeypatch.delenv("DUCKTERM_DESKTOP_PROFILE")
    monkeypatch.setenv("DUCKTERM_APP_PROFILE", "full")
    (full_home / "edition.json").write_text('{"id":"code"}')
    # Track keys written directly by apply_app_profile so fixture cleanup restores them.
    keys = [
        "DUCKTERM_DESKTOP_PROFILE",
        "DUCKTERM_INSTANCE",
        "DUCKTERM_HOME",
        "DUCKTERM_TMUX_SOCKET",
        "DUCKTERM_PORT",
        "DUCKTERM_URL",
    ]
    for key in keys:
        monkeypatch.setenv(key, "")
        monkeypatch.delenv(key)
    apply_app_profile()
    assert "DUCKTERM_EDITION" not in os.environ
    assert editions.configured() is editions.CODE
    assert instance.description()["profile_id"] == "full"
