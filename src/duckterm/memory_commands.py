"""Commands an agent ran, placed among a chunk's messages for running memory.

Deploy and test setup often live only in commands: in a Nourish session the
deploy script ran 27 times and appeared in no message (2026-11-29). Shown on
their own, a writer guessed their purpose ("deploy = git push"); shown in place
after the agent's "I'm deploying", it named the procedure correctly. Reads,
edits, loops and DuckTerm's own commands are left out; secret values never
leave this module.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_COMMAND_CHARS = 300
COMMAND_BYTES = 8000
# Longer lines are Codex compaction copies of the conversation; they repeat calls.
MAX_LINE_BYTES = 4_000_000
# Inspection, editing and process plumbing: they say how the agent looked
# around, not how the project is built, tested or deployed.
NOT_ROUTINE = {
    "awk", "cat", "cd", "cut", "date", "diff", "du", "echo", "file", "find", "grep",
    "head", "jq", "kill", "ls", "lsof", "nl", "open", "pkill", "printf", "ps", "pwd",
    "rg", "sed", "sleep", "sort", "stat", "tail", "test", "tr", "tree", "true", "uniq",
    "wc", "which", "apply_patch", "duckterm",
}  # fmt: skip
GIT_KEPT = {"push"}
_LOOP = re.compile(r"\b(?:for|while|until)\b.*\bdo\b|\$\(seq\b")
# DuckTerm's own state and an agent's scratch space are not the project's setup.
_PRIVATE = re.compile(r"\.duckterm/|scratchpad\b|/tasks/[a-z0-9]+\.output")
# Output plumbing varies run to run; the command itself is what recurs.
_PLUMBING = re.compile(
    r"\s*(?:;\s*echo\s+\"?[^\"]*\$\?\"?|\|\s*(?:tail|head)\b[^|;&]*|\d?>>?\s*\S+|2>&1)\s*$"
)
_JS_CMD = re.compile(r'\bcmd\s*:\s*("(?:[^"\\]|\\.)*")')
_EXIT = re.compile(r'exit_code\\?"?\s*:\s*(-?\d+)|Process exited with code (-?\d+)')


def routine_kind(command: str) -> bool:
    if "<<" in command or "--help" in command or re.search(r"\bpython3?\s+-(\s|$)", command):
        return False  # inline scripts are edits and one-off probes
    if _LOOP.search(command) or _PRIVATE.search(command):
        return False
    words = command.split()
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=\S*", words[0]):
        words = words[1:]  # leading environment assignments
    if not words:
        return False
    first = Path(words[0]).name
    if first == "git":
        verb = next((w for w in words[1:] if not w.startswith("-")), "")
        return verb in GIT_KEPT
    return first not in NOT_ROUTINE


def _normalized(command: str) -> str:
    command = re.sub(r"^\s*cd\s+\S+\s*&&\s*", "", command.strip())
    command = re.sub(r"\s+", " ", command)
    while (stripped := _PLUMBING.sub("", command)) != command:
        command = stripped
    return command


def _ms(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _lines(path: Path, limit: int | None) -> Iterator[bytes]:
    """Lines within the retained extent; Codex compaction copies are skipped."""
    remaining = -1 if limit is None else limit

    def read(stream: Any) -> bytes:
        nonlocal remaining
        size = MAX_LINE_BYTES + 1 if remaining < 0 else min(remaining, MAX_LINE_BYTES + 1)
        raw: bytes = stream.readline(size)
        if remaining > 0:
            remaining -= len(raw)
        return raw

    with path.open("rb") as stream:
        while remaining != 0 and (raw := read(stream)):
            if len(raw) <= MAX_LINE_BYTES:
                yield raw
                continue
            while not raw.endswith(b"\n") and remaining != 0 and (raw := read(stream)):
                pass


def _codex_commands(kind: str, payload: dict[str, Any]) -> list[str]:
    given = payload.get("input") or payload.get("arguments") or ""
    if kind == "custom_tool_call" and isinstance(given, str):
        commands = []
        for match in _JS_CMD.finditer(given):
            try:
                commands.append(json.loads(match.group(1)))
            except ValueError:
                continue
        return commands
    if kind == "function_call" and payload.get("name") in {"exec_command", "shell"}:
        try:
            args = json.loads(given) if isinstance(given, str) else given
        except ValueError:
            return []
        command = args.get("cmd") or args.get("command") if isinstance(args, dict) else None
        if isinstance(command, list):
            command = command[-1] if command else None
        return [command] if isinstance(command, str) else []
    return []


def runs(path: Path, runtime: str, limit: int | None = None) -> Iterator[tuple[str, int, bool]]:
    """(command, ms, succeeded) for each command in a native transcript."""
    pending: dict[str, tuple[list[str], int]] = {}
    for raw in _lines(path, limit):
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(obj, dict):
            continue
        at = _ms(obj.get("timestamp"))
        if runtime == "claude-code":
            content = (obj.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use" and block.get("name") == "Bash" and at:
                    command = (block.get("input") or {}).get("command")
                    if isinstance(command, str):
                        pending[str(block.get("id"))] = ([command], at)
                elif block.get("type") == "tool_result":
                    found = pending.pop(str(block.get("tool_use_id")), None)
                    if found:
                        yield found[0][0], found[1], block.get("is_error") is not True
        elif runtime == "codex" and obj.get("type") == "response_item":
            payload = obj.get("payload") or {}
            kind = str(payload.get("type"))
            if kind in {"custom_tool_call", "function_call"} and at:
                if commands := _codex_commands(kind, payload):
                    pending[str(payload.get("call_id"))] = (commands, at)
            elif kind in {"custom_tool_call_output", "function_call_output"}:
                found = pending.pop(str(payload.get("call_id")), None)
                if found:
                    output = payload.get("output")
                    text = output if isinstance(output, str) else json.dumps(output)
                    codes = [int(a or b) for a, b in _EXIT.findall(text)]
                    ok = "Script failed" not in text[:200] and not any(codes)
                    for command in found[0]:
                        yield command, found[1], ok


def _raw(key: str, source: dict[str, Any]) -> tuple[Path | None, int | None]:
    """The raw transcript: a retained copy if one exists, else the live file.

    Checkpoints now retain parsed records only, which drop Codex's command
    calls. The live file is read up to the span's last record time, so later
    commands never leak into an earlier span.
    """
    from duckterm import memory_sources
    from duckterm.core.session_api import APIError

    if source.get("snapshot"):
        try:
            return memory_sources.snapshot_file(key, source["snapshot"])
        except APIError:
            pass
    # A recorded path may be the parsed .records copy, which has no commands.
    recorded = source.get("path")
    if isinstance(recorded, str) and recorded.endswith(".jsonl") and Path(recorded).is_file():
        return Path(recorded), None
    return memory_sources.native_path({**source, "path": None}), None


# Allowlist, not a denylist (security review of #596): a denylist missed
# mysql -phunter2, curl -u admin:pw, AWS and Google keys, webhook URLs and
# header values. Kept: the program and subcommand words, flags without their
# values, plain lowercase words, paths and package names, and shell operators.
_WORD = re.compile(r"[a-z][a-z-]{0,23}")
# Paths count as safe only when anchored (/ ./ ../ ~/) or all lowercase, and a
# lowercase one that starts with a host name is a schemeless URL. A looser
# pattern kept tokens and webhook paths verbatim (security review of #596).
_PATH = re.compile(
    r"\.{1,2}|(?:\.{1,2}/|~/|/)[\w.@/+-]*|[a-z0-9_.-]+(?:/[a-z0-9_.@-]+)+(?:::[A-Za-z_]\w*)*"
    r"|[a-z0-9_.-]+/"
    r"|@[a-z0-9_.-]+/[a-z0-9_.-]+(?:@[\w.-]+)?"
)
_HOST = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}")
# One path segment that looks like a key: a known prefix, long and mixed, or
# short with upper, lower and digits (/run/secrets/Pa55w0rdXyZ).
_KEY_SEGMENT = re.compile(
    r"(?:AKIA|ASIA|AIza|xox[abposr]-|ghp_|gho_|ghs_|github_pat_|glpat-|sk-|hooks\.slack)\S*"
    r"|(?=[^/]*\d)(?=[^/]*[A-Za-z])[^/]{20,}"
    r"|(?=[^/]*\d)(?=[^/]*[a-z])(?=[^/]*[A-Z])[^/]{8,}"
)
_OPERATOR = re.compile(r"\|\|?|&&?|;|[0-9]?>>?|<|2>&1|--")
# An env assignment names a variable in upper or snake case. Anything else
# ending in "=" (base64, a key followed by =x) is a value (security review).
_ASSIGNMENT = re.compile(r"(?:[A-Z_][A-Z0-9_]*|[a-z_][a-z0-9_]*)=.*", re.S)
_SECRET_WORD = re.compile(
    r"secret|passw|passphrase|token|(?:api|access|client)[-_]?key|credential|auth|private|bearer",
    re.I,
)
# Single-letter flags that carry a secret in mysql, curl, redis-cli, sshpass...
_SECRET_SHORT = re.compile(r"-[pkuaHdP]")  # -P: zip's password
_SECRET_LONG = re.compile(r"--(?:key|user|header|data|cookie|body|pass|pw|pwd)")
# In these programs a short flag is a port, upstream, app or tag, never a
# password, and a short lowercase value after it is kept (docker login aside).
_PLAIN_SHORT_FLAGS = frozenset(
    "git docker ssh scp rsync pip pip3 npm npx yarn pnpm make terraform fly flyctl "
    "xcodebuild kubectl pytest python python3 uv cargo go gh tar grep rg".split()
)
# A value after a flag that isn't secret: a region, port mapping, app or tag.
# Mixed case is kept only as a CamelCase name (-scheme Ducky).
_PLAIN_VALUE = re.compile(
    r"[a-z][a-z-]*[0-9]{0,2}|[0-9]{1,5}(?::[0-9]{1,5}){0,2}|(?:[A-Z][a-z]+){1,4}"
    r"|[a-z][a-z0-9_.-]*:(?:[a-z][a-z-]*|v?[0-9]+(?:\.[0-9]+)*(?:-[a-z]+)?)"
)
# Positional values kept anywhere: file names, script names (test:unit), image
# tags (nginx:1.25) and package versions (react@18.3.1).
_PLAIN_ARG = re.compile(
    r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.[a-z]{1,5}|[a-z][a-z-]*:[a-z][a-z-]*"
    r"|[a-z][a-z0-9_.-]*:v?[0-9]+(?:\.[0-9]+)*(?:-[a-z]+)?"
    r"|[a-z0-9_.-]+@[~^]?[0-9]+(?:\.[0-9x*]+)*(?:-[a-z0-9.]+)?"
)
# A short subcommand right after the program: aws s3, aws ec2.
_SUBCOMMAND = re.compile(r"[a-z][a-z0-9]{1,3}")
_METHOD = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


def _safe_path(token: str) -> str:
    """A path as kept, or <value> when any segment looks like a key."""
    if any(_KEY_SEGMENT.fullmatch(part) for part in token.split("/") if part):
        return "<value>"
    head, _, rest = token.partition("/")
    if token[0] not in "/.~@" and _HOST.fullmatch(head):
        return head + ("/<value>" if rest else "")
    return token


def _url(token: str) -> str:
    """scheme://host with the userinfo, path and query dropped."""
    scheme, rest = token.split("://", 1)
    # A password may hold "/" or "@", so the host follows the LAST "@";
    # splitting on "/" first leaked postgres://admin:hun/ter2@db (review).
    host = rest.rsplit("@", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    if not re.fullmatch(r"[a-z][a-z0-9+.-]{0,15}", scheme):
        scheme = "<value>"
    if not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", host) or _KEY_SEGMENT.fullmatch(host):
        host = "<value>"
    return f"{scheme}://{host}" + ("/<value>" if len(host) < len(rest) else "")


def scrub(command: str) -> str:
    """The command's shape with every argument value that is not plainly safe removed."""
    import shlex

    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return command.split(" ", 1)[0] + " <unparsed>"
    out: list[str] = []
    hide_next = False
    # After a secret word (gh secret set, aws_secret_access_key), every flag's
    # value is hidden too: --body and -a carried secrets past the allowlist.
    secret_context = False
    program: str | None = None
    plain_flags = False
    after_flag = False
    previous_was_program = False
    for token in tokens:
        if hide_next:
            out.append("<value>")
            hide_next = after_flag = False
            continue
        value_of_flag, after_flag = after_flag, False
        if _OPERATOR.fullmatch(token):
            out.append(token)
            secret_context = plain_flags = False
            program = None
            continue
        is_subcommand = previous_was_program
        is_program = program is None and not _ASSIGNMENT.fullmatch(token)
        previous_was_program = is_program
        if is_program:
            program = token.rsplit("/", 1)[-1]
            plain_flags = program in _PLAIN_SHORT_FLAGS
        elif program == "docker" and token == "login":
            plain_flags = False
        if _ASSIGNMENT.fullmatch(token) and not _KEY_SEGMENT.fullmatch(token.split("=", 1)[0]):
            out.append(token.split("=", 1)[0] + "=<value>")
        elif token.startswith("-") and len(token) > 1:
            flag = token.split("=", 1)[0]
            single = not flag.startswith("--")
            if single and plain_flags and re.fullmatch(r"-[A-Za-z][A-Za-z0-9-]{0,23}", flag):
                pass  # -j8, -auto-approve, -scheme: no attached secret here
            elif single and len(flag) > 2:
                flag = flag[:2]  # -phunter2 is -p with an attached value
            out.append(flag + ("=<value>" if "=" in token else ""))
            secret = bool(_SECRET_WORD.search(flag) or _SECRET_LONG.fullmatch(flag))
            if single and len(flag) == 2 and not plain_flags:
                secret = secret or bool(_SECRET_SHORT.fullmatch(flag))
            whole = "=" not in token and len(flag) == len(token)
            hide_next = whole and (secret_context or secret)
            after_flag = whole and not hide_next
        elif "://" in token:
            out.append(_url(token))
        elif (
            token in _METHOD
            or _WORD.fullmatch(token)
            or (is_program and re.fullmatch(r"[a-z][a-z0-9_.+-]{0,23}", token))
            or (is_subcommand and _SUBCOMMAND.fullmatch(token))
        ):
            out.append(token)
        elif _PATH.fullmatch(token):
            out.append(_safe_path(token))
        elif not _SECRET_WORD.search(token) and (
            _PLAIN_ARG.fullmatch(token)
            or (value_of_flag and not secret_context and _PLAIN_VALUE.fullmatch(token))
        ):
            out.append(token)
        else:
            out.append("<value>")
        if not token.startswith("-") and "=" not in token and _SECRET_WORD.search(token):
            secret_context = True
            # gh auth login: a subcommand word, not a credential's name.
            hide_next = not (plain_flags and _WORD.fullmatch(token))
    return " ".join(out)


def in_window(
    key: str, sources: list[dict[str, Any]], rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Commands run between a chunk's first and last record, oldest first."""
    from duckterm.core.session_api import APIError

    stamps = [r["at"] for r in rows if isinstance(r.get("at"), int)]
    if not stamps:
        return []
    used = {r["source"] for r in rows}
    found: list[dict[str, Any]] = []
    for source in sources:
        if source.get("id") not in used or source.get("runtime") not in {"claude-code", "codex"}:
            continue
        try:
            path, limit = _raw(key, source)
            if path is None:
                continue
            for command, at, ok in runs(path, source["runtime"], limit):
                command = _normalized(command)
                if min(stamps) <= at <= max(stamps) and routine_kind(command):
                    found.append({"at": at, "ok": ok, "text": scrub(command)})
        except (OSError, ValueError, APIError):
            continue  # optional evidence: the chunk is read without it
    found.sort(key=lambda c: c["at"])
    kept: list[dict[str, Any]] = []
    size = 0
    for entry in found:
        if len(entry["text"]) > MAX_COMMAND_CHARS:
            entry["text"] = entry["text"][:MAX_COMMAND_CHARS] + " […]"
        size += len(json.dumps(entry, ensure_ascii=False).encode())
        if size > COMMAND_BYTES:
            break
        kept.append(entry)
    return kept
