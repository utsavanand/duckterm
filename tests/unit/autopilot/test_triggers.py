"""Flows declare their triggers; putting one on autopilot saves which are on;
the GitHub issues trigger decides which issues start a run."""

import base64
import json
import os
import threading
import urllib.parse
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from duckterm.autopilot import catalog, github_ci, github_watch, runs, store

FLOW = "autopilot/issue-to-merge"


def test_built_in_flow_lists_the_triggers_it_declares() -> None:
    flow = catalog.find(FLOW)
    assert flow.triggers == {
        "github-issue": "issue",
        "jira-issue": "issue",
        "slack-message": "issue",
    }
    assert catalog.find("autopilot/fix-failing-ci").triggers == {"github-ci": "failure"}


def _kit(tmp_path: Path, flow: dict[str, Any], kind: str = "automation") -> Path:
    kit = tmp_path / "kits" / "k"
    (kit / "flows").mkdir(parents=True)
    (kit / "skill-kit.toml").write_text(
        'manifest_version = 1\nname = "k"\ndescription = "d"\nversion = "1"\n'
        f'[[components]]\nkind = "{kind}"\npath = "flows/f.json"\n'
    )
    (kit / "flows" / "f.json").write_text(json.dumps({"name": "f", "steps": [], **flow}))
    return tmp_path / "kits"


@pytest.mark.parametrize(
    ("flow", "error"),
    [
        ({"triggers": [{"type": "email"}]}, "trigger type DuckTerm doesn't know"),
        (
            {"inputs": {}, "triggers": [{"type": "github-issue", "input": "issue"}]},
            "doesn't declare",
        ),
    ],
)
def test_bad_trigger_declarations_are_refused(
    tmp_path: Path, flow: dict[str, Any], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        catalog.flows(_kit(tmp_path, flow))


def test_only_automations_reach_autopilot_and_a_flow_runs_only_by_hand(tmp_path: Path) -> None:
    triggers = {"triggers": [{"type": "github-issue"}]}
    assert catalog.flows(_kit(tmp_path, triggers, kind="flow")) == []


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path))
    return tmp_path


def _added_kit(home: Path, name: str = "mine") -> Path:
    """A MetaHarness the owner added, with one automation, reviewed and enabled."""
    from duckterm.kits import api as kits_api
    from duckterm.kits import plan as kit_plan

    root = home / "added" / name
    (root / "automations").mkdir(parents=True)
    (root / "flock.toml").write_text(
        f'manifest_version = 1\nname = "{name}"\ndescription = "d"\nversion = "1.0.0"\n'
        '[[components]]\nkind = "automation"\npath = "automations/triage.json"\n'
    )
    triage = {"name": "triage", "inputs": {"issue": {}}, "steps": [{"id": "w", "wait": 1}]}
    triage["triggers"] = [{"type": "github-issue", "input": "issue"}]
    (root / "automations" / "triage.json").write_text(json.dumps(triage))
    kits_api._save_policies({name: {"scope": "all", "digest": kit_plan.kit_digest(root)}})
    return root


def test_automations_come_from_every_added_metaharness_as_reviewed(home: Path) -> None:
    root = _added_kit(home)
    broken = home / "added" / "broken"
    broken.mkdir()
    (broken / "flock.toml").write_text("not toml [")
    catalog.set_added(
        [
            {"name": "mine", "path": str(root)},
            {"name": "broken", "path": str(broken)},  # hides only itself
            {"name": "suite", "path": str(home)},  # a suite: no manifest
            {"name": "autopilot", "path": str(root)},  # the bundled name stays bundled
        ]
    )
    try:
        found = {f.id: f for f in catalog.flows()}
        assert found["mine/triage"].public()["source"] == "added"
        assert found["mine/triage"].reviewed and found["autopilot/issue-to-merge"].reviewed
        assert sorted(found) == [
            "autopilot/fix-failing-ci",
            "autopilot/issue-to-merge",
            "mine/triage",
        ]
        entry = store.create(_body(flow="mine/triage"))
        assert entry["flow"] == "mine/triage"
        # an edit after review: shown, but it can't be set up or run until reviewed again
        (root / "automations" / "triage.json").write_text(
            (root / "automations" / "triage.json").read_text().replace('"w"', '"x"')
        )
        assert not catalog.find("mine/triage").reviewed
        with pytest.raises(ValueError, match="changed since you reviewed it"):
            store.create(_body(flow="mine/triage"))
    finally:
        catalog.set_added([])


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        json.dumps({"triggers": [{"type": "github-issue"}], "steps": 5}),
        json.dumps({"triggers": [{"type": "github-issue"}], "steps": [5]}),
        json.dumps({"triggers": [{"type": "github-issue"}], "steps": [], "inputs": 3}),
        json.dumps({"triggers": [{"type": ["github-issue"]}]}),  # unhashable
        json.dumps({"triggers": [{"type": {"a": 1}}]}),
        "[" * 200_000 + "]" * 200_000,  # RecursionError in json.loads
        json.dumps({"description": "x" * 300 * 1024}),
        json.dumps({"triggers": [{"type": "sk-SECRET-TOKEN"}]}),
        "{not json sk-SECRET-TOKEN",
    ],
    ids=[
        "list", "steps-int", "step-int", "inputs-int", "type-list", "type-dict", "deep", "big",
        "secret-type", "secret-json",
    ],
)  # fmt: skip
def test_a_malformed_added_automation_hides_only_its_own_kit(home: Path, text: str) -> None:
    root = _added_kit(home)
    (root / "automations" / "triage.json").write_text(text)
    catalog.set_added([{"name": "mine", "path": str(root)}])
    try:
        assert catalog.find("autopilot/issue-to-merge").reviewed
        flows, errors = catalog.load()
        assert "mine/triage" not in {f.id for f in flows}
        assert list(errors) == ["mine"] and errors["mine"].startswith("triage ")
        # shown on screen: no path on this machine, nothing read from the file
        assert str(home) not in errors["mine"] and "sk-" not in errors["mine"]
    finally:
        catalog.set_added([])


def test_a_kit_whose_manifest_names_another_kit_is_skipped(home: Path) -> None:
    root = _added_kit(home)
    catalog.set_added([{"name": "other", "path": str(root)}])
    try:
        flows, errors = catalog.load()
        assert "mine/triage" not in {f.id for f in flows}
        assert errors == {"other": "its manifest names a different MetaHarness"}
    finally:
        catalog.set_added([])


