"""Checkpoint rendering and compatibility with legacy full records.

New checkpoints are markers over shared progress revisions and retained history
(see saved_state and Server._create_checkpoint). This module extracts legacy
record fields and renders Markdown; it never generates an independent summary.
A rendered file is derived from the database and is not a provider backup.
"""

import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Import the names directly (not the module) — a parameter here is named
# `events`, which would shadow a module import inside the functions below.
from duckterm.core.events import POST_TOOL_USE, PRE_TOOL_USE, USER_PROMPT_SUBMIT
from duckterm.helpers import paths
from duckterm.review import git as review_git

Event = dict[str, Any]
# The record keeps this many dirty file names; dirty_count has the total.
MAX_DIRTY_FILES = 200


@dataclass
class Checkpoint:
    id: str
    session_key: str
    label: str
    summary: str
    record: dict[str, Any]
    # The rendered markdown text; the caller writes it AFTER inserting the row
    # (so a crash can't orphan a file). markdown_path is set by the writer to a
    # path relative to DUCKTERM_HOME/checkpoints/.
    markdown: str
    markdown_path: str | None = None
    created_at: int = field(default=0)


def _extract(events: list[Event]) -> dict[str, Any]:
    """Pull prompts, commands run, changed files, and tool counts from a
    session's events."""
    prompts: list[str] = []
    commands: list[str] = []
    files: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    # PreToolUse and PostToolUse both fire for one Bash call; count the command
    # once (on PreToolUse) so a single run isn't recorded twice.
    for e in events:
        etype = e.get("event_type")
        if etype == USER_PROMPT_SUBMIT:
            text = str(e.get("prompt") or e.get("tool_input", {}).get("prompt") or "").strip()
            if text:
                prompts.append(text)
        if etype in (PRE_TOOL_USE, POST_TOOL_USE):
            tool = e.get("tool_name")
            if tool:
                tools[str(tool)] += 1
            tool_input = e.get("tool_input") or {}
            path = tool_input.get("file_path")
            if path:
                files[str(path)] += 1
            if etype == PRE_TOOL_USE and tool == "Bash":
                cmd = str(tool_input.get("command") or "").strip()
                if cmd:
                    commands.append(cmd)
    return {
        # Every human prompt, in order, untruncated — the checkpoint is a record.
        "prompts": prompts,
        # Every terminal command the agent ran, in order.
        "commands": commands,
        "files": [{"path": p, "edits": n} for p, n in files.most_common()],
        "tools": [{"tool": t, "count": n} for t, n in tools.most_common()],
        "event_count": len(events),
    }


def _owns_gitdir(root: Path, git: Callable[..., str]) -> bool:
    """A .git file can name another repository's git folder, whose branch
    and file names would then be recorded as this folder's. The git folder
    must be root/.git itself, or a linked worktree's or submodule's that
    points back at root."""
    gitdir = Path(git("rev-parse", "--absolute-git-dir")).resolve()
    if gitdir == (root / ".git").resolve():
        return True
    if not (root / ".git").is_file():
        return False
    try:  # a linked worktree's git folder names its .git file
        back = (gitdir / "gitdir").read_text().strip()
        if Path(back).resolve() == (root / ".git").resolve():
            return True
    except OSError:
        pass
    worktree = git("config", "--get", "core.worktree")  # a submodule's
    return bool(worktree) and (gitdir / worktree).resolve() == root


