"""Development flags: off in every edition, on per instance through flags.json,
and every flag has a row in docs/feature-flags.md. None is under development
since 0.4.247, so the mechanism tests use a stand-in flag."""

import json
from pathlib import Path

import pytest

from duckterm import editions

DOC = Path(__file__).resolve().parents[2] / "docs" / "feature-flags.md"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    monkeypatch.delenv("DUCKTERM_EDITION", raising=False)
    return tmp_path


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(editions, "DEVELOPMENT", frozenset({"probe_flag"}))
    return "probe_flag"


def test_flags_are_off_in_every_edition():
    for edition in (editions.LITE, editions.CODE, editions.FULL):
        assert not edition.features & editions.DEVELOPMENT


def test_every_feature_is_on_in_its_edition():
    assert set(editions.DEVELOPMENT) == {"delegation"}  # in security review (#681)
    shipped = {
        "skill_kits",
        "background_rule_suggestions",
        "autopilot",
        "idle_stopping",
        "ducky_remote",
        "paid_plans",
    }
    for edition in (editions.LITE, editions.CODE, editions.FULL):
        assert shipped <= edition.features
    assert editions.FULL.includes("standing_orders")
    assert not editions.CODE.includes("standing_orders")


def test_flags_file_adds_to_the_edition_and_a_retired_name_is_ignored(home, monkeypatch, probe):
    (home / "flags.json").write_text(json.dumps({"enabled": [probe, "shipped_long_ago"]}))
    edition = editions.configured()
    assert edition.name == "full"
    assert edition.features == editions.FULL.features | {probe}
    monkeypatch.setenv("DUCKTERM_EDITION", "lite")
    assert editions.configured().features == editions.LITE.features | {probe}


def test_an_empty_or_irrelevant_flags_file_keeps_the_preset_itself(home):
    (home / "flags.json").write_text(json.dumps({"enabled": ["shipped_long_ago"]}))
    assert editions.configured() is editions.FULL


@pytest.mark.parametrize("value", ["{", "[]", '{"enabled": "skill_kits"}', '{"enabled": [1]}'])
def test_malformed_flags_fail_startup_like_a_bad_edition(home, probe, value):
    (home / "flags.json").write_text(value)
    with pytest.raises(ValueError, match="feature flags"):
        editions.configured()


def test_kit_routes_belong_to_the_skill_kits_flag():
    for method, url in (
        ("GET", "/harnesses"),
        ("POST", "/harnesses/register"),
        ("GET", "/harnesses/uv-suite/contents"),
        ("DELETE", "/harnesses/uv-suite"),
        ("POST", "/kits/overview"),
        ("POST", "/kits/plan"),
        ("POST", "/kits/install"),
        ("POST", "/kits/run"),
        ("POST", "/kits/gate"),
        ("POST", "/api/v1/session/kits/run"),
        ("GET", "/api/v1/session/kits/runs"),
    ):
        assert editions.request_features(method, url) == ("skill_kits",), url
    assert "skill_kits" not in editions.request_features("GET", "/sessions")


def test_home_layout_belongs_to_the_home_flag():
    assert editions.request_features("GET", "/layouts/home") == ("home",)
    assert editions.request_features("PUT", "/layouts/home") == ("home",)
    assert editions.request_features("PUT", "/layouts/%68ome") == ("home",)
    assert editions.request_features("GET", "/layouts/oracle") == ()


def test_every_flag_has_a_row_in_the_feature_flags_doc():
    text = DOC.read_text()
    for flag in editions.DEVELOPMENT:
        assert f"| `{flag}` |" in text, f"{flag} needs a row in {DOC.name}"


def test_background_rule_capture_has_its_own_feature():
    assert editions.request_features("POST", "/agents-md/suggest") == ("rule_suggestions",)


def test_idle_stopping_routes_belong_to_their_feature():
    for method, suffix in [("GET", ""), ("POST", ""), ("POST", "/resume")]:
        assert editions.request_features(method, "/sessions/a/idle-stop" + suffix) == (
            "idle_stopping",
        )
