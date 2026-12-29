"""Point DUCKTERM_HOME at a throwaway dir for the whole test session so no
test writes to the developer's real ~/.duckterm/."""

import contextlib
import os
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _no_real_hook_setup(monkeypatch: pytest.MonkeyPatch):
    """Ordinary fake-agent launches must never modify the developer's CLI settings.

    Hook-connection integration tests explicitly restore the real implementation
    after isolating its settings, shared assets and profile registration paths.
    """
    from duckterm.agents import hooks_install

    original = hooks_install.prepare_for_launch
    monkeypatch.setattr(hooks_install, "prepare_for_launch", lambda *args: None)
    return original


@pytest.fixture(autouse=True, scope="session")
def _isolated_home() -> Iterator[None]:
    with tempfile.TemporaryDirectory(prefix="duckterm-test-") as d:
        prev = os.environ.get("DUCKTERM_HOME")
        os.environ["DUCKTERM_HOME"] = d
        try:
            yield
        finally:
            if prev is None:
                os.environ.pop("DUCKTERM_HOME", None)
            else:
                os.environ["DUCKTERM_HOME"] = prev


@pytest.fixture(autouse=True, scope="session")
def _isolated_tmux_socket() -> Iterator[None]:
    """Give the whole test session its own tmux namespace, and sweep it at the
    end. Tests that spawn tmux (supervisor, tmux unit tests) would otherwise
    leak panes onto the developer's real duckterm socket — leftovers
    accumulate and slow every tmux call down."""
    prev = os.environ.get("DUCKTERM_TMUX_SOCKET")
    socket = f"duckterm-pytest-{os.getpid()}"
    os.environ["DUCKTERM_TMUX_SOCKET"] = socket
    try:
        yield
    finally:
        # tmux may not exist at all (slim CI containers) — nothing to sweep then.
        with contextlib.suppress(FileNotFoundError):
            subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True)
        if prev is None:
            os.environ.pop("DUCKTERM_TMUX_SOCKET", None)
        else:
            os.environ["DUCKTERM_TMUX_SOCKET"] = prev


@pytest.fixture(autouse=True)
def _local_git_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test repositories are cloned from local folders; production review
    mirrors fetch over https and ssh only."""
    from duckterm.review import git as review_git

    monkeypatch.setattr(review_git, "_REMOTE_PROTOCOLS", ("https", "ssh", "file"))


@pytest.fixture(autouse=True, scope="session")
def _clean_git_env() -> Iterator[None]:
    """Strip inherited GIT_* repo pointers (GIT_DIR/GIT_INDEX_FILE/…) for the
    whole test session. Without this, running the suite from inside a git hook
    (e.g. pre-commit) leaks the main repo's git context into the worktree tests'
    `git -C <tmp>` calls, making them act on the wrong repo and fail."""
    removed = {
        k: os.environ.pop(k)
        for k in list(os.environ)
        if k.startswith("GIT_") and k not in ("GIT_SSH", "GIT_SSH_COMMAND")
    }
    try:
        yield
    finally:
        os.environ.update(removed)


@pytest.fixture(autouse=True, scope="session")
def _no_real_terminal() -> Iterator[None]:
    """Never open a real terminal window during tests. Any launch/fork path that
    reaches open_in_terminal would otherwise spawn an iTerm/Terminal tab running
    the test's fake agent and leave it behind. DUCKTERM_NO_TERMINAL makes
    open_in_terminal a no-op (returns False); the session row is still recorded,
    which is all the tests assert."""
    prev = os.environ.get("DUCKTERM_NO_TERMINAL")
    os.environ["DUCKTERM_NO_TERMINAL"] = "1"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("DUCKTERM_NO_TERMINAL", None)
        else:
            os.environ["DUCKTERM_NO_TERMINAL"] = prev


@pytest.fixture(autouse=True)
def _no_leftover_launch_records() -> None:
    """Launch records live in the session-wide test home, and the first record
    for a session key wins, so one test's "parent" would decide another's."""
    import shutil

    from duckterm.kits import api as kits_api
    from duckterm.review import git as review_git

    shutil.rmtree(kits_api._launch_file("_").parent, ignore_errors=True)
    review_git._scopes.clear()


@pytest.fixture(autouse=True)
def _fast_prompt_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Server._submit_prompt pauses and waits for a submit event; tests
    shouldn't spend real seconds on that."""
    from duckterm.server import Server

    monkeypatch.setattr(Server, "_SUBMIT_GAP_S", 0.0)
    monkeypatch.setattr(Server, "_SUBMIT_CONFIRM_S", 0.05)


@pytest.fixture(autouse=True)
def _keep_memory_items(monkeypatch: pytest.MonkeyPatch) -> None:
    """Span-writer fakes don't answer the reconcile call; keep every item.
    Reconciliation tests replace this reply."""
    from duckterm.core import memory_refresh

    monkeypatch.setattr(memory_refresh, "reconcile_reply", lambda prompt, model: '{"ops": []}')
    monkeypatch.setattr(memory_refresh, "running_reply", _remember_owner_messages)


def _remember_owner_messages(prompt: str, model: str | None) -> str:
    """Running memory's stand-in: each owner message becomes a constraint, the
    way the reconcile stub kept every span item. Tests of the call replace it."""
    import json

    payload = json.loads(prompt.split("RUNNING MEMORY UPDATE:\n", 1)[1])
    add = [
        {"kind": "constraint", "text": record["text"][:240], "refs": [record["ref"]]}
        for record in payload["records"]
        if record["role"] == "user"
    ]
    return json.dumps({"add": add, "update": [], "retire": []})


@pytest.fixture(autouse=True, scope="session")
def _no_summarizer_autodetect() -> Iterator[None]:
    """Disable the summarizer's CLI-agent auto-detection in tests, so a
    checkpoint never shells out to a real claude/codex/copilot on the dev's
    PATH. Tests that exercise the LLM path opt back in explicitly."""
    prev = os.environ.get("DUCKTERM_SUMMARIZER")
    os.environ["DUCKTERM_SUMMARIZER"] = "off"
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("DUCKTERM_SUMMARIZER", None)
        else:
            os.environ["DUCKTERM_SUMMARIZER"] = prev


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real git repo with one commit, for worktree tests. It is recorded as
    a launch folder, as the launcher records a session's repository, since
    review reads only launched repositories (review.git.launched)."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    # Pin the default branch — runners vary (master vs main) and tests that fork
    # off a named branch must not depend on the host's init.defaultBranch.
    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@duckterm.local")
    git("config", "user.name", "Duckterm Test")
    (repo / "README.md").write_text("base\n")
    git("add", "README.md")
    git("commit", "-q", "-m", "initial")
    return record_launch(repo)


def record_launch(path: Path) -> Path:
    """Record `path` as a folder DuckTerm launched a session in, as the
    launcher does. Review runs git only in launched repositories."""
    import uuid

    from duckterm.kits import api as kits_api
    from duckterm.review import git as review_git

    main, common = review_git.launch_facts(path) or (None, None)
    kits_api.remember_launch(f"launched-{uuid.uuid4().hex}", str(path), main, common)
    return path


@pytest.fixture
def launch():
    return record_launch