def test_a_run_installs_a_checked_copy_of_an_added_kit(home: Path) -> None:
    root = _added_kit(home)
    for skipped in (".git", "__PYCACHE__"):
        (root / skipped).mkdir()
        (root / skipped / "x").write_text("x")
    (root / "outside").symlink_to(home / "secret")
    (home / "secret").write_text("not the kit's")
    os.mkfifo(root / "pipe")
    catalog.set_added([{"name": "mine", "path": str(root)}])
    try:
        flow = catalog.find("mine/triage")
        run = home / "run"
        run.mkdir()
        copy = runs._reviewed_copy(flow, run)
        assert copy == run / "kit"
        assert sorted(p.name for p in copy.iterdir()) == ["automations", "flock.toml"]
        # an edit after the check reaches neither the copy nor this run
        (root / "automations" / "triage.json").write_text("{}")
        assert catalog.reviewed_at("mine", copy)
        # an edit before the check stops the run, and leaves no copy behind
        with pytest.raises(RuntimeError, match="changed since you reviewed it"):
            runs._reviewed_copy(flow, run)
        assert not copy.exists()
        bundled = catalog.find("autopilot/issue-to-merge")
        assert runs._reviewed_copy(bundled, run) == bundled.kit_path
    finally:
        catalog.set_added([])


