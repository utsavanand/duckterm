import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from duckterm.persistence.checkpoints import (
    MAX_DIRTY_FILES,
    _git_state,
    build_checkpoint,
    load_record,
    markdown_dir,
    write_markdown,
)


@pytest.fixture(autouse=True)
def no_summarizer() -> Iterator[None]:
    saved = {
        k: os.environ.pop(k, None) for k in ("DUCKTERM_SUMMARIZER_CMD", "DUCKTERM_SUMMARIZER_URL")
    }
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def events() -> list[dict]:
    return [
        {"event_type": "UserPromptSubmit", "prompt": "add a login form"},
        {"event_type": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "login.tsx"}},
        {"event_type": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "login.tsx"}},
        {"event_type": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "npm test"}},
        {"event_type": "UserPromptSubmit", "prompt": "now add validation"},
    ]


def test_checkpoint_captures_prompts_files_tools(tmp_path: Path) -> None:
    cp = build_checkpoint(
        session_key="s1",
        label="manual",
        cwd=tmp_path,
        events=events(),
        intention="build auth",
        now_ms=1000,
    )
    r = cp.record
    assert r["prompts"] == ["add a login form", "now add validation"]
    assert r["files"] == [{"path": "login.tsx", "edits": 2}]
    assert {"tool": "Edit", "count": 2} in r["tools"]
    assert r["event_count"] == 5


def claude_hook_events() -> list[dict]:
    """Mirrors what duckterm-hook.sh forwards for a watched claude-code
    session: UserPromptSubmit carries a top-level `prompt`; Bash PreToolUse and
    PostToolUse both fire, with the command under tool_input.command."""
    return [
        {"event_type": "UserPromptSubmit", "prompt": "run the tests", "_ts": 1},
        {
            "event_type": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "pytest -q"},
            "_ts": 2,
        },
        {
            "event_type": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "pytest -q"},
            "_ts": 3,
        },
        {
            "event_type": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
            "_ts": 4,
        },
        {
            "event_type": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "git status"},
            "_ts": 5,
        },
    ]


def test_checkpoint_captures_commands_and_prompts_from_hook_events(tmp_path: Path) -> None:
    cp = build_checkpoint(
        session_key="s1",
        label="manual",
        cwd=tmp_path,
        events=claude_hook_events(),
        intention="",
        now_ms=1000,
    )
    r = cp.record
    assert r["prompts"] == ["run the tests"]
    # Each command recorded once (on PreToolUse), in execution order — the
    # paired PostToolUse must not double-count it.
    assert r["commands"] == ["pytest -q", "git status"]
    md = cp.markdown  # rendered text; build_checkpoint no longer writes to disk
    assert "## Commands run" in md
    assert "`pytest -q`" in md
    assert "run the tests" in md


def test_checkpoint_records_git_state(git_repo: Path, tmp_path: Path) -> None:
    cp = build_checkpoint(
        session_key="s1",
        label="m",
        cwd=git_repo,
        events=events(),
        intention="",
        now_ms=1000,
    )
    assert cp.record["git"] is True
    assert cp.record["repo"] == git_repo.name
    assert cp.record["branch"] in ("main", "master")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def test_dirty_files_list_staged_unstaged_and_untracked(git_repo: Path) -> None:
    (git_repo / "staged.txt").write_text("s\n")
    _git(git_repo, "add", "staged.txt")
    (git_repo / "README.md").write_text("changed\n")
    (git_repo / "new.txt").write_text("n\n")
    assert sorted(_git_state(git_repo)["dirty_files"]) == ["README.md", "new.txt", "staged.txt"]


