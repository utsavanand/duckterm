"""The GitHub Copilot CLI runtime. Like Codex, Copilot is hook-driven for state
(see agents/hooks_install.py), but unlike the JSONL agents it stores its
conversation in a SQLite database at ~/.copilot/session-store.db — a `turns`
table with user_message + assistant_response per turn. That's the cleanest
transcript source of the three, so read_transcript reads it directly.
"""

import re
import shlex
import sqlite3
from pathlib import Path

from duckterm.agents.hooks_install import copilot_build, copilot_strip
from duckterm.runtimes.base import Harness, HookSpec, SessionState, prompt_line_rest

_WORKING = re.compile(r"(working|thinking|running|generating)", re.IGNORECASE)
_WAITING = re.compile(r"(allow|approve|\(y/n\)|continue\?)", re.IGNORECASE)


class CopilotRuntime(Harness):
    session_id_assignable = True
    name = "copilot"
    prompt_marker = "❯"
    # Copilot CLI 1.0.62: preToolUse carries toolArgs {message, requestedSchema}
    # and the agent waits for the answer.
    owner_prompt = ("PreToolUse", "ask_user")
    hook_spec = HookSpec(
        global_rel=Path(".copilot") / "hooks" / "duckterm.json",
        repo_rel=Path(".github") / "hooks" / "duckterm.json",
        build=copilot_build,
        strip=copilot_strip,
    )

    def __init__(self, command: str = "copilot") -> None:
        self._argv = shlex.split(command)

    def launch_command(self, *, cwd: Path, session_key: str, initial_prompt: str) -> list[str]:
        argv = list(self._argv)
        if initial_prompt:
            argv += ["-p", initial_prompt]
        return argv

    def prompt_is_empty(self, screen: str) -> bool:
        # Copilot CLI's input box is a "❯" line between two rules, like
        # Claude Code's. Checked on Copilot CLI 1.0.62, 2026-09-26.
        return prompt_line_rest(screen, "❯", ignore_dim=True) == ""

    def detect_state(self, recent_output: str) -> SessionState | None:
        for line in reversed(recent_output.splitlines()):
            if _WAITING.search(line):
                return "waiting"
            if _WORKING.search(line):
                return "busy"
        return None

    def tool_in(self, recent_output: str) -> str | None:
        return None

    def locate_transcript(self, *, cwd: Path, session_id: str) -> Path | None:
        db = Path.home() / ".copilot" / "session-store.db"
        return db if db.exists() else None

    def read_transcript(self, *, cwd: Path, session_id: str) -> list[dict[str, str]]:
        db = self.locate_transcript(cwd=cwd, session_id=session_id)
        if db is None:
            return []
        # Read-only connection so we never disturb Copilot's own DB.
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        except sqlite3.Error:
            return []
        try:
            rows = conn.execute(
                "SELECT user_message, assistant_response FROM turns "
                "WHERE session_id = ? ORDER BY turn_index",
                (session_id,),
            ).fetchall()
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        records: list[dict[str, str]] = []
        for user_message, assistant_response in rows:
            if user_message:
                records.append({"role": "user", "text": str(user_message)})
            if assistant_response:
                records.append({"role": "assistant", "text": str(assistant_response)})
        return records

    def restore_command(self, *, cwd: Path, session_key: str) -> list[str]:
        return [*self._argv, f"--resume={session_key}"]

    def find_resumable_id(self, *, cwd: Path, recorded: str | None) -> str | None:
        # Copilot resumes only by its own session id; the session-store has no
        # per-cwd index to fall back on.
        return recorded or None
