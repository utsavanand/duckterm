"""Startup and standalone commands agree without modifying the session database."""

import json

import pytest

from duckterm import cli, editions
from duckterm.persistence.history import HistoryStore


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    monkeypatch.delenv("DUCKTERM_EDITION", raising=False)
    return tmp_path


def test_existing_install_defaults_to_full_without_writing(home):
    assert editions.configured() is editions.FULL
    assert list(home.iterdir()) == []


def test_successful_selection_is_instance_local_and_environment_wins(home, monkeypatch):
    editions.remember(editions.LITE)
    assert editions.configured() is editions.LITE
    assert json.loads((home / "edition.json").read_text()) == {"id": "lite"}
    monkeypatch.setenv("DUCKTERM_EDITION", "code")
    assert editions.configured() is editions.CODE
    assert json.loads((home / "edition.json").read_text()) == {"id": "lite"}
    monkeypatch.delenv("DUCKTERM_EDITION")
    monkeypatch.setenv("DUCKTERM_HOME", str(home / "another-instance"))
    assert editions.configured() is editions.FULL


@pytest.mark.parametrize("value", ["", "invalid", "FULL"])
def test_invalid_environment_is_rejected_before_database_or_restart(home, monkeypatch, value):
    monkeypatch.setenv("DUCKTERM_EDITION", value)
    with pytest.raises(ValueError, match="edition"):
        HistoryStore(home / "state.sqlite")
    assert not (home / "state.sqlite").exists()
    monkeypatch.setattr(
        cli, "_duckterm_responds", lambda *args: pytest.fail("restart probed before validating")
    )
    with pytest.raises(ValueError, match="edition"):
        cli._restart("127.0.0.1", 4300)
    assert cli.main(["restart"]) == 1


@pytest.mark.parametrize("value", ['{"id":"unknown"}', "null", "[]", "{", '{"id":false}'])
def test_invalid_saved_selection_never_falls_back_to_full(home, value):
    (home / "edition.json").write_text(value)
    with pytest.raises(ValueError):
        editions.configured()


@pytest.mark.parametrize(
    "command",
    [
        ["voice", "install"],
        ["connector-run", "github"],
        ["connector-serve"],
        ["connector-service"],
        ["connector-attach", "--config", "missing"],
        ["connector-admin", "github"],
    ],
)
def test_removed_cli_capabilities_block_before_optional_handler(home, monkeypatch, capsys, command):
    editions.remember(editions.LITE)
    monkeypatch.setitem(
        editions.PRESETS,
        "lite",
        editions.EditionConfig("lite", editions.LITE.features - {"connectors"}),
    )
    monkeypatch.setattr(cli, "_voice", lambda *args: pytest.fail("voice ran"))
    assert cli.main(command) == 1
    assert "unavailable in DuckTeams" in capsys.readouterr().err
    assert list(home.iterdir()) == [home / "edition.json"]


def test_cli_edition_option_is_startup_only(home, monkeypatch):
    editions.remember(editions.FULL)
    received = []
    monkeypatch.setattr(
        cli, "_serve", lambda *args, **kwargs: received.append(editions.configured()) or 0
    )
    # Restore the environment after the CLI's intentional process-wide selection.
    monkeypatch.setenv("DUCKTERM_EDITION", "full")
    assert cli.main(["serve", "--edition", "lite"]) == 0
    assert received == [editions.LITE]
    # Configuration is published only when a real server successfully listens.
    assert json.loads((home / "edition.json").read_text()) == {"id": "full"}


@pytest.mark.parametrize("saved", [editions.LITE, editions.CODE, editions.FULL])
@pytest.mark.parametrize("requested", [None, "lite", "code", "full"])
def test_restart_keeps_saved_edition_despite_old_terminal_environment(
    home, monkeypatch, saved, requested
):
    editions.remember(saved)
    monkeypatch.setenv("DUCKTERM_EDITION", "code" if saved is editions.LITE else "lite")
    monkeypatch.setattr(cli, "_duckterm_responds", lambda *args: False)
    selected = []
    monkeypatch.setattr(
        cli, "_serve", lambda *args, **kwargs: selected.append(editions.configured()) or 0
    )
    args = ["restart"] + (["--edition", requested] if requested else [])
    assert cli.main(args) == 0
    assert selected == [editions.PRESETS[requested] if requested else saved]
    # The mocked server has not bound, so restart has not published a new edition.
    assert json.loads((home / "edition.json").read_text()) == {"id": saved.name}


def test_restart_rejects_bad_saved_edition_before_stopping_server(home, monkeypatch):
    (home / "edition.json").write_text('{"id":"unknown"}')
    monkeypatch.setenv("DUCKTERM_EDITION", "full")
    monkeypatch.setattr(cli, "_duckterm_responds", lambda *args: pytest.fail("server touched"))
    assert cli.main(["restart"]) == 1
    assert not (home / "state.sqlite").exists()


@pytest.mark.parametrize("saved, inherited", [(editions.LITE, "full"), (editions.CODE, "full")])
def test_old_full_terminal_cannot_run_voice_after_switching_edition(
    home, monkeypatch, saved, inherited
):
    editions.remember(saved)
    monkeypatch.setenv("DUCKTERM_EDITION", inherited)
    monkeypatch.setattr(cli, "_voice", lambda *args: pytest.fail("excluded voice ran"))
    assert cli.main(["voice", "install"]) == 1


def test_checkpoint_uses_saved_lite_despite_inherited_full(home, monkeypatch):
    editions.remember(editions.LITE)
    monkeypatch.setenv("DUCKTERM_EDITION", "full")
    observed = []
    monkeypatch.setattr(cli, "_snapshot", lambda: observed.append(editions.configured()) or 0)
    assert cli.main(["snapshot"]) == 0
    assert observed == [editions.LITE]
    assert json.loads((home / "edition.json").read_text()) == {"id": "lite"}


def test_checkpoint_cli_respects_explicit_capability_removal(home, monkeypatch):
    editions.remember(editions.LITE)
    monkeypatch.setenv("DUCKTERM_EDITION", "full")
    disabled = editions.EditionConfig("lite", editions.LITE.features - {"checkpoints"})
    monkeypatch.setitem(editions.PRESETS, "lite", disabled)
    monkeypatch.setattr(cli, "_snapshot", lambda *args: pytest.fail("excluded checkpoint ran"))
    assert cli.main(["snapshot"]) == 1


def test_old_lite_terminal_uses_current_full_edition_in_standalone_handler(home, monkeypatch):
    editions.remember(editions.FULL)
    monkeypatch.setenv("DUCKTERM_EDITION", "lite")
    observed = []
    monkeypatch.setattr(cli, "_voice", lambda *args: observed.append(editions.configured()) or 0)
    assert cli.main(["voice", "status"]) == 0
    assert observed == [editions.FULL]