def _git_state(cwd: Path) -> dict[str, Any]:
    # A session can start in a subfolder; its repository is the nearest
    # folder up the physical path that holds a .git.
    root = next((p for p in [cwd.resolve(), *cwd.resolve().parents] if (p / ".git").exists()), None)
    if root is None:
        return {"git": False, "path": str(cwd)}

    # A session reports cwd and can write its .git/config, so git runs through
    # review/git, which runs none of the repository's programs and has a
    # timeout. Dirty files come from the index's stat data rather than `git
    # status`, which re-reads every stat-dirty file through a filter; a file
    # touched but unchanged is listed as dirty.
    def git(*args: str) -> str:
        try:
            return review_git.run(root, *args, timeout=5, launched_only=False).strip()
        except review_git.ReviewGitError:
            return ""

    # core.worktree or a gitdir file can point the repository at another
    # folder, such as $HOME, whose file names would land in the record.
    top = git("rev-parse", "--show-toplevel")
    if not top or Path(top).resolve() != root or not _owns_gitdir(root, git):
        return {"git": False, "path": str(cwd)}
    dirty = list(
        dict.fromkeys(
            [
                *git("diff-index", "--cached", "--name-only", "HEAD").splitlines(),
                *git("diff-files", "--name-only").splitlines(),
                *git("ls-files", "--others", "--exclude-standard").splitlines(),
            ]
        )
    )
    return {
        "git": True,
        "repo": root.name,
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty_files": dirty[:MAX_DIRTY_FILES],
        "dirty_count": len(dirty),
        "last_commit": git("log", "-1", "--oneline"),
    }


def build_checkpoint(
    *,
    session_key: str,
    label: str,
    cwd: Path,
    events: list[Event],
    intention: str,
    now_ms: int,
    since_ms: int = 0,
    transcript: list[dict[str, str]] | None = None,
) -> Checkpoint:
    """Capture a checkpoint over `events`. If `since_ms` is set (the previous
    checkpoint's time), the record also breaks out the work done *since then* so
    the summary describes the delta, not the whole session again. `transcript`
    is the agent's own conversation (role/text incl. its responses) when its
    runtime can read one — it sharpens the summary and is recorded for handoff."""
    activity = _extract(events)
    git = _git_state(cwd)
    new_events = [e for e in events if int(e.get("_ts", 0)) > since_ms] if since_ms else events
    new_activity = _extract(new_events) if since_ms else activity
    record = {
        "intention": intention,
        **activity,
        **git,
        "created_at": now_ms,
        "since_ms": since_ms,
        "turns": len(transcript or []),
        "new_since_last": {
            "prompts": new_activity["prompts"],
            "commands": new_activity["commands"],
            "files": new_activity["files"],
            "tools": new_activity["tools"],
            "event_count": new_activity["event_count"],
        },
    }
    summary = _mechanical_summary(
        intention, new_activity if since_ms else activity, git, transcript
    )
    markdown = _render_markdown(label, record, summary)
    return Checkpoint(
        id=uuid.uuid4().hex,
        session_key=session_key,
        label=label,
        summary=summary,
        record=record,
        markdown=markdown,
        markdown_path=None,  # set by write_markdown() after the row is inserted
        created_at=now_ms,
    )


def _mechanical_summary(
    intention: str,
    activity: dict[str, Any],
    git: dict[str, Any],
    transcript: list[dict[str, str]] | None = None,
) -> str:
    facts = (
        f"{activity['event_count']} events; "
        f"{len(activity['files'])} files changed; "
        f"tools: {', '.join(f'{t['count']}x {t['tool']}' for t in activity['tools'][:5]) or 'none'}"
    )
    if git.get("git"):
        facts += f"; on {git['repo']}@{git['branch']}"
    # Legacy render helper only. Production checkpoints reference the shared
    # progress revision; there is no independent checkpoint provider call.
    return f"{intention or 'Session'} — {facts}."


def _transcript_excerpt(transcript: list[dict[str, str]] | None, budget: int = 4000) -> str:
    """The tail of the conversation as `role: text` lines, capped at ~budget
    chars (most recent kept) so a long session doesn't blow the prompt."""
    if not transcript:
        return ""
    lines = [f"{r.get('role', '?')}: {r.get('text', '').strip()}" for r in transcript]
    out: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) > budget:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(reversed(out))


