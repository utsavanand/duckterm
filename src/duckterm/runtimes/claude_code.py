"""The Claude Code runtime: the richest adapter, because Claude emits structured
hook events and writes a JSONL transcript.

Two things this adds over the generic runtime:

1. Transcript location + parsing. Claude writes the session transcript to
   ~/.claude/projects/<slug>/<session_id>.jsonl, where <slug> is the cwd with
   every non-alphanumeric char turned into a dash (see project_slug). Locating
   and parsing it gives the summarizer the real conversation, not just the PTY log.

2. State from hook events rather than scraped output. In practice Claude Code's
   hooks POST events straight to /events (the claude-code ingest adapter), so the
   server already classifies state via derive_state. detect_state here is only a
   fallback for when this runtime is PTY-supervised without hooks wired.

This is the one place we consciously special-case a single agent (design §4.1);
every other runtime path stays generic.
"""

import json
import os
import re
import shlex
from collections.abc import Iterable, Iterator
from pathlib import Path

from duckterm.agents.hooks_install import claude_style_build, claude_style_strip
from duckterm.runtimes import transcript_lines
from duckterm.runtimes.base import Harness, HookSpec, SessionState, prompt_line_rest
from duckterm.runtimes.message_cache import MessageCache, unavailable_response

MAX_PROJECT_DIRECTORIES = 2000


def relocated_transcript(cwd: Path, session_id: str) -> Path | None:
    """Find one exact ID outside its current project; never choose by recency."""
    from duckterm.conversation_files import excerpts

    root = Path.home() / ".claude" / "projects"
    try:
        if root.resolve() != root.absolute():
            return None
        found: Path | None = None
        with os.scandir(root) as entries:
            for count, entry in enumerate(entries, 1):
                if count > MAX_PROJECT_DIRECTORIES:
                    return None  # An incomplete search cannot prove uniqueness.
                if not entry.is_dir(follow_symlinks=False):
                    continue
                candidate = Path(entry.path) / f"{session_id}.jsonl"
                if not candidate.is_file():
                    continue
                if found is not None:
                    return None
                found = candidate
        if found and excerpts(
            found, "claude-code", str(cwd.resolve()), False, expected_native_id=session_id
        ):
            return found
    except OSError:
        pass
    return None


def project_slug(cwd: Path) -> str:
    """The ~/.claude/projects/ directory name Claude derives from a cwd. Claude
    replaces EVERY non-alphanumeric char with a dash — not just `/`. So `.` and
    `_` become dashes too: `/Users/a/.duckterm/x` -> `-Users-a--duckterm-x`
    (note the double dash). A naive `.replace("/", "-")` kept the dot and looked
    in a directory that never existed, breaking transcript lookup / conversation
    fork for every worktree under ~/.duckterm/."""
    return re.sub(r"[^a-zA-Z0-9]", "-", str(cwd.resolve()))