@pytest.mark.parametrize("hook", ["filter", "racy_filter", "fsmonitor"])
def test_reading_git_state_runs_no_program_from_the_repo(
    git_repo: Path, tmp_path: Path, hook: str
) -> None:
    # The folder is session-reported, so its .git/config is session-written.
    marker = tmp_path / "ran"
    program = tmp_path / "program.sh"
    program.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    program.chmod(0o755)
    if hook == "filter":
        (git_repo / ".gitattributes").write_text("*.md filter=x\n")
        _git(git_repo, "add", ".gitattributes")
        _git(git_repo, "commit", "-q", "-m", "attributes")
        _git(git_repo, "config", "filter.x.clean", str(program))
    elif hook == "racy_filter":
        # diff-files re-reads a racy entry (index no newer than the file)
        # through the filter the repository's own info/attributes names.
        (git_repo / ".git/info").mkdir(exist_ok=True)
        (git_repo / ".git/info/attributes").write_text("* filter=x\n")
        _git(git_repo, "config", "filter.x.clean", str(program))
    else:
        _git(git_repo, "config", "core.fsmonitor", str(program))
    if hook == "racy_filter":
        os.utime(git_repo / ".git/index", (1, 1))
        subprocess.run(["git", "-C", str(git_repo), "diff-files"], capture_output=True)
    else:
        os.utime(git_repo / "README.md", (1, 1))  # stat-dirty, content unchanged
        subprocess.run(["git", "-C", str(git_repo), "status"], capture_output=True)
    assert marker.exists()  # plain git really runs it
    marker.unlink()
    if hook != "racy_filter":
        os.utime(git_repo / "README.md", (2, 2))
    _git_state(git_repo)
    assert not marker.exists()


def test_a_repo_pointed_at_another_folder_records_none_of_its_files(
    git_repo: Path, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "home"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("s\n")
    _git(git_repo, "config", "core.worktree", str(elsewhere))
    out = subprocess.run(
        ["git", "-C", str(git_repo), "ls-files", "--others"], capture_output=True, text=True
    ).stdout
    assert "secret.txt" in out  # plain git lists the other folder
    state = _git_state(git_repo)
    assert state["git"] is False
    assert "secret.txt" not in str(state)


@pytest.mark.parametrize("linked", [False, True], ids=["checkout", "linked_worktree"])
def test_a_session_in_a_subfolder_records_its_repository(
    git_repo: Path, tmp_path: Path, linked: bool, launch: Any
) -> None:
    # From main-qa-2's #504 handoff: sessions often start below the root.
    repo = git_repo
    if linked:
        repo = tmp_path / "linked"
        _git(git_repo, "worktree", "add", "-q", "-b", "linked", str(repo))
        launch(repo)
    nested = repo / "src/nested"
    nested.mkdir(parents=True)
    (nested / "tracked.txt").write_text("base\n")
    _git(repo, "add", "src/nested/tracked.txt")
    _git(repo, "commit", "-q", "-m", "nested")
    (nested / "tracked.txt").write_text("changed\n")
    (repo / "README.md").write_text("outside nested\n")
    (nested / "staged.txt").write_text("staged\n")
    _git(repo, "add", "src/nested/staged.txt")
    (repo / "untracked.txt").write_text("u\n")
    state = _git_state(nested)
    assert state["git"] is True
    assert state["repo"] == repo.name
    assert state["branch"] == ("linked" if linked else "main")
    assert sorted(state["dirty_files"]) == [
        "README.md",
        "src/nested/staged.txt",
        "src/nested/tracked.txt",
        "untracked.txt",
    ]


def test_a_git_file_naming_another_repository_records_none_of_it(
    git_repo: Path, tmp_path: Path
) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / ".git").write_text(f"gitdir: {git_repo / '.git'}\n")
    out = subprocess.run(
        ["git", "-C", str(folder), "ls-files"], capture_output=True, text=True
    ).stdout
    assert "README.md" in out  # plain git reads the other repository
    state = _git_state(folder)
    assert state["git"] is False
    assert "README.md" not in str(state)


def test_a_submodule_records_its_own_state(git_repo: Path, tmp_path: Path, launch: Any) -> None:
    sub = tmp_path / "sub"
    subprocess.run(["git", "clone", "-q", str(git_repo), str(sub)], check=True)
    parent = tmp_path / "parent"
    subprocess.run(["git", "init", "-q", "-b", "main", str(parent)], check=True)
    _git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "mod")
    (parent / "mod/new.txt").write_text("n\n")
    state = _git_state(launch(parent / "mod"))
    assert state["git"] is True
    assert state["dirty_files"] == ["new.txt"]


def test_dirty_files_are_capped_and_counted(git_repo: Path) -> None:
    for i in range(MAX_DIRTY_FILES + 5):
        (git_repo / f"new{i}.txt").write_text("n\n")
    state = _git_state(git_repo)
    assert len(state["dirty_files"]) == MAX_DIRTY_FILES
    assert state["dirty_count"] == MAX_DIRTY_FILES + 5