def _render_markdown(label: str, record: dict[str, Any], summary: str) -> str:
    """Render the checkpoint as markdown TEXT. Pure — no file I/O; the caller
    writes it (via write_markdown) only after the DB row is committed."""

    if record.get("summary_ref"):
        # A marker export is a readable summary and pointers, not a growing copy
        # of all prompts, commands and tools. Original records remain retained.
        return (
            f"# Checkpoint: {label}\n\n{summary}\n\n"
            f"Summary revision: {record['summary_ref']}\n\n"
            "Original history is recorded separately. Use `duckterm memory sources`, "
            '`duckterm memory search "query"`, and `duckterm memory read` to retrieve '
            "the exact conversation, summaries, checkpoints and artifacts.\n"
        )

    def bullets(items: list[str]) -> list[str]:
        return items if items else ["(none)"]

    delta = record.get("new_since_last") or {}
    since_lines: list[str] = []
    if record.get("since_ms"):
        since_lines = [
            "## Since the last checkpoint",
            f"{delta.get('event_count', 0)} events, "
            f"{len(delta.get('files', []))} files changed.",
            "",
            "### New prompts",
            *bullets([f"- {p}" for p in delta.get("prompts", [])]),
            "",
            "### New commands",
            *bullets([f"- `{c}`" for c in delta.get("commands", [])]),
            "",
        ]

    lines = [
        f"# Checkpoint: {label}",
        "",
        f"_{summary}_",
        "",
        "## Intent",
        record.get("intention") or "(none recorded)",
        "",
        *since_lines,
        "## All prompts this session",
        *bullets([f"- {p}" for p in record["prompts"]]),
        "",
        "## Commands run",
        *bullets([f"- `{c}`" for c in record["commands"]]),
        "",
        "## Files changed",
        *bullets([f"- {f['path']} ({f['edits']}x)" for f in record["files"]]),
        "",
        "## Tools",
        *bullets([f"- {t['count']}x {t['tool']}" for t in record["tools"]]),
        "",
        "## Git",
    ]
    if record.get("git"):
        lines += [
            f"- repo: {record['repo']}",
            f"- branch: {record['branch']}",
            f"- last commit: {record.get('last_commit') or '(none)'}",
            f"- uncommitted files: {record.get('dirty_count', len(record.get('dirty_files', [])))}",
        ]
    else:
        lines.append(f"- not a git repo ({record.get('path')})")
    return "\n".join(lines) + "\n"


def _checkpoints_root() -> Path:
    return paths.home() / "checkpoints"


def write_markdown(session_key: str, now_ms: int, text: str, checkpoint_id: str = "") -> str | None:
    """Write a checkpoint's markdown under DUCKTERM_HOME/checkpoints/<key>/ and
    return its path RELATIVE to that root (stored in the row so it survives a
    moved home). Called AFTER the DB row is inserted; returns None on write
    failure so the caller leaves markdown_path NULL rather than orphaning a row.
    Also refreshes latest.md for the session."""
    dest = _checkpoints_root() / session_key
    try:
        dest.mkdir(parents=True, exist_ok=True)
        suffix = "-" + checkpoint_id if checkpoint_id else ""
        name = f"checkpoint-{now_ms}{suffix}.md"
        (dest / name).write_text(text)
        (dest / "latest.md").write_text(text)
    except OSError:
        return None
    return f"{session_key}/{name}"


def markdown_dir(session_key: str) -> Path:
    """Where a session's checkpoint markdown lives — for the delete cascade."""
    return _checkpoints_root() / session_key


def load_record(markdown_path: str) -> str:
    """Read a checkpoint's markdown. `markdown_path` is relative to the
    checkpoints root; legacy absolute paths (from before the stable-root move)
    are still honored so old rows keep rendering."""
    p = Path(markdown_path)
    if not p.is_absolute():
        p = _checkpoints_root() / markdown_path
    return p.read_text() if p.is_file() else ""