class ClaudeCodeRuntime(Harness):
    session_id_assignable = True
    name = "claude-code"
    prompt_marker = "❯"
    turn_end_inbox_notice = True
    priority_delivery = True
    owner_prompt = ("PermissionRequest", "AskUserQuestion")
    hook_spec = HookSpec(
        global_rel=Path(".claude") / "settings.json",
        repo_rel=Path(".claude") / "settings.json",
        build=claude_style_build,
        strip=claude_style_strip,
        config_env="CLAUDE_CONFIG_DIR",
    )

    def __init__(self, command: str = "claude") -> None:
        self._argv = shlex.split(command)

    def launch_command(self, *, cwd: Path, session_key: str, initial_prompt: str) -> list[str]:
        argv = list(self._argv)
        if initial_prompt:
            argv += [initial_prompt]
        return argv

    def detect_state(self, recent_output: str) -> SessionState | None:
        # The editable input arrow stays visible during active turns and at idle.
        # It is not a request for the owner. Hooks drive activity and approvals;
        # retain only the existing explicit dialog fallback here.
        if "│ Do you want" in recent_output:
            return "waiting"
        return None

    def tool_in(self, recent_output: str) -> str | None:
        return None

    def prompt_is_empty(self, screen: str) -> bool:
        # The input box is a line starting with "❯" between two rules. Claude
        # often shows a dimmed suggested next prompt there; typed text is not dim.
        return prompt_line_rest(screen, "❯", ignore_dim=True) == ""

    def locate_transcript(self, *, cwd: Path, session_id: str) -> Path | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", session_id):
            return None
        slug = project_slug(cwd)
        path = Path.home() / ".claude" / "projects" / slug / f"{session_id}.jsonl"
        return path if path.is_file() else relocated_transcript(cwd, session_id)

    def latest_transcript(self, *, cwd: Path) -> Path | None:
        """Newest transcript for directory-level discovery, never session identity."""
        slug = project_slug(cwd)
        proj = Path.home() / ".claude" / "projects" / slug
        if not proj.is_dir():
            return None
        files = sorted(proj.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        return files[0] if files else None

    def read_transcript(self, *, cwd: Path, session_id: str) -> list[dict[str, str]]:
        path = self.locate_transcript(cwd=cwd, session_id=session_id)
        return parse_transcript(path) if path else []

    def iter_transcript(self, *, cwd: Path, session_id: str) -> Iterator[dict[str, str]]:
        path = self.locate_transcript(cwd=cwd, session_id=session_id)
        if path:
            yield from iter_transcript(path)

    def messages(self, *, cwd: Path, session_id: str | None) -> list[dict[str, object]]:
        # A shared directory never identifies a conversation.
        path = self.locate_transcript(cwd=cwd, session_id=session_id) if session_id else None
        return _MESSAGE_CACHE.read(path) if path else []

    def messages_response(self, *, cwd: Path, session_id: str | None) -> bytes:
        path = self.locate_transcript(cwd=cwd, session_id=session_id) if session_id else None
        return (
            _MESSAGE_CACHE.response(path, self.name, session_id)
            if path
            else unavailable_response(session_id)
        )

    def restore_command(self, *, cwd: Path, session_key: str) -> list[str]:
        return [*self._argv, "--resume", session_key]

    def model_arguments(self, model: str) -> list[str]:
        return ["--model", model]

    def can_resume_unambiguously(self, *, cwd: Path, recorded: str | None) -> bool:
        return bool(recorded and self.locate_transcript(cwd=cwd, session_id=recorded))

    def find_resumable_id(self, *, cwd: Path, recorded: str | None) -> str | None:
        # Never substitute a peer's conversation in the same directory.
        return recorded if self.can_resume_unambiguously(cwd=cwd, recorded=recorded) else None


def parse_transcript(path: Path) -> list[dict[str, str]]:
    """Yield {role, text} records from a Claude JSONL transcript. Tolerates the
    several message shapes Claude has used (string content, or a list of content
    blocks with text parts); skips lines it can't read rather than failing."""
    records = (_record(line) for line in path.read_text().splitlines())
    return [record for record in records if record]


def iter_transcript(path: Path) -> Iterator[dict[str, str]]:
    """parse_transcript's records, holding one line at a time. Any line can be
    a message, so one over the memory reader's bound fails explicitly. Invalid
    UTF-8 is replaced, as the memory reader does, rather than failing the read."""
    from duckterm.memory_sources import MAX_LINE_BYTES

    for line in transcript_lines.iter_lines(path, max_bytes=MAX_LINE_BYTES):
        if isinstance(line, transcript_lines.Oversized):
            raise transcript_lines.RecordTooLarge(f"Conversation record of {line.size} bytes")
        record = _record(line)
        if record:
            yield record


def _record(line: str) -> dict[str, str] | None:
    if not line.strip():
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    message = obj.get("message", obj)
    role = message.get("role")
    text = _extract_text(message.get("content"))
    return {"role": str(role), "text": text} if role and text else None


def _extract_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and "text" in block
        ]
        return "\n".join(parts)
    return ""


