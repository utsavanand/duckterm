"""`flock.toml` → Kit (`metaharness.toml` and `skill-kit.toml`, the names until
2026-12-15 and 2026-11-25, are still read).
Parsing only; see validate.py for the authoring rules."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MANIFEST = "flock.toml"
# the names until 2026-12-15 and 2026-11-25; still read, validate asks for a rename
OLD_MANIFESTS = ("metaharness.toml", "skill-kit.toml")
LEGACY_MANIFEST = "duckterm-harness.json"
KINDS = (
    "knowledge",
    "tool",
    "skill",
    "agent",
    "hook",
    "permission",
    "flow",
    "automation",
    "settings",
)
# An automation is a flow that starts on its triggers (owner, 2026-12-15): both
# run the same way, only automations are offered on the Autopilot page.
FLOW_KINDS = ("flow", "automation")
HARNESSES = ("claude-code", "codex", "copilot", "opencode")
NAME_RE = re.compile(r"^[a-z0-9-]{1,64}$")
UNDIGESTED = frozenset({".git", "__pycache__"})
"""Folder names kit_digest leaves out, install never copies and no component
source may sit under. `__pycache__` is derived: pip byte-compiles the bundled
kit's scripts, so with it counted no registered copy of a bundled kit ever
matched the shipped tree; validate refuses it anywhere but under BUNDLED_KITS."""
BUNDLED_KITS = Path(__file__).resolve().parent.parent / "autopilot" / "kits"


def undigested(name: str) -> bool:
    """Is this path segment one the digest leaves out? Compared case-folded:
    APFS opens `__PYCACHE__/helper.cpython-313.PYC` as the lower-case path
    Python looks for, so an exact-case check let that one through (HIGH on
    #700)."""
    return name.casefold() in UNDIGESTED


# a flow step id names a folder under .duckterm/runs/<run>/, so it is a name, never a path
STEP_ID_RE = re.compile(r"^[a-z0-9_-]{1,64}$")
# Component names become path parts (skills/<name>, agents/<name>.md): one segment, no dots.
COMPONENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


class ManifestError(ValueError):
    pass


@dataclass
class Component:
    kind: str
    name: str
    fields: dict[str, Any]
    index: int

    @property
    def path(self) -> str | None:
        value = self.fields.get("path")
        return str(value) if value else None

    @property
    def only_harness(self) -> list[str] | None:
        only = self.fields.get("only")
        if isinstance(only, dict) and isinstance(only.get("harness"), list):
            return [str(h) for h in only["harness"]]
        return None

    @property
    def when(self) -> dict[str, list[str]]:
        """option → the choices this component installs for. A manifest may
        write one choice (`when = { style = "sport" }`) or several
        (`when = { style = ["professional", "auto"] }`)."""
        when = self.fields.get("when")
        if not isinstance(when, dict):
            return {}
        out: dict[str, list[str]] = {}
        for k, v in when.items():
            out[str(k)] = [str(x) for x in v] if isinstance(v, list) else [str(v)]
        return out

    def applies(self, harness: str, options: dict[str, str]) -> bool:
        only = self.only_harness
        if only is not None and harness not in only:
            return False
        return all(options.get(k) in choices for k, choices in self.when.items())


@dataclass
class Kit:
    name: str
    description: str
    version: str
    root: Path
    components: list[Component]
    options: dict[str, dict[str, Any]] = field(default_factory=dict)
    conflicts_with: list[str] = field(default_factory=list)
    teams: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    legacy: bool = False
    old_manifest: str | None = None  # the old file name it was read from, if any

    def component_id(self, component: Component) -> str:
        return f"{self.name}/{component.kind}/{component.name}"

    def default_options(self) -> dict[str, str]:
        return {
            name: str(spec["default"])
            for name, spec in self.options.items()
            if isinstance(spec, dict) and "default" in spec
        }

    def by_kind(self, kind: str) -> list[Component]:
        return [c for c in self.components if c.kind == kind]

    def flows(self) -> list[Component]:
        """Flows and automations, which install and run alike."""
        return [c for c in self.components if c.kind in FLOW_KINDS]


def component_name(kind: str, fields: dict[str, Any]) -> str:
    """The name every component is addressed by: `<kit>/<kind>/<name>`.
    Path-backed kinds take the file or folder name; inline kinds derive one."""
    if fields.get("name"):
        return str(fields["name"])
    path = fields.get("path")
    if path:
        p = Path(str(path))
        return p.stem if p.suffix else p.name
    if kind == "tool":
        for form in ("mcp", "cli"):
            spec = fields.get(form)
            if isinstance(spec, dict):
                return str(spec.get("name") or spec.get("binary") or form)
    if kind == "hook":
        command = Path(str(fields.get("command", "hook")))
        return f"{fields.get('event', 'event')}-{command.stem}"
    if kind == "permission":
        return "rules"
    return kind


def has_manifest(root: Path) -> bool:
    """Does this folder hold a manifest, under the current name or an old one?"""
    return any((root / name).is_file() for name in (MANIFEST, *OLD_MANIFESTS))


def load(root: Path) -> Kit:
    """Read a kit from its directory, or from a manifest file named directly
    (`uv-suite/flock.fast.toml`: one repository, several kits sharing its
    files; the kit root is the file's folder). A legacy `duckterm-harness.json`
    is accepted with `legacy=True` so callers can warn; it carries no
    components."""
    root = Path(root)
    manifest = root / MANIFEST
    if root.is_file() and root.suffix == ".toml":
        manifest, root = root, root.parent
    elif not manifest.is_file():
        manifest = next((root / n for n in OLD_MANIFESTS if (root / n).is_file()), manifest)
    if manifest.is_file():
        try:
            raw = tomllib.loads(manifest.read_text())
        except tomllib.TOMLDecodeError as exc:
            raise ManifestError(f"{manifest}: {exc}") from exc
        kit = _from_raw(raw, root)
        kit.old_manifest = manifest.name if manifest.name in OLD_MANIFESTS else None
        return kit
    legacy = root / LEGACY_MANIFEST
    if legacy.is_file():
        try:
            data = json.loads(legacy.read_text())
        except json.JSONDecodeError as exc:
            raise ManifestError(f"{legacy}: {exc}") from exc
        if not isinstance(data, dict):
            raise ManifestError(f"{legacy}: expected an object")
        return Kit(
            name=str(data.get("name") or root.name),
            description=str(data.get("description") or ""),
            version=str(data.get("version") or "0.0.0"),
            root=root,
            components=[],
            raw=data,
            legacy=True,
        )
    raise ManifestError(f"{root} has no {MANIFEST}")


def _from_raw(raw: dict[str, Any], root: Path) -> Kit:
    missing = [k for k in ("manifest_version", "name", "description", "version") if k not in raw]
    if missing:
        raise ManifestError(f"{MANIFEST}: missing {', '.join(missing)}")
    if raw["manifest_version"] != 1:
        raise ManifestError(f"{MANIFEST}: manifest_version {raw['manifest_version']!r} unknown")
    if not NAME_RE.match(str(raw["name"])):
        # the name is a path segment in the bundled-kit lookup and the kept folder
        raise ManifestError(f"{MANIFEST}: name {raw['name']!r} must match [a-z0-9-], 1-64 chars")
    entries = raw.get("components", [])  # absent in a kit that ships only a team template
    if not isinstance(entries, list):
        raise ManifestError(f"{MANIFEST}: `components` must be an array of tables")
    components: list[Component] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or "kind" not in entry:
            raise ManifestError(f"{MANIFEST}: components[{index}] needs a `kind`")
        kind = str(entry["kind"])
        if entry.get("path"):
            _inside(root, str(entry["path"]), f"components[{index}] path")
        if kind == "hook" and entry.get("command"):
            _inside(root, str(entry["command"]), f"components[{index}] command")
        components.append(Component(kind, component_name(kind, entry), dict(entry), index))
    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise ManifestError(f"{MANIFEST}: `options` must be a table")
    teams = raw.get("teams") or []
    for team in teams if isinstance(teams, list) else []:
        _inside(root, str(team), "team file")
    return Kit(
        name=str(raw["name"]),
        description=str(raw["description"]),
        version=str(raw["version"]),
        root=root,
        components=components,
        options={str(k): dict(v) for k, v in options.items() if isinstance(v, dict)},
        conflicts_with=[str(c) for c in raw.get("conflicts_with") or []],
        teams=[str(t) for t in teams] if isinstance(teams, list) else [],
        raw=raw,
    )


def path_problem(root: Path, rel: str) -> str:
    """Why `rel` may not be read as a kit source, or "" when it may. It stays
    inside the kit, never under a folder the digest leaves out, with no symlink
    anywhere on the way: kit_digest covers the regular files of the tree and
    nothing else, so a path outside it (`../outside/flow.json`), under
    `__PYCACHE__/`, or through a symlink that can be repointed listed as
    reviewed while its content changed unseen (release-dev, 2026-12-23/25).
    validate and the loader share this one rule, because the automation
    catalog and the runner load without validating."""
    if not rel or Path(rel).is_absolute() or ".." in Path(rel).parts:
        return "must stay inside the kit"
    skipped = [part for part in Path(rel).parts if undigested(part)]
    if skipped:
        return f"is under {skipped[0]}, which the digest never covers"
    walk = root
    for part in Path(rel).parts:
        walk = walk / part
        if walk.is_symlink():
            where = walk.relative_to(root).as_posix()
            return f"is a symlink at {where!r}; kits ship real files"
    if walk.exists() and not walk.resolve().is_relative_to(root.resolve()):
        return "resolves outside the kit"
    return ""


def _inside(root: Path, rel: str, where: str) -> None:
    problem = path_problem(root, rel)
    if problem:
        raise ManifestError(f"{MANIFEST}: {where} {rel!r} {problem}")


def frontmatter(text: str) -> dict[str, str]:
    """The flat `key: value` pairs of a Markdown frontmatter block. Folded
    (`>`) and literal (`|`) scalars are joined; lists and nesting are returned
    as their raw text, which is enough for name/description checks."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key: str | None = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] in (" ", "\t") and key:
            out[key] = (out[key] + " " + line.strip()).strip()
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip().strip("\"'")
        out[key] = "" if value in (">", "|", ">-", "|-") else value
    return out