def test_a_kit_too_large_to_copy_stops_the_run(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _added_kit(home)
    catalog.set_added([{"name": "mine", "path": str(root)}])
    monkeypatch.setattr(runs, "MAX_KIT_BYTES", 100)
    try:
        flow = catalog.find("mine/triage")
        with pytest.raises(RuntimeError, match="larger than"):
            runs._reviewed_copy(flow, home)
        assert not (home / "kit").exists()
    finally:
        catalog.set_added([])


@pytest.mark.parametrize("kind", ["fifo", "dev-zero"])
def test_an_automation_that_never_ends_hides_its_kit_at_once(home: Path, kind: str) -> None:
    root = _added_kit(home)
    path = root / "automations" / "triage.json"
    path.unlink()
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.symlink_to("/dev/zero")
    catalog.set_added([{"name": "mine", "path": str(root)}])
    found: list[Any] = []
    # a read that blocks or never ends must fail this test, not hang it
    reader = threading.Thread(target=lambda: found.append(catalog.load()), daemon=True)
    try:
        reader.start()
        reader.join(5)
        assert found, "the catalog blocked on the file"
        flows, errors = found[0]
        assert "mine/triage" not in {f.id for f in flows} and list(errors) == ["mine"]
    finally:
        catalog.set_added([])


@pytest.mark.parametrize("rel", ["../outside/flow.json", "__PYCACHE__/flow.json", "link.json"])
def test_an_automation_the_digest_cannot_see_is_never_listed(home: Path, rel: str) -> None:
    """Release-dev MEDIUM (2026-12-23): a component at ../outside/flow.json
    loaded, listed as reviewed, and stayed reviewed after edits, because
    kit_digest covers the kit tree and nothing outside it. The loader refuses
    the path now, which hides that kit here like any other load error. The
    same for a path under __PYCACHE__ (any case; the digest leaves it out) and
    for a symlink inside the kit, which the digest skips and a repoint changes
    (second round, 2026-12-25)."""
    from duckterm.kits import api as kits_api
    from duckterm.kits import plan as kit_plan

    root = _added_kit(home)
    triage = (root / "automations" / "triage.json").read_text()
    target = root / rel  # root is home/added/mine, so ../outside sits beside it
    target.parent.mkdir(parents=True, exist_ok=True)
    if rel == "link.json":
        (root / "a.json").write_text(triage)
        target.symlink_to("a.json")
    else:
        target.write_text(triage)  # the reviewed automation, where the digest cannot see it
    (root / "flock.toml").write_text(
        'manifest_version = 1\nname = "mine"\ndescription = "d"\nversion = "1.0.0"\n'
        f'[[components]]\nkind = "automation"\npath = "{rel}"\n'
    )
    kits_api._save_policies({"mine": {"scope": "all", "digest": kit_plan.kit_digest(root)}})
    catalog.set_added([{"name": "mine", "path": str(root)}])
    try:
        assert not [f.id for f in catalog.flows() if f.kit == "mine"]
        assert catalog.find("autopilot/issue-to-merge").reviewed
    finally:
        catalog.set_added([])


def _body(**over: Any) -> dict[str, Any]:
    return {
        "flow": FLOW,
        "repo": "o/r",
        "triggers": {"github-issue": {"labels": [" bug", "autopilot", "bug"]}},
        **over,
    }


def test_saving_normalises_labels_and_names_the_autopilot(home: Path) -> None:
    entry = store.create(_body())
    assert entry["triggers"] == {"github-issue": {"labels": ["autopilot", "bug"]}}
    assert entry["name"] == "r issue-to-merge"
    assert store.load() == [entry]


def test_issues_come_from_the_code_repository_unless_another_is_given(home: Path) -> None:
    assert store.create(_body())["issue_repo"] == "o/r"
    entry = store.create(_body(issue_repo="o/reports"))
    assert (entry["repo"], entry["issue_repo"]) == ("o/r", "o/reports")
    # a record saved before issue_repo existed watches its code repository
    assert store.issue_repo({"repo": "o/r"}) == "o/r"
    with pytest.raises(ValueError, match="owner/name"):
        store.create(_body(issue_repo="not a repo"))


@pytest.mark.parametrize(
    ("over", "error"),
    [
        ({"flow": "autopilot/nope"}, "Choose an automation"),
        ({"repo": "not a repo"}, "owner/name"),
        ({"triggers": {}}, "at least one trigger"),
        ({"triggers": {"github-pr": {}}}, "cannot be started by github-pr"),
        ({"triggers": {"jira-issue": {}}}, "not available yet"),
    ],
)
def test_saving_refuses_what_the_flow_cannot_do(
    home: Path, over: dict[str, Any], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        store.create(_body(**over))
    assert store.load() == []


def test_pause_keeps_the_settings_and_delete_removes(home: Path) -> None:
    entry = store.create(_body(budget_m=9))
    paused = store.update(entry["id"], {"on": False})
    assert (paused["on"], paused["budget_m"]) == (False, 9)
    store.delete(entry["id"])
    with pytest.raises(KeyError):
        store.get(entry["id"])


class FakeGitHub:
    """Answers the four GitHub calls the watcher makes."""

    def __init__(self) -> None:
        self.issues: dict[int, dict[str, Any]] = {}
        self.labeled_by: dict[int, str] = {}
        self.writers = {"maintainer"}
        self.repos: dict[str, Any] = {
            "/repos/o/r": {"permissions": {"push": True}, "default_branch": "main"}
        }
        self.issues_hidden: set[str] = set()  # repositories whose issues the token can't read
        self.empty: set[str] = set()  # repositories with no commits

    def add(self, number: int, labels: list[str], by: str = "maintainer", pr: bool = False) -> None:
        item: dict[str, Any] = {
            "number": number,
            "title": f"t{number}",
            "labels": [{"name": n} for n in labels],
            "user": {"login": "reporter"},
        }
        if pr:
            item["pull_request"] = {}
        self.issues[number] = item
        self.labeled_by[number] = by

    def __call__(self, path: str) -> Any:
        if (
            "/issues?" in path
            and path.split("/issues?")[0].removeprefix("/repos/") in self.issues_hidden
        ):
            return None
        if path.startswith("/repos/o/reports/issues?"):
            return []
        if path.startswith("/repos/o/r/issues?"):
            wanted = path.split("labels=")[1].split("&")[0] if "labels=" in path else None
            return [
                i
                for i in self.issues.values()
                if wanted is None or wanted in [lb["name"] for lb in i["labels"]]
            ]
        if path.endswith("/events?per_page=100"):
            n = int(path.split("/")[5])
            return [
                {"event": "labeled", "label": lb, "actor": {"login": self.labeled_by[n]}}
                for lb in self.issues[n]["labels"]
            ]
        if "/branches/" in path:
            repo, branch = path.removeprefix("/repos/").split("/branches/")
            # GitHub cuts a raw "#" and rejects raw non-ASCII
            if repo in self.empty or "#" in branch or not branch.isascii():
                return None
            return {"name": urllib.parse.unquote(branch)}
        if "/contents/.github/workflows" in path:  # no workflows in these repositories
            return []
        if "/collaborators/" in path:
            login = path.split("/")[5]
            return {"permission": "write" if login in self.writers else "read"}
        if path.count("/") == 3:
            return self.repos.get(path)
        raise AssertionError(path)


def _poll(gh: FakeGitHub, tmp_path: Path, labels: list[str], limit: int = 5) -> list[int]:
    return [
        i["number"] for i in github_watch.poll(gh, "o/r", labels, tmp_path / "seen.json", limit)
    ]


def test_turning_on_never_starts_runs_for_issues_already_there(tmp_path: Path) -> None:
    gh = FakeGitHub()
    gh.add(1, ["autopilot"])
    assert _poll(gh, tmp_path, ["autopilot"]) == []
    gh.add(2, ["autopilot"])
    assert _poll(gh, tmp_path, ["autopilot"]) == [2]
    assert _poll(gh, tmp_path, ["autopilot"]) == []


def test_only_a_label_from_someone_with_write_access_starts_a_run(tmp_path: Path) -> None:
    gh = FakeGitHub()
    _poll(gh, tmp_path, ["autopilot"])
    gh.add(3, ["autopilot"], by="stranger")
    assert _poll(gh, tmp_path, ["autopilot"]) == []
    gh.labeled_by[3] = "maintainer"  # a maintainer labels it later
    assert _poll(gh, tmp_path, ["autopilot"]) == [3]


def test_any_listed_label_counts_and_pull_requests_are_skipped(tmp_path: Path) -> None:
    gh = FakeGitHub()
    _poll(gh, tmp_path, ["autopilot", "bug"])
    gh.add(4, ["bug"])
    gh.add(5, ["autopilot"])
    gh.add(6, ["bug"], pr=True)
    assert _poll(gh, tmp_path, ["autopilot", "bug"]) == [4, 5]


def test_runs_beyond_the_limit_wait_for_the_next_poll(tmp_path: Path) -> None:
    gh = FakeGitHub()
    _poll(gh, tmp_path, ["autopilot"])
    for n in (7, 8, 9):
        gh.add(n, ["autopilot"])
    assert _poll(gh, tmp_path, ["autopilot"], limit=2) == [7, 8]
    assert _poll(gh, tmp_path, ["autopilot"], limit=2) == [9]


@pytest.mark.parametrize(("answer", "runs"), [(None, [4]), ("new", [4]), ("run", [3, 4])])
def test_a_label_change_keeps_what_started_and_asks_about_what_now_matches(
    home: Path, monkeypatch: pytest.MonkeyPatch, answer: str | None, runs: list[int]
) -> None:
    from duckterm.autopilot import api

    gh = FakeGitHub()
    monkeypatch.setattr(api, "_github", lambda: gh)
    entry = store.create(_body(triggers={"github-issue": {"labels": ["autopilot"]}}))
    seen = api._seen(entry["id"])
    gh.add(1, ["autopilot"])
    github_watch.poll(gh, "o/r", ["autopilot"], seen, 5)
    gh.add(2, ["autopilot"])
    assert [i["number"] for i in github_watch.poll(gh, "o/r", ["autopilot"], seen, 5)] == [2]
    gh.add(3, ["bug"])
    edit: dict[str, Any] = {"triggers": {"github-issue": {"labels": ["autopilot", "bug"]}}}
    assert api.backlog(entry["id"], edit) == {"issues": [3]}
    api.update(entry["id"], {**edit, "backlog": answer} if answer else edit)
    gh.add(4, ["bug"])
    polled = github_watch.poll(gh, "o/r", ["autopilot", "bug"], seen, 5)
    assert [i["number"] for i in polled] == runs


def test_watching_another_issue_repository_starts_over_from_what_is_there(
    tmp_path: Path,
) -> None:
    # issue numbers from the old repository mean nothing in the new one
    gh = FakeGitHub()
    seen = tmp_path / "seen.json"
    github_watch.poll(gh, "o/r", ["autopilot"], seen, 5)
    gh.add(11, ["autopilot"])
    other = lambda path: gh(path.replace("/repos/o/reports/", "/repos/o/r/"))  # noqa: E731
    assert github_watch.poll(other, "o/reports", ["autopilot"], seen, 5) == []
    gh.add(12, ["autopilot"])
    assert [i["number"] for i in github_watch.poll(other, "o/reports", ["autopilot"], seen, 5)] == [
        12
    ]


@pytest.mark.parametrize(
    ("repos", "error"),
    [
        ({"/repos/o/r": {"permissions": {"push": False}}}, "can't push to o/r"),
        (
            {"/repos/o/r": {"permissions": {"push": True}, "default_branch": "main"}},
            "can't reach o/reports",
        ),
        (
            {
                "/repos/o/r": {"permissions": {"push": True}, "default_branch": "main"},
                "/repos/o/reports": {"permissions": {}},
            },
            "can't push to o/reports",
        ),
        ({}, "can't reach o/r"),
    ],
)
def test_a_setup_the_token_cannot_carry_out_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch, repos: dict[str, Any], error: str
) -> None:
    from duckterm.autopilot import api

    gh = FakeGitHub()
    monkeypatch.setattr(api, "_github", lambda: gh)
    gh.repos = repos
    with pytest.raises(ValueError, match=error):
        api.create(_body(issue_repo="o/reports"))
    assert store.load() == []
    gh.repos = {
        "/repos/o/r": {"permissions": {"push": True}, "default_branch": "main"},
        "/repos/o/reports": {"permissions": {"push": True}},
    }
    entry = api.create(_body(issue_repo="o/reports"))
    gh.repos = repos
    with pytest.raises(ValueError, match=error):
        api.update(entry["id"], {"repo": "o/r"})
    # pausing touches no repository, so it works without GitHub
    assert api.update(entry["id"], {"on": False})["on"] is False


@pytest.mark.parametrize("issue_repo", ["o/r", "o/reports"])
def test_a_token_that_can_push_but_not_read_issues_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch, issue_repo: str
) -> None:
    # a fine-grained token with Contents and no Issues permission
    from duckterm.autopilot import api

    gh = FakeGitHub()
    gh.repos["/repos/o/reports"] = {"permissions": {"push": True}}
    gh.issues_hidden = {issue_repo}
    monkeypatch.setattr(api, "_github", lambda: gh)
    with pytest.raises(ValueError, match=f"can't read the issues in {issue_repo}"):
        api.create(_body(issue_repo=issue_repo))
    assert store.load() == []
    gh.issues_hidden = set()
    entry = api.create(_body(issue_repo=issue_repo))
    gh.issues_hidden = {issue_repo}
    with pytest.raises(ValueError, match=f"can't read the issues in {issue_repo}"):
        api.update(entry["id"], {"repo": "o/r"})


