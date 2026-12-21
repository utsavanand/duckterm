"""The Harness contract: one adapter per agent, owning both halves.

  - drive   — launch/resume the agent, classify its state, read its transcript.
  - observe — where its hook config lives and how to merge/strip our entries so a
              watched session streams in. `hook_spec` is None for agents with no
              hook system (driven-only, e.g. the generic runtime).

The core never imports a concrete runtime — it loads whichever one a session
declares, via the registry in harnesses.py. The legacy alias `AgentRuntime` is
kept so existing drive-only callers don't need to change.
"""

import os
import re
import shlex
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from duckterm.runtimes.preparation import LaunchPreparation

if TYPE_CHECKING:
    from duckterm.persistence.history import HistoryStore

SessionState = Literal[
    "idle",
    "busy",
    "waiting",
    "unknown",
    "terminated",
    "stopped",
    "interrupted",
    "archived",
    "merged",
]

# States that are "at rest" — the session is finished or put away, so the sweeps
# and startup reconciliation skip it. Defined once here (beside SessionState);
# both the history store and the server import it. "interrupted" is the
# involuntary sibling of "stopped": the backing terminal died (reboot, crash,
# killed tmux) rather than the user pausing it — equally resumable, but the UI
# should say what actually happened.
AT_REST_STATES: tuple[SessionState, ...] = (
    "terminated",
    "stopped",
    "interrupted",
    "archived",
    "merged",
)


@dataclass(frozen=True)
class HookSpec:
    """An agent's observe half: where its hook config lives and how to merge/strip
    Duckterm's entries. Config-entry transports use `build`/`strip` on JSON;
    file-drop transports use `payload` and a marker plus saved content hash.
    Install/uninstall stay symmetric and refuse modified or unowned files.

    `global_rel` is the config path relative to the user home; `repo_rel` is
    relative to the project dir. Paths are resolved at call time (not import) so
    Path.home() is read live — tests can monkeypatch it."""

    global_rel: Path
    repo_rel: Path
    build: Callable[[dict[str, Any], str, str], dict[str, Any]] | None = None
    strip: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    transport: Literal["config-entry", "file-drop"] = "config-entry"
    payload: Callable[[], bytes] | None = None
    global_path: Callable[[], Path] | None = None
    config_env: str | None = None

    def path(
        self,
        *,
        global_scope: bool,
        project_dir: Path,
        environment: Mapping[str, str] | None = None,
    ) -> Path:
        if global_scope:
            env = os.environ if environment is None else environment
            if self.config_env and env.get(self.config_env):
                root = Path(env[self.config_env]).expanduser()
                if not root.is_absolute():
                    raise ValueError(f"{self.config_env} must be an absolute directory")
                return root / self.global_rel.name
            return self.global_path() if self.global_path else Path.home() / self.global_rel
        return project_dir / self.repo_rel


