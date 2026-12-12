"""Check repo: the test command an autopilot's tests step could run, read
from the code repository's own files (its CI workflows first, then the
project files), so the owner picks one instead of typing it. Read through the
GitHub API; nothing is cloned or run.
"""

import base64
import json
import re
import urllib.parse

from duckterm.autopilot.github_watch import Get

# A CI step's `run:` line that runs tests: the command the project trusts.
_TEST_RUN = re.compile(
    r"^\s*(?:-\s*)?run:\s*(?P<cmd>[^|>\n#][^\n#]*?(?:\bpytest\b|\bnpm (?:run )?test\b|"
    r"\byarn test\b|\bpnpm (?:run )?test\b|\bgo test\b|\bcargo test\b|\bswift test\b|"
    r"\bmake test\b|\bvitest\b|\bjest\b|\btox\b|\bnox\b|\bunittest\b|\brspec\b|"
    r"\bdotnet test\b|\bgradlew? test\b|\bmvn\b[^\n#]*\btest\b|\bphpunit\b|"
    r"\bbun test\b|\bdeno test\b)[^\n#]*)",
    re.M,
)
MAX_CANDIDATES = 8
MAX_COMMAND = 300


def check(get: Get, repo: str) -> list[dict[str, str]]:
    """Test commands for `repo`, most trusted first: [{command, source}]."""
    found: list[dict[str, str]] = []
    listing = get(f"/repos/{repo}/contents/.github/workflows")
    for f in listing if isinstance(listing, list) else []:
        name = str(f.get("name") or "")
        if name.lower().endswith((".yml", ".yaml")):
            text = _read(get, repo, f".github/workflows/{name}")
            for m in _TEST_RUN.finditer(text or ""):
                found.append({"command": m["cmd"].strip(), "source": f".github/workflows/{name}"})
    package = _read(get, repo, "package.json")
    try:
        scripts = (json.loads(package) if package else {}).get("scripts") or {}
    except (ValueError, AttributeError):
        scripts = {}
    if isinstance(scripts, dict) and scripts.get("test"):
        found.append({"command": "npm test", "source": "package.json"})
    pyproject = _read(get, repo, "pyproject.toml") or ""
    if "[tool.pytest" in pyproject or "pytest" in pyproject:
        found.append({"command": "python -m pytest -q", "source": "pyproject.toml"})
    makefile = _read(get, repo, "Makefile") or ""
    if re.search(r"^test\s*:", makefile, re.M):
        found.append({"command": "make test", "source": "Makefile"})
    out: list[dict[str, str]] = []
    for c in found:
        if len(c["command"]) <= MAX_COMMAND and c["command"] not in {o["command"] for o in out}:
            out.append(c)
    return out[:MAX_CANDIDATES]


def _read(get: Get, repo: str, path: str) -> str | None:
    found = get(f"/repos/{repo}/contents/{urllib.parse.quote(path)}")
    if not isinstance(found, dict) or "content" not in found:
        return None
    try:
        return base64.b64decode(str(found["content"])).decode()
    except (ValueError, UnicodeDecodeError):
        return None
