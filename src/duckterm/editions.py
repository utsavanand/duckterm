"""Immutable desktop capabilities, selected at startup without migrating data."""

import json
import os
import re
import tempfile
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

from duckterm.helpers import instance

EditionName = Literal["lite", "code", "full"]


@dataclass(frozen=True)
class EditionConfig:
    name: EditionName
    features: frozenset[str]

    def includes(self, feature: str) -> bool:
        """Feature availability is not authorization or proof of provider support."""
        return feature in self.features

    def description(self) -> dict[str, object]:
        return {
            "id": self.name,
            "display_name": instance.EDITION_NAMES[self.name],
            "features": sorted(self.features),
        }


LITE = EditionConfig(
    "lite",
    frozenset(
        {
            "folders",
            "workstreams",
            "harnesses",
            "terminal",
            "shell",
            "messages",
            "forks",
            "session_status",
            "inbox",
            "checkpoints",
            "summaries",
            "context",
            "handoff",
            "artifacts",
            "overview",
        }
    ),
)
SHARED_CODING = frozenset(
    {
        "explorer",
        "file_editing",
        "git_changes",
        "folder_chat",
        "connectors",
        "pr_review",
        "rule_suggestions",
    }
)
CODE = EditionConfig("code", LITE.features | SHARED_CODING)
FULL = EditionConfig("full", CODE.features | {"oracle", "remote_workspaces"})

# Existing installations keep Full unless explicitly configured otherwise.
CURRENT_EDITION = FULL
PRESETS: dict[str, EditionConfig] = {edition.name: edition for edition in (LITE, CODE, FULL)}

# Features still being built. Off in every edition; an instance turns one on by
# listing it in <home>/flags.json as {"enabled": ["skill_kits"]}. Each flag has
# a row in docs/feature-flags.md (a test keeps the two in step).
DEVELOPMENT = frozenset(
    {
        "skill_kits",
        "home",
        "background_rule_suggestions",
        "autopilot",
        "oracle_messages",
        "fleet_monitor",
        "support",
        "ask_intents",
        "idle_stopping",
        "review_v2",
        "ducky_remote",
        "edition_switch",
        "multiple_shells",
        "floating_agents",
        "paid_plans",
    }
)

# These operations also serve local repository clones. The handler validates
# parameters and journal provenance before any restricted read or mutation.
LOCAL_PROJECT_OPERATIONS = frozenset(
    {"mkdir", "repositories", "preflight", "clone", "status", "launch"}
)


def configured(*, prefer_saved: bool = False) -> EditionConfig:
    """The edition preset plus this instance's development flags."""
    return _with_flags(_preset(prefer_saved=prefer_saved))


def _with_flags(edition: EditionConfig) -> EditionConfig:
    """A missing flags.json means none. A name no longer under development is
    ignored, so a left-over file never blocks startup once a feature ships;
    anything else malformed fails like a bad edition.json."""
    path = instance.home() / "flags.json"
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return edition
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read feature flags at {path}") from exc
    enabled = data.get("enabled") if isinstance(data, dict) else None
    if not isinstance(enabled, list) or not all(isinstance(flag, str) for flag in enabled):
        raise ValueError(f'Invalid feature flags at {path}: expected {{"enabled": [...]}}')
    flags = DEVELOPMENT & frozenset(enabled)
    if not flags:
        return edition
    return EditionConfig(edition.name, edition.features | flags)


def _preset(*, prefer_saved: bool) -> EditionConfig:
    """Environment wins; otherwise use this instance's last successful startup.

    Restarts prefer the saved selection because long-lived terminals may carry
    an environment inherited from a previous edition. Explicit CLI selection
    still wins. This is feature configuration, not a license boundary.
    Invalid configuration never silently enables the unrestricted product.
    """
    name = os.environ.get("DUCKTERM_EDITION")
    profile = instance.configured_profile()
    if profile is not None and profile["profile_id"] == "full":
        # Validate the install identity before reading its selected capabilities.
        instance.validate_desktop_context(profile["edition"])
        if name is not None and not prefer_saved:
            if not instance.profile_accepts_edition(profile, name):
                raise ValueError("Canonical Full profile edition must be code or full")
            return PRESETS[name]
        try:
            data = json.loads((instance.home() / "edition.json").read_text())
        except (OSError, ValueError):
            return CODE
        # Missing, malformed and legacy Lite selections cannot enable Full.
        return FULL if isinstance(data, dict) and data.get("id") == "full" else CODE
    if profile is not None:
        if name is not None and name != profile["edition"]:
            raise ValueError(f"Conflicting edition for Duckterm profile {profile['profile_id']}")
        instance.validate_desktop_context(profile["edition"])
        return PRESETS[profile["edition"]]
    if prefer_saved or name is None:
        path = instance.home() / "edition.json"
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            if name is None:
                return CURRENT_EDITION
            data = {"id": name}
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot read edition configuration at {path}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Invalid edition configuration at {path}")
        name = data.get("id")
    if not isinstance(name, str) or name not in PRESETS:
        raise ValueError("Duckterm edition must be lite, code, or full")
    return PRESETS[name]