_DIM_SPAN = re.compile(r"\x1b\[2m.*?(?:\x1b\[(?:0|22)?m|$)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def prompt_line_rest(screen: str, marker: str, *, ignore_dim: bool) -> str | None:
    """Text typed after the last prompt marker on screen, or None when no
    prompt line is visible. With ignore_dim, dimmed spans (placeholders) are
    dropped before comparing."""
    for raw in reversed(screen.splitlines()):
        line = _DIM_SPAN.sub("", raw) if ignore_dim else raw
        plain = _ANSI.sub("", line).replace("\xa0", " ")
        if plain.lstrip().startswith(marker):
            return plain.lstrip()[len(marker) :].strip()
    return None


def plain_screen(screen: str) -> str:
    """A screen captured with escapes, as plain text, minus the dimmed text on
    an agent's input line. That dim text is a placeholder or a suggested next
    prompt; as plain text it read like an instruction the owner had typed."""
    rows = []
    for raw in screen.splitlines():
        plain = _ANSI.sub("", raw).replace("\xa0", " ")
        if plain.lstrip().startswith(("❯", "›")):
            plain = _ANSI.sub("", _DIM_SPAN.sub("", raw)).replace("\xa0", " ")
        rows.append(plain.rstrip())
    return "\n".join(rows)


class Harness(ABC):
    name: str
    requires_launch_preparation = False
    session_id_assignable = False
    turn_end_inbox_notice = False
    # Owner priority messages can be pinned into this agent's turn-end notice.
    # Declared only where that notice path is proven (contracts §1); others
    # show priority messages as "inbox only" rather than pretending.
    priority_delivery = False
    # The (event type, tool name) this agent's hooks report when it asks the
    # owner a question, which Oracle turns into a "choice" note. None means
    # its questions can't reach Oracle (contracts §1: declared, not absent).
    owner_prompt: tuple[str, str] | None = None
    # Whether the agent stops until that question is answered. Codex's is
    # async: the agent carries on and the question stays queued on screen.
    owner_prompt_blocks = True
    # An agent's observe half; None for driven-only agents (no hook system).
    hook_spec: HookSpec | None = None

    @abstractmethod
    def __init__(self, command: str) -> None: ...

    # The character that starts the agent's input line, for checking that a phone
    # reply landed there. None means unknown, and phone replies are never submitted.
    prompt_marker: str | None = None

    def prompt_is_empty(self, screen: str) -> bool:
        """Whether the visible screen (ANSI escapes intact) shows the agent's
        input box with nothing typed in it. Oracle pastes an inbox reminder
        only when this is True, so an unknown prompt layout must return False."""
        return False

    # Whether a permission request from this agent can be settled without the
    # owner (an auto-reviewer, an auto mode that still fires the event). If so,
    # Oracle only shows it once approval_prompt_visible confirms the agent is
    # actually asking on screen.
    auto_approves_requests = False

    def approval_prompt_visible(self, screen: str) -> bool:
        """Whether the screen shows the agent's own approval prompt."""
        return False

    def approval_keys(self, decision: str) -> bytes | None:
        """Keys that answer the on-screen approval prompt, or None if unknown."""
        return None

    @abstractmethod
    def launch_command(self, *, cwd: Path, session_key: str, initial_prompt: str) -> list[str]: ...

    def command_for_history(self, argv: list[str]) -> str:
        return shlex.join(argv)

    async def prepare_launch(
        self,
        *,
        cwd: Path,
        session_key: str,
        initial_prompt: str,
        env: dict[str, str],
        history: "HistoryStore | None",
    ) -> LaunchPreparation | None:
        """Optional two-phase preparation; ordinary harness launches stay synchronous."""
        return None

    async def prepare_recovery(
        self, *, cwd: Path, session_key: str, env: dict[str, str], history: "HistoryStore | None"
    ) -> LaunchPreparation | None:
        return None

    @abstractmethod
    def detect_state(self, recent_output: str) -> SessionState | None:
        """Return explicit output evidence, or None to preserve the current state."""
        ...

    @abstractmethod
    def tool_in(self, recent_output: str) -> str | None: ...

    @abstractmethod
    def locate_transcript(self, *, cwd: Path, session_id: str) -> Path | None: ...

    @abstractmethod
    def read_transcript(self, *, cwd: Path, session_id: str) -> list[dict[str, str]]:
        """The session's conversation as uniform {role, text} records (including
        the agent's own responses), newest-last. Empty when unavailable. Each
        runtime reads its native format (JSONL, SQLite, …)."""

    def iter_transcript(self, *, cwd: Path, session_id: str) -> Iterator[dict[str, str]]:
        """read_transcript's records; file-backed runtimes override this to hold
        one record at a time instead of the whole conversation."""
        yield from self.read_transcript(cwd=cwd, session_id=session_id)

    @abstractmethod
    def restore_command(self, *, cwd: Path, session_key: str) -> list[str]: ...

    def model_arguments(self, model: str) -> list[str]:
        raise ValueError("This harness does not support model selection")

    def can_resume_unambiguously(self, *, cwd: Path, recorded: str | None) -> bool:
        """Whether this exact recorded conversation can be resumed, without
        guessing by cwd or recency. Harnesses must explicitly prove support."""
        return False

    def find_resumable_id(self, *, cwd: Path, recorded: str | None) -> str | None:
        """A conversation id restore_command can actually resume: the recorded
        one if its transcript still exists, else the harness's best fallback
        (typically the newest transcript for this cwd). None — the default, for
        harnesses with no native resume — means relaunch fresh."""
        return None

    def messages(self, *, cwd: Path, session_id: str | None) -> list[dict[str, object]]:
        """Structured records for the Messages view: {id, role, blocks}, where a
        block is text / tool_use / tool_result (see claude_code.parse_messages).
        Harnesses without a structured transcript return [] — the view is
        simply unavailable for them."""
        return []

    def messages_response(self, *, cwd: Path, session_id: str | None) -> bytes | None:
        """Optional immutable cached Messages JSON, including stable message keys."""
        return None


AgentRuntime = Harness