def test_checkpoint_notes_non_git_dir(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    cp = build_checkpoint(session_key="s1", label="m", cwd=plain, events=[], intention="", now_ms=1)
    assert cp.record["git"] is False
    assert cp.record["path"] == str(plain)


def test_a_session_outside_a_launched_repository_records_no_git_state(
    tmp_path: Path,
) -> None:
    """Security on #591: checkpoints read git state from the cwd a session's
    hooks report, so a hook-only session (or an agent moving its cwd) records
    none rather than having git run in a repository DuckTerm didn't launch in."""
    repo = tmp_path / "unlaunched"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "new.txt").write_text("n\n")
    assert _git_state(repo) == {"git": False, "path": str(repo)}


def test_mechanical_summary_when_no_llm(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DUCKTERM_SUMMARIZER", "off")  # force the no-LLM path
    cp = build_checkpoint(
        session_key="s1",
        label="m",
        cwd=tmp_path,
        events=events(),
        intention="build auth",
        now_ms=1,
    )
    # No summarizer -> mechanical fallback mentioning intent + activity.
    assert "build auth" in cp.summary
    assert "5 events" in cp.summary


def test_build_renders_markdown_without_writing(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # build_checkpoint is pure: it renders text into cp.markdown and writes
    # NOTHING to disk (so a crash before the row exists can't orphan a file).
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    cp = build_checkpoint(
        session_key="s1", label="m", cwd=tmp_path, events=events(), intention="", now_ms=1
    )
    assert cp.markdown_path is None
    assert "add a login form" in cp.markdown
    assert "login.tsx" in cp.markdown
    assert not (tmp_path / "home" / "checkpoints").exists()  # nothing written yet


def test_write_markdown_uses_the_stable_home_root_and_relative_path(
    tmp_path: Path,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    # write_markdown puts the file under DUCKTERM_HOME/checkpoints/<key>/ (NOT
    # the worktree) and returns a path RELATIVE to that root, so it survives a
    # moved home / deleted worktree. load_record resolves it back.
    home = tmp_path / "home"
    monkeypatch.setenv("DUCKTERM_HOME", str(home))
    rel = write_markdown("s1", 1000, "# hello\n")
    assert rel == "s1/checkpoint-1000.md"  # relative, not absolute
    assert (home / "checkpoints" / "s1" / "checkpoint-1000.md").is_file()
    assert (home / "checkpoints" / "s1" / "latest.md").is_file()
    assert load_record(rel) == "# hello\n"  # resolves relative -> home root


def test_load_record_still_reads_legacy_absolute_paths(tmp_path: Path) -> None:
    # Old rows stored an absolute path (pre stable-root); those must still read.
    p = tmp_path / "old.md"
    p.write_text("legacy\n")
    assert load_record(str(p)) == "legacy\n"


def test_markdown_dir_points_under_home(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DUCKTERM_HOME", str(tmp_path / "home"))
    assert markdown_dir("s1") == tmp_path / "home" / "checkpoints" / "s1"


def test_checkpoint_captures_all_prompts_untruncated(tmp_path: Path) -> None:
    long_prompt = "x" * 500  # would have been truncated to 240 before
    evs = [{"event_type": "UserPromptSubmit", "prompt": long_prompt, "_ts": i} for i in range(20)]
    cp = build_checkpoint(
        session_key="s", label="cp", cwd=tmp_path, events=evs, intention="", now_ms=1000
    )
    # All 20 prompts kept (not capped at 12), full length (not cut to 240).
    assert len(cp.record["prompts"]) == 20
    assert cp.record["prompts"][0] == long_prompt


def test_checkpoint_delta_since_last_checkpoint(tmp_path: Path) -> None:
    evs = [
        {"event_type": "UserPromptSubmit", "prompt": "first", "_ts": 100},
        {"event_type": "UserPromptSubmit", "prompt": "second", "_ts": 300},
    ]
    cp = build_checkpoint(
        session_key="s",
        label="cp2",
        cwd=tmp_path,
        events=evs,
        intention="",
        now_ms=400,
        since_ms=200,  # the previous checkpoint was at ts=200
    )
    # Full record still has both prompts...
    assert cp.record["prompts"] == ["first", "second"]
    # ...but the delta only has the one after ts=200.
    assert cp.record["new_since_last"]["prompts"] == ["second"]
    assert cp.record["new_since_last"]["event_count"] == 1