def remember(edition: EditionConfig) -> None:
    """Publish only after the server owns its home and successfully binds.

    Standalone CLI commands then use the same edition as the desktop. Sessions,
    preferences, grants and the shared database schema are left untouched.
    """
    path = instance.home() / "edition.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".edition-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump({"id": edition.name}, output)
            output.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def request_features(method: str, url: str, body: bytes = b"") -> tuple[str, ...]:
    """Classify optional HTTP entry points before they invoke any feature work.

    Authorization remains the dispatcher's responsibility. Query strings do not
    change a feature's availability; folder names may contain encoded slashes.
    Core terminal, lifecycle, approval, message and directory routes remain core.
    Routes match the raw path, so "/folders/a?b=/chat" reaches folder chat for a
    folder named "a?b=" although its parsed path is "/folders/a"; classify both.
    """
    # Either interpretation may reach a handler. Require both when they differ;
    # an allowed folder chat prefix must not hide a raw artifacts/PR suffix.
    paths = [urlsplit(url).path, url]
    if url == "/harnesses" or url.startswith("/harnesses/"):
        return ("skill_kits",)
    if url == "/kits" or url.startswith("/kits/") or url.startswith("/kits?"):
        return ("skill_kits",)
    if any(
        p == "/api/autopilot" or p.startswith(("/api/autopilot/", "/api/autopilot?")) for p in paths
    ):
        return ("autopilot",)
    if url.startswith("/sessions/"):
        # Prefix/suffix routes accept slashes inside the captured session key.
        # Check the final operation as well as nested routes such as /memory/*.
        paths.append("/sessions/_/" + url.rsplit("/", 1)[-1])
    features = (_path_feature(method, path, body) for path in paths)
    return tuple(dict.fromkeys(feature for feature in features if feature))


def _path_feature(method: str, path: str, body: bytes) -> str | None:
    if path == "/bugreport/file" and method == "POST":
        return "send_report"
    if path.startswith("/api/v1/session/"):
        suffix = path.removeprefix("/api/v1/session/")
        if suffix == "artifacts" or suffix.startswith("artifacts/"):
            return "artifacts"
        if suffix.startswith("memory/"):
            return "context"
        if suffix.startswith("kits/"):
            return "skill_kits"
        return "inbox"
    if path.startswith(("/api/v1/collaboration/", "/collaboration/")):
        return "cross_computer_collaboration"
    if path == "/review" or path.startswith("/review/"):
        return "pr_review"
    if re.fullmatch(r"/(sessions|folders)/.+/prs", path):
        return "pr_review"
    if path == "/transfers/repositories" and method == "POST":
        return "connectors"
    if path == "/transfers/clone" and method == "POST":
        try:
            payload = json.loads(body or b"{}")
        except (ValueError, UnicodeError):
            payload = {}
        if isinstance(payload, dict) and payload.get("github_repository"):
            return "connectors"
    if (
        path.startswith("/transfers/")
        and method == "POST"
        and path.removeprefix("/transfers/") in LOCAL_PROJECT_OPERATIONS
    ):
        return "terminal"
    for prefix, capability in (
        ("/harnesses", "skill_kits"),
        ("/backup", "backup"),
        ("/ai-settings/key", "byok"),
        ("/connectors", "connectors"),
        ("/transfers", "remote_workspaces"),
        ("/oracle", "oracle"),
        ("/support", "support"),
        ("/account/plan", "paid_plans"),
        ("/relay", "oracle"),
        ("/voice", "oracle"),
        ("/snapshots", "checkpoints"),
        ("/broadcasts", "inbox"),
    ):
        if path == prefix or path.startswith(prefix + "/"):
            return capability
    exact = {
        "/control-tower": "overview",
        "/home/pulse": "home",
        "/checkpoint-settings": "checkpoints",
        "/agents-md/suggest": "rule_suggestions",
        "/session-inbox-counts": "inbox",
        "/folder-interactions": "inbox",
        "/analytics/mail": "inbox",
        "/tasks": "inbox",
    }
    if path in exact:
        return exact[path]
    # The layout handler unquotes its segment, so /layouts/%68ome is Home too.
    if path.startswith("/layouts/") and unquote(path.removeprefix("/layouts/")) == "home":
        return "home"
    if path.startswith("/file"):
        return "explorer" if method == "GET" else "file_editing"
    if path in ("/fleet/pulse", "/fleet/mail"):
        return "fleet_monitor"
    if path == "/fleet/ask":
        try:
            payload = json.loads(body or b"{}")
        except (ValueError, UnicodeError):
            payload = {}
        return "folder_chat" if isinstance(payload, dict) and payload.get("folder") else "oracle"
    folder = re.fullmatch(r"/folders/.+/(chat|artifacts|stats|recipients|dispatch|broadcast)", path)
    if folder:
        return {
            "chat": "folder_chat",
            "artifacts": "artifacts",
            "stats": "inbox",
            "recipients": "inbox",
            "dispatch": "inbox",
            "broadcast": "inbox",
        }[folder[1]]
    session = re.fullmatch(r"/sessions/[^/]+/(.+)", path)
    if not session:
        return None
    operation = session[1].split("/", 1)[0]
    feature = {
        "idle-stop": "idle_stopping",
        "mobile-messages": "messages",
        "files": "explorer",
        "file-content": "explorer",
        "diff": "git_changes",
        "artifacts": "artifacts",
        "collaboration": "inbox",
        "enroll": "inbox",
        "inbox": "inbox",
        "memory": "context",
        "memory-claim": "context",
        "restart-preparation": "handoff",
        "handoff-review": "handoff",
        "handoff-approve": "handoff",
        "checkpoint": "checkpoints",
        "checkpoint-plan": "checkpoints",
        "checkpoints": "checkpoints",
        "checkpoint-attempts": "checkpoints",
        "digest": "summaries",
        "timeline": "context",
        "agent-merge": "handoff",
        "agent-merges": "handoff",
        "merge": "handoff",
        "merges": "handoff",
    }.get(operation)
    if operation == "annotations" and method == "POST":
        try:
            payload = json.loads(body or b"{}")
        except (ValueError, UnicodeError):
            payload = {}
        if isinstance(payload, dict) and "artifact_id" in payload:
            return "artifacts"
        if isinstance(payload, dict) and "file_path" in payload:
            return "explorer"
    return feature