@pytest.mark.parametrize("issue_repo", ["o/r", "o/reports"])
def test_an_empty_code_repository_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch, issue_repo: str
) -> None:
    from duckterm.autopilot import api

    gh = FakeGitHub()
    gh.repos["/repos/o/reports"] = {"permissions": {"push": True}, "default_branch": "main"}
    gh.empty = {"o/r"}
    monkeypatch.setattr(api, "_github", lambda: gh)
    with pytest.raises(ValueError, match="o/r has no commits") as refused:
        api.create(_body(issue_repo=issue_repo))
    assert ("swapped" in str(refused.value)) == (issue_repo != "o/r")
    assert store.load() == []
    gh.empty = set()
    entry = api.create(_body(issue_repo=issue_repo))
    gh.empty = {"o/r"}
    with pytest.raises(ValueError, match="o/r has no commits"):
        api.update(entry["id"], {"repo": "o/r"})
    assert store.load() == [entry]


def test_a_saved_autopilot_on_an_empty_repository_is_refused_on_turning_on_and_running(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # saved before the check existed, it failed only at clone
    from duckterm.autopilot import api

    gh = FakeGitHub()
    monkeypatch.setattr(api, "_github", lambda: gh)
    entry = api.create(_body())
    api.update(entry["id"], {"on": False})
    gh.empty = {"o/r"}
    with pytest.raises(ValueError, match="o/r has no commits"):
        api.update(entry["id"], {"on": True})
    assert store.get(entry["id"])["on"] is False
    with pytest.raises(ValueError, match="o/r has no commits"):
        api.run_once(entry["id"], {"issue": 1})


@pytest.mark.parametrize("branch", ["a#b", "café", "release/1.x"])
def test_a_default_branch_name_is_encoded_before_it_is_looked_up(branch: str) -> None:
    gh = FakeGitHub()
    gh.repos["/repos/o/r"]["default_branch"] = branch
    github_watch.check_access(gh, "o/r", "o/r")


def test_no_default_branch_is_named_as_such() -> None:
    gh = FakeGitHub()
    del gh.repos["/repos/o/r"]["default_branch"]
    with pytest.raises(ValueError, match="GitHub names no default branch for o/r"):
        github_watch.check_access(gh, "o/r", "o/r")


def test_a_repository_name_in_other_letter_case_is_the_same_record(tmp_path: Path) -> None:
    # GitHub names are case-insensitive: renaming the case must not rerun started issues
    gh = FakeGitHub()
    seen = tmp_path / "seen.json"
    github_watch.poll(gh, "o/r", ["autopilot"], seen, 5)
    gh.add(1, ["autopilot"])
    assert [i["number"] for i in github_watch.poll(gh, "o/r", ["autopilot"], seen, 5)] == [1]

    def upper(path: str) -> Any:
        return gh(path.replace("/repos/O/R", "/repos/o/r"))

    assert github_watch.waiting(upper, "O/R", ["autopilot"], seen) == []
    github_watch.relabel(seen, "O/R", ["autopilot"], [], "run")
    assert github_watch.poll(upper, "O/R", ["autopilot"], seen, 5) == []
    # a file written under both spellings before keys were lowercased keeps both
    seen.write_text(
        json.dumps(
            {
                "repos": {
                    "o/r": {"labels": ["autopilot"], "started": [1]},
                    "O/R": {"labels": ["autopilot"], "started": [2]},
                }
            }
        )
    )
    gh.add(2, ["autopilot"])
    assert github_watch.poll(gh, "o/r", ["autopilot"], seen, 5) == []


def test_issues_are_read_page_by_page(tmp_path: Path) -> None:
    pages: list[str] = []

    def get(path: str) -> Any:
        page = int(parse_qs(urlsplit(path).query)["page"][0])
        pages.append(path)
        start = (page - 1) * github_watch.PER_PAGE
        return [{"number": n} for n in range(start, min(start + github_watch.PER_PAGE, 150))]

    assert github_watch.labelled(get, "o/r", ["autopilot"]) == set(range(150))
    assert len(pages) == 2


def test_an_unreadable_issue_list_cancels_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a 404 after the token lost access must not read as "no issue is labelled"
    from duckterm import github_projects
    from duckterm.autopilot import api, runs

    entry = store.create(_body(triggers={"github-issue": {"labels": ["autopilot"]}}))
    cancelled: list[Any] = []
    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    gh = FakeGitHub()  # the repository is still there; only its issue list is not

    def get(path: str) -> Any:
        return gh(path) if path == "/repos/o/r" or "/branches/" in path else None

    monkeypatch.setattr(github_watch, "api", lambda token: get)
    monkeypatch.setattr(runs, "cancel_unlabelled", lambda *a: cancelled.append(a))
    api.tick()
    assert cancelled == []
    assert "Could not read the open issues in o/r" in api._watch[entry["id"]]["error"]


def test_an_autopilot_already_on_an_empty_repository_uses_up_no_issues(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # on before the empty-repository check existed: each pass started an issue
    # that failed at clone, and marked it started so it never ran again
    from duckterm import github_projects
    from duckterm.autopilot import api, runs

    entry = store.create(_body(triggers={"github-issue": {"labels": ["autopilot"]}}))
    gh = FakeGitHub()
    started: list[Any] = []
    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    monkeypatch.setattr(github_watch, "api", lambda token: gh)
    monkeypatch.setattr(runs, "start", lambda e, trigger, item: started.append(item["number"]))
    api.tick()  # the first pass only notes what is already labelled
    gh.add(1, ["autopilot"])
    gh.empty = {"o/r"}
    api.tick()
    assert started == []
    assert "o/r has no commits" in api._watch[entry["id"]]["error"]
    gh.empty = set()
    api.tick()
    assert started == [1]


def test_a_github_read_that_times_out_is_a_message(monkeypatch: pytest.MonkeyPatch) -> None:
    from duckterm import github_projects
    from duckterm.autopilot import api

    def get(path: str) -> Any:
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    monkeypatch.setattr(github_watch, "api", lambda token: get)
    with pytest.raises(ValueError, match="Couldn't reach GitHub: The read operation timed out"):
        api._github()("/repos/o/r")


def test_saving_reads_the_code_repository_once() -> None:
    gh = FakeGitHub()
    asked: list[str] = []

    def get(path: str) -> Any:
        asked.append(path)
        return gh(path)

    github_watch.check_access(get, "o/r", "o/r")
    assert asked.count("/repos/o/r") == 1


def test_too_many_labelled_issues_to_read_cancels_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    pages: list[int] = []

    def get(path: str) -> Any:
        pages.append(int(parse_qs(urlsplit(path).query)["page"][0]))
        return [{"number": pages[-1] * 1000 + n} for n in range(github_watch.PER_PAGE)]

    # None, not a set: a partial list would cancel the runs on pages unread
    assert github_watch.labelled(get, "o/r", ["autopilot"]) is None
    assert pages == list(range(1, github_watch.PAGES + 1))


def test_autopilot_routes_belong_to_the_autopilot_flag() -> None:
    from duckterm import editions

    for url in (
        "/api/autopilot",
        "/api/autopilot?workspace=Team",
        "/api/autopilot/autopilots/ap-1/run",
        "/api/autopilot/runs/x",
    ):
        assert editions.request_features("GET", url) == ("autopilot",), url
    assert editions.CODE.includes("autopilot")


def test_a_workspace_sees_its_own_and_its_subfolders_flows_and_runs(home: Path) -> None:
    from duckterm.autopilot import api, runs

    mine = store.create(_body(workspace="Team/"))
    store.create(_body(workspace="Team/web"))
    store.create(_body(workspace="Teamwork"))
    store.create(_body())
    meta = {
        "id": "r1",
        "autopilot": mine["id"],
        "workspace": "Team",
        "state": "succeeded",
        "started_at": 1,
    }
    runs._write_meta(runs.runs_root() / "r1", meta)
    other = {**meta, "id": "r2", "workspace": "Teamwork"}
    runs._write_meta(runs.runs_root() / "r2", other)
    entries = [e for e in store.load() if api.in_workspace(e, "Team")]
    assert sorted(e["workspace"] for e in entries) == ["Team", "Team/web"]
    assert [r["id"] for r in runs.list_runs() if api.in_workspace(r, "Team")] == ["r1"]


def test_a_test_command_is_kept_and_one_that_cannot_be_split_is_refused(home: Path) -> None:
    entry = store.create(_body(test_command=" pytest -q tests/unit "))
    assert entry["test_command"] == "pytest -q tests/unit"
    with pytest.raises(ValueError, match="unclosed quote"):
        store.create(_body(test_command="pytest -k 'broken"))


def test_spec_approval_on_visible_changes_is_on_unless_turned_off(home: Path) -> None:
    assert store.create(_body())["approvals"]["spec_on_visible"] is True
    off = store.create(_body(approvals={"spec_on_visible": False}))
    assert off["approvals"]["spec_on_visible"] is False


def test_who_merges_is_saved_and_an_agent_must_be_named(home: Path) -> None:
    assert store.create(_body())["merge_by"] == "autopilot"
    assert "merge_agent" not in store.create(_body(merge_by="owner"))
    agent = {"key": "9e0f", "name": "release-dev"}
    entry = store.create(_body(merge_by="agent", merge_agent=agent))
    assert (entry["merge_by"], entry["merge_agent"]) == ("agent", agent)
    # switching away from an agent drops it
    assert "merge_agent" not in store.update(entry["id"], {"merge_by": "owner"})
    with pytest.raises(ValueError, match="agent that merges"):
        store.create(_body(merge_by="agent"))
    with pytest.raises(ValueError, match="who merges"):
        store.create(_body(merge_by="anyone"))


CI_FLOW = "autopilot/fix-failing-ci"


class FakeBranch:
    """A branch's newest commit and CI's result on each commit."""

    def __init__(self) -> None:
        self.sha = "a" * 40
        self.ci: dict[str, str] = {}
        self.looked: list[str] = []
        self.workflows: dict[str, str | None] = {}  # None: a file GitHub won't return
        self.default = "read"  # the workflow token's default permissions
        self.read_at: list[str] = []

    def __call__(self, path: str) -> Any:
        if path == "/repos/o/r/branches/main":
            return {"commit": {"sha": self.sha, "commit": {"message": "Bump kaho\n\nbody"}}}
        listing, _, query = path.partition("?")
        if listing == "/repos/o/r/contents/.github/workflows":
            self.read_at.append(query.removeprefix("ref=") or "default branch")
            return [{"name": n} for n in self.workflows]
        if path == "/repos/o/r/actions/permissions/workflow":
            return {"default_workflow_permissions": self.default}
        if path.startswith("/repos/o/r/contents/.github/workflows/"):
            text = self.workflows[path.rsplit("/", 1)[1].split("?")[0]]
            return None if text is None else {"content": base64.b64encode(text.encode()).decode()}
        return None

    def checks(self, sha: str) -> tuple[str, str]:
        self.looked.append(sha)
        result = self.ci.get(sha, "pending")
        return result, "## tests: failure" if result == "fail" else ""


def _ci_poll(gh: FakeBranch, seen: Path) -> dict[str, Any] | None:
    return github_ci.poll(gh, gh.checks, "o/r", "main", seen)


def test_a_ci_autopilot_keeps_its_branch_and_refuses_a_bad_one(home: Path) -> None:
    entry = store.create(_body(flow=CI_FLOW, triggers={"github-ci": {"branch": " main "}}))
    assert entry["triggers"] == {"github-ci": {"branch": "main"}}
    for bad in ("", "-main", "a..b", "main branch"):
        with pytest.raises(ValueError, match="branch"):
            store.create(_body(flow=CI_FLOW, triggers={"github-ci": {"branch": bad}}))
    with pytest.raises(ValueError, match="cannot be started by github-issue"):
        store.create(_body(flow=CI_FLOW))


def test_turning_on_never_fixes_a_failure_already_on_the_branch(tmp_path: Path) -> None:
    gh, seen = FakeBranch(), tmp_path / "seen.json"
    gh.ci[gh.sha] = "fail"
    assert _ci_poll(gh, seen) is None
    assert _ci_poll(gh, seen) is None
    assert gh.looked == []  # the recorded commit is never looked at again


def test_a_new_commit_that_fails_starts_one_run_once_its_ci_has_finished(tmp_path: Path) -> None:
    gh, seen = FakeBranch(), tmp_path / "seen.json"
    _ci_poll(gh, seen)
    gh.sha = "b" * 40
    assert _ci_poll(gh, seen) is None  # still running: look again next time
    gh.ci[gh.sha] = "fail"
    failure = _ci_poll(gh, seen)
    assert failure is not None
    assert {k: failure[k] for k in ("title", "branch", "sha", "log", "url")} == {
        "title": "CI failed on main: Bump kaho",
        "branch": "main",
        "sha": "b" * 40,
        "log": "## tests: failure",
        "url": f"https://github.com/o/r/commit/{'b' * 40}",
    }
    assert _ci_poll(gh, seen) is None
    gh.sha = "c" * 40
    gh.ci[gh.sha] = "pass"
    assert _ci_poll(gh, seen) is None
    assert gh.looked == ["b" * 40, "b" * 40, "c" * 40]


def test_run_once_fixes_the_branch_only_when_its_newest_commit_failed(tmp_path: Path) -> None:
    gh, seen = FakeBranch(), tmp_path / "seen.json"
    _ci_poll(gh, seen)
    gh.ci[gh.sha] = "pass"
    with pytest.raises(ValueError, match="CI on main passed at aaaaaaa"):
        github_ci.current(gh, gh.checks, "o/r", "main", seen)
    gh.sha = "b" * 40
    gh.ci[gh.sha] = "fail"
    assert github_ci.current(gh, gh.checks, "o/r", "main", seen)["sha"] == "b" * 40
    assert _ci_poll(gh, seen) is None  # the poll does not fix it a second time
    with pytest.raises(ValueError, match="no branch dev"):
        github_ci.current(gh, gh.checks, "o/r", "dev", seen)


DEPLOY = (
    "on: push\njobs:\n  d:\n    steps:\n      - run: npm publish\n"
    "        env:\n          T: ${{ secrets.NPM_TOKEN }}\n"
)


@pytest.mark.parametrize(
    ("on", "runs"),
    [
        ("on: workflow_dispatch", False),
        ("on: [workflow_dispatch, schedule]  # manual and nightly", False),
        ("on: workflow_call\njobs:\n  b:\n    runs-on: x\n", False),
        ("on: push", True),
        ("on: create", True),
        ("on: [workflow_dispatch, push]", True),
        # branch filters aren't read: a filtered push still counts
        ("on:\n  push:\n    branches: [main]\n", True),
        # or a block of only those: Kaho's download stats
        ('on:\n  schedule:\n    - cron: "15 6 * * *"\n  workflow_dispatch:\n\njobs: {}\n', False),
        ("on:  # nightly\n# and by hand\n  schedule:\n    - cron: '0 0 * * 1-5'\n", False),
        ("on:\n  workflow_dispatch:\n    inputs:\n      x:\n", True),
        ('on:\n  schedule:\n    - cron: "0 0 * * *"\n  push:\n', True),
        ('on:\n  schedule:\n    - cron: "0 0\n  push: *"\n', True),
        ("on:\n  workflow_dispatch:\r  push:\n", True),
        ("on:\n", True),
        ("name: no trigger it can find\n", True),
        # release-dev's probes: a safe first line that doesn't hold the whole `on`
        ("on: [workflow_dispatch,\n  push]\n", True),
        ("on: workflow_dispatch\n  push\n", True),
        ("on: workflow_dispatch\njobs: {}\n---\non: push\n", True),
        ("on: workflow_dispatch\non: push\n", True),
        ('on: workflow_dispatch\n"on": push\n', True),
        ("on: workflow_dispatch\n? on\n: push\n", True),
        ("on: workflow_dispatch\n!!str on: push\n", True),
        ("on: workflow_dispatch\ntrue: push\n", True),
        ('on: workflow_dispatch\nrun-name: "a\non: push"\n', True),
    ],
)
def test_a_workflow_runs_for_a_run_unless_its_whole_on_is_one_line_of_safe_events(
    on: str, runs: bool
) -> None:
    assert github_ci.runs_for_a_run(f"name: w\n{on}") is runs


@pytest.mark.parametrize(
    ("body", "default_write", "privileged"),
    [
        ("jobs:\n  t:\n    env:\n      K: ${{ secrets.NPM_TOKEN }}\n", False, True),
        ("jobs:\n  t:\n    env:\n      K: ${{ SECRETS.NPM }}\n", False, True),
        ("jobs:\n  s:\n    secrets: inherit\n", False, True),
        # the workflow token alone counts only when it can write
        ("jobs:\n  t:\n    env:\n      T: ${{ secrets.GITHUB_TOKEN }}\n", False, False),
        ("jobs:\n  t:\n    env:\n      T: ${{ Secrets.github_token }}\n", False, False),
        ("permissions: read-all\njobs:\n  t:\n    runs-on: ubuntu-latest\n", False, False),
        # `write` anywhere counts, however the permissions are written
        ("permissions: write-all\njobs: {}\n", False, True),
        ("jobs:\n  b: {runs-on: x, permissions: write-all}\n", False, True),
        ("jobs: {b: {permissions: {id-token: write}}}\n", False, True),
        ("jobs:\n  b:\n    ? permissions\n    : write-all\n", False, True),
        ("jobs:\n  b:\n    !!str permissions: write-all\n", False, True),
        ("jobs:\n  b:\n    permissions: WRITE-ALL\n", False, True),
        # a repository whose token writes by default makes every workflow count
        ("permissions:\n  contents: read\njobs:\n  t:\n    runs-on: ubuntu-latest\n", True, True),
        # a runner that may be self-hosted runs the branch with that machine's access
        ("jobs:\n  t:\n    runs-on: 'macos-15'  # mac\n", False, False),
        ("jobs: {t: {runs-on: windows-2025, steps: []}}\n", False, False),
        ("jobs:\n  t:\n    runs-on: self-hosted\n", False, True),
        ("jobs:\n  t:\n    runs-on: [self-hosted, linux]\n", False, True),
        ("jobs:\n  t:\n    runs-on: my-mac\n", False, True),
        ("jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n", False, True),
        ("jobs:\n  t:\n    runs-on:\n      group: builders\n", False, True),
        ("jobs:\n  t:\n    ? runs-on\n    : ubuntu-latest\n", False, True),
        ("jobs:\n  t:\n    uses: ./.github/workflows/build.yml\n", False, True),
        ("jobs:\n  t:\n    uses: o/r/.github/workflows/build.yml@v1\n", False, True),
        ("on:\n  push:\n    paths: ['.github/workflows/w.yml']\n", False, False),
        # hidden: escapes in a double-quoted string, a tag, an odd line break
        ('jobs:\n  t:\n    steps:\n      - run: "echo ${{ \\x73ecrets.K }}"\n', False, True),
        ('jobs:\n  t:\n    steps:\n      - run: "${{ sec\\\n          rets.K }}"\n', False, True),
        ("jobs:\n  t:\n    env:\n      K: !!binary c2VjcmV0cw==\n", False, True),
        ("jobs:\n  t:\n    runs-on: x\r    permissions: x\n", False, True),
        ("jobs:\n  t:\n    runs-on: x\u2028\n", False, True),
    ],
)
def test_a_workflow_is_privileged_when_it_mentions_a_secret_or_write(
    body: str, default_write: bool, privileged: bool
) -> None:
    found = github_ci.privileged_workflows({"w.yml": f"on: push\n{body}"}, default_write)
    assert (found == ["w.yml"]) is privileged


def test_a_one_line_safe_on_clears_a_secret_but_an_odd_line_break_never_does() -> None:
    files = {
        "release.yml": "on: workflow_dispatch\njobs:\n  r:\n    env:\n      K: ${{ secrets.K }}\n",
        "lone-cr.yml": "on: workflow_dispatch\r  push:\njobs: {}\n",
    }
    assert github_ci.privileged_workflows(files, False) == ["lone-cr.yml"]


@pytest.mark.parametrize(
    "directive",
    [
        "%TAG !e! tag:yaml.org,2002:\n",
        "%TAG ! tag:yaml.org,2002:\n",
        "%YAML 1.2\n",
        "\ufeff%TAG !e! tag:yaml.org,2002:\n",
        "\ufeff%TAG ! tag:yaml.org,2002:\n",
    ],
)
def test_a_yaml_directive_counts_because_it_can_turn_a_local_tag_into_binary(
    directive: str,
) -> None:
    handle = "!e!" if "!e!" in directive else "!"
    text = (
        f"{directive}---\non: push\njobs:\n  t:\n    env:\n      K: {handle}binary c2VjcmV0cw==\n"
    )
    assert github_ci.privileged_workflows({"w.yml": text}, False) == ["w.yml"]


def test_a_workflows_folder_github_lists_as_something_else_counts_and_case_is_ignored() -> None:
    def get(path: str) -> Any:
        if path.endswith("/contents/.github/workflows"):
            return listing
        if path.endswith("/ci.YML"):
            return {"content": base64.b64encode(DEPLOY.encode()).decode()}
        return {"default_workflow_permissions": "read"}

    listing: Any = {"type": "symlink", "target": "ci"}
    assert github_ci.secret_workflows(get, "o/r", "") == [github_ci.UNREADABLE]
    listing = None  # no folder at all
    assert github_ci.secret_workflows(get, "o/r", "") == []
    listing = [{"name": "ci.YML"}]
    assert github_ci.secret_workflows(get, "o/r", "") == ["ci.YML"]


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
def test_a_workflow_saved_as_utf16_or_utf32_counts(encoding: str) -> None:
    def get(path: str) -> Any:
        if path.endswith("/contents/.github/workflows"):
            return [{"name": "deploy.yml"}]
        if path.endswith("/deploy.yml"):
            return {"content": base64.b64encode(DEPLOY.encode(encoding)).decode()}
        return {"default_workflow_permissions": "read"}

    assert github_ci.secret_workflows(get, "o/r", "") == ["deploy.yml"]


def test_privileged_workflows_are_read_at_the_given_commit_and_named(tmp_path: Path) -> None:
    gh = FakeBranch()
    gh.workflows = {
        "deploy.yml": DEPLOY,
        "ci.yml": "on: push\njobs:\n  t:\n    env:\n      T: ${{ secrets.GITHUB_TOKEN }}\n",
        "release.yaml": (
            "on: workflow_dispatch\njobs:\n  r:\n    env:\n      K: ${{ secrets.KEY }}\n"
        ),
        "unreadable.yml": None,
        "README.md": None,
    }
    found = github_ci.secret_workflows(gh, "o/r", "c" * 40)
    assert found == ["deploy.yml", "unreadable.yml"]
    assert set(gh.read_at) == {"c" * 40}
    # with a token that can write by default, the plain CI workflow counts too
    gh.default = "write"
    assert "ci.yml" in github_ci.secret_workflows(gh, "o/r", "main")


def test_a_ci_autopilot_on_a_branch_whose_workflows_would_leak_secrets_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm import github_projects
    from duckterm.autopilot import api, runs

    gh = FakeBranch()
    gh.workflows = {"deploy.yml": DEPLOY}

    def github(path: str) -> Any:  # the token can push to and read issues in o/r
        if path == "/repos/o/r":
            return {"permissions": {"push": True}, "default_branch": "main"}
        return [] if path.startswith("/repos/o/r/issues?") else gh(path)

    monkeypatch.setattr(api, "_github", lambda: github)
    body = _body(flow=CI_FLOW, triggers={"github-ci": {"branch": "main"}})
    with pytest.raises(ValueError, match="deploy.yml in o/r would run with secrets"):
        api.create(body)
    assert store.load() == []
    # workflows can change after setup: the trigger reads them again before a fix
    gh.workflows = {}
    entry = api.create(body)
    started: list[Any] = []
    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    monkeypatch.setattr(github_watch, "api", lambda token: gh)
    monkeypatch.setattr(api, "_checks", lambda repo, token: gh.checks)
    monkeypatch.setattr(runs, "start", lambda e, trigger, item: started.append(item) or "r")
    api.tick()
    gh.sha, gh.workflows = "b" * 40, {"deploy.yml": DEPLOY}
    gh.ci[gh.sha] = "fail"
    api.tick()
    assert started == []
    assert "deploy.yml in o/r would run with secrets" in api._watch[entry["id"]]["error"]
    with pytest.raises(ValueError, match="deploy.yml in o/r would run with secrets"):
        api.run_once(entry["id"], {})
    assert started == []
    assert gh.read_at[-1] == "b" * 40  # read at the failed commit, not the branch
    # a refused failure isn't used up: once the workflow is fixed, it's fixed
    gh.workflows = {}
    api.tick()
    assert [f["sha"] for f in started] == ["b" * 40]


def test_an_issue_autopilot_is_checked_against_its_default_branch_workflows(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # issue runs push autopilot/** branches and open pull requests too
    from duckterm.autopilot import api

    gh, branch = FakeGitHub(), FakeBranch()
    branch.workflows = {"deploy.yml": DEPLOY}

    def github(path: str) -> Any:
        if path == "/repos/o/r":
            return {"permissions": {"push": True}, "default_branch": "main"}
        if "/contents/" in path or "/actions/" in path:
            return branch(path)
        return gh(path)

    monkeypatch.setattr(api, "_github", lambda: github)
    with pytest.raises(ValueError, match="deploy.yml in o/r would run with secrets"):
        api.create(_body(triggers={"github-issue": {"labels": ["autopilot"]}}))
    assert store.load() == []


def test_the_ci_trigger_waits_while_a_fix_is_open(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm import github_projects
    from duckterm.autopilot import api, runs

    gh = FakeBranch()
    entry = store.create(_body(flow=CI_FLOW, triggers={"github-ci": {"branch": "main"}}))
    started: list[dict[str, Any]] = []
    monkeypatch.setattr(github_projects, "local_token", lambda: ("t", {}))
    monkeypatch.setattr(github_watch, "api", lambda token: gh)
    monkeypatch.setattr(api, "_checks", lambda repo, token: gh.checks)
    monkeypatch.setattr(runs, "start", lambda e, trigger, item: started.append(item) or "r")
    api.tick()
    gh.sha = "b" * 40
    gh.ci[gh.sha] = "fail"
    meta = {"id": "r0", "autopilot": entry["id"], "state": "waiting_gate", "started_at": 1}
    runs._write_meta(runs.runs_root() / "r0", meta)
    api.tick()
    assert started == [] and gh.looked == []
    runs._write_meta(runs.runs_root() / "r0", {**meta, "state": "ended"})
    api.tick()
    assert [f["sha"] for f in started] == ["b" * 40]
    assert api._watch[entry["id"]] == {"checked_at": api._watch[entry["id"]]["checked_at"]}


def test_moving_to_another_issue_repository_and_back_starts_nothing_again(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from duckterm.autopilot import api

    gh = FakeGitHub()
    gh.repos["/repos/o/reports"] = {"permissions": {"push": True}}

    def get(path: str) -> Any:  # o/reports has no issues of its own
        return [] if path.startswith("/repos/o/reports/issues?") else gh(path)

    monkeypatch.setattr(api, "_github", lambda: get)
    entry = api.create(_body(triggers={"github-issue": {"labels": ["autopilot"]}}))
    seen = api._seen(entry["id"])
    github_watch.poll(get, "o/r", ["autopilot"], seen, 5)
    gh.add(1, ["autopilot"])
    assert [i["number"] for i in github_watch.poll(get, "o/r", ["autopilot"], seen, 5)] == [1]
    api.update(entry["id"], {"issue_repo": "o/reports"})
    gh.add(2, ["autopilot"])
    # back, choosing to run open issues that match: #2 has not run, #1 has
    assert api.backlog(entry["id"], {"issue_repo": "o/r"}) == {"issues": [2]}
    api.update(entry["id"], {"issue_repo": "o/r", "backlog": "run"})
    assert [i["number"] for i in github_watch.poll(get, "o/r", ["autopilot"], seen, 5)] == [2]


def test_a_record_from_before_per_repository_records_is_kept(tmp_path: Path) -> None:
    gh = FakeGitHub()
    gh.add(1, ["autopilot"])
    gh.add(2, ["autopilot"])
    seen = tmp_path / "seen.json"
    seen.write_text(json.dumps({"repo": "o/r", "labels": ["autopilot"], "started": [1]}))
    assert _poll(gh, tmp_path, ["autopilot"]) == [2]
    seen.write_text(json.dumps({"labels": ["autopilot"], "started": [1, 2]}))  # older still
    assert _poll(gh, tmp_path, ["autopilot"]) == []


def test_a_labeller_needs_write_access_to_the_code_repository_too(tmp_path: Path) -> None:
    # write access to a reports repository alone must not push code elsewhere
    gh = FakeGitHub()
    seen = tmp_path / "seen.json"
    asked: list[str] = []

    def get(path: str) -> Any:
        if "/collaborators/" in path:
            asked.append(path.split("/")[2] + "/" + path.split("/")[3])
            if path.startswith("/repos/o/code/"):
                return {"permission": "read"}
        return gh(path)

    github_watch.poll(get, "o/r", ["autopilot"], seen, 5, "o/code")
    gh.add(5, ["autopilot"])
    assert github_watch.poll(get, "o/r", ["autopilot"], seen, 5, "o/code") == []
    assert "o/code" in asked