def transcript_stats(path: Path) -> dict[str, object]:
    """Live stats from the transcript's tail (256KB — transcripts grow to many
    MB and the latest assistant record is always near the end):

      context_tokens — prompt size of the last assistant call (input + cache
        read + cache creation). The "compact soon" signal: grows with the
        conversation, resets when the user compacts.
      model — the model id of the last assistant call ("<synthetic>" records,
        e.g. local command echoes, don't count).
    """
    stats: dict[str, object] = {"context_tokens": None, "model": None}
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 256_000))
            tail = fh.read().decode(errors="replace")
    except OSError:
        return stats
    for line in reversed(tail.splitlines()):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict) or obj.get("type") != "assistant":
            continue
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        model = message.get("model")
        if (
            stats["model"] is None
            and isinstance(model, str)
            and model
            and not model.startswith("<")
        ):
            stats["model"] = model
        usage = message.get("usage")
        if not isinstance(usage, dict):
            continue
        try:
            counts = [
                int(usage.get(k) or 0)
                for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            ]
        except (TypeError, ValueError, OverflowError):
            continue
        if any(count < 0 for count in counts):
            continue
        total = sum(counts)
        if stats["context_tokens"] is None and total:
            stats["context_tokens"] = total
        if stats["context_tokens"] is not None and stats["model"] is not None:
            break
    return stats


def context_tokens(path: Path) -> int | None:
    """The current context size alone — see transcript_stats."""
    tokens = transcript_stats(path)["context_tokens"]
    return int(tokens) if isinstance(tokens, int) else None


# Record types in the JSONL that carry an actual conversation message. Everything
# else (mode, permission-mode, file-history-snapshot, ai-title, attachment, …) is
# bookkeeping the structured view skips.
_MESSAGE_TYPES = {"user", "assistant"}


def parse_messages(path: Path) -> list[dict[str, object]]:
    """Structured records for the HTML/pagination views — unlike parse_transcript
    (which flattens to {role, text} for the summarizer), this keeps each message's
    IDENTITY and its ordered content BLOCKS, so the UI can render, paginate, and
    anchor annotations to a specific block.

    Each record: {id, role, blocks: [...]}. A block is one of:
      {type: "text", text}
      {type: "tool_use", name, input}
      {type: "tool_result", text}
    `id` is the record's line index (stable for a given transcript), used as the
    annotation anchor.
    """
    return _parse_message_lines(path.read_text(errors="replace").splitlines(), 0)


def _parse_message_lines(lines: Iterable[str], start: int) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for i, line in enumerate(lines, start):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") not in _MESSAGE_TYPES:
            continue
        # Claude Code also records SYSTEM-INJECTED turns as user messages:
        # background task notifications (promptSource "system") and hook
        # context/reminders (isMeta). Rendering those as "you" is wrong, and
        # they'd anchor the latest-reply view on a machine-generated turn.
        # Real typed prompts carry promptSource "typed"/"queued"; older
        # transcripts have no marker, so only explicit system markers skip.
        if obj.get("isMeta") or obj.get("promptSource") == "system":
            continue
        message = obj.get("message", obj)
        role = message.get("role")
        blocks = _blocks(message.get("content"))
        # Slash-command records (/compact, /config …) are user-role turns whose
        # text is machine markup like <local-command-stdout>…; they carry no
        # promptSource marker, so filter by the tag itself.
        if role == "user" and blocks and blocks[0].get("type") == "text":
            first = str(blocks[0].get("text", "")).lstrip()
            if first.startswith(("<local-command-", "<command-")):
                continue
        if role and blocks:
            records.append({"id": i, "role": str(role), "blocks": blocks})
    return records


def _blocks(content: object) -> list[dict[str, object]]:
    """Normalize a message's content into ordered render blocks."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if not isinstance(content, list):
        return []
    out: list[dict[str, object]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        bt = block.get("type")
        if bt == "text" and block.get("text"):
            out.append({"type": "text", "text": block["text"]})
        elif bt == "tool_use":
            out.append(
                {"type": "tool_use", "name": block.get("name", "tool"), "input": block.get("input")}
            )
        elif bt == "tool_result":
            out.append({"type": "tool_result", "text": _extract_text(block.get("content"))})
    return out


_MESSAGE_CACHE = MessageCache(_parse_message_lines)
