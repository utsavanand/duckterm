"""Automations: the flows that start on their triggers, which Autopilot runs.

An automation is a MetaHarness component of kind "automation". Its file names
the triggers that can start it, and the input each one fills:

    "triggers": [{"type": "github-issue", "input": "issue"}]

A component of kind "flow" runs only by hand (`/flow`, `duckterm kit run`), so
it is not listed here. Automations come from the MetaHarnesses bundled with
DuckTerm (autopilot/kits) and from every MetaHarness the owner added, whichever
workspaces it is enabled for (owner, 2026-12-15): the autopilot's repository is
what ties a run to a project. An added one runs only as the tree the owner
reviewed at Enable; once its folder changes, its automations show but can't
be set up or run until it is reviewed again.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from duckterm.kits import manifest
from duckterm.kits import plan as kit_plan

KITS = Path(__file__).parent / "kits"

# What each trigger needs connected before it can be turned on. Only the
# GitHub issue and failed CI watchers exist so far; the rest are listed so a
# flow can declare them and the app can say they are coming.
TRIGGERS = {
    "github-issue": "github",
    "github-pr": "github",
    "github-ci": "github",
    "jira-issue": "jira",
    "slack-message": "slack",
    "schedule": None,
}
BUILT = frozenset({"github-issue", "github-ci"})

# (name, folder) of each MetaHarness the owner added. The server sets it from
# its registry, which only its own thread may read, at start and on each add
# or remove; worker threads read it here.
_added: list[tuple[str, Path]] = []


def set_added(rows: list[dict[str, Any]]) -> None:
    global _added
    _added = [(str(r["name"]), Path(str(r["path"]))) for r in rows if r.get("path")]


@dataclass(frozen=True)
class Flow:
    kit: str
    name: str
    description: str
    kit_path: Path
    triggers: dict[str, str]  # trigger type -> the flow input it fills
    gated: bool  # has a gate step, so a person approves something
    inputs: frozenset[str] = frozenset()
    source: str = "bundled"  # or "added": a MetaHarness the owner added
    reviewed: bool = True  # an added one: its folder still hashes as reviewed

    @property
    def id(self) -> str:
        return f"{self.kit}/{self.name}"

    def public(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kit": self.kit,
            "name": self.name,
            "description": self.description,
            "triggers": sorted(self.triggers),
            "gated": self.gated,
            "source": self.source,
            "reviewed": self.reviewed,
        }


MAX_AUTOMATION_BYTES = 256 * 1024


def flows(root: Path = KITS, added: list[tuple[str, Path]] | None = None) -> list[Flow]:
    return load(root, added)[0]


def load(
    root: Path = KITS, added: list[tuple[str, Path]] | None = None
) -> tuple[list[Flow], dict[str, str]]:
    """Every automation, and why each added MetaHarness that has none listed
    failed to load, so a broken one doesn't just vanish."""
    out = []
    errors: dict[str, str] = {}
    for kit, source in _kits(root, added, errors):
        try:
            out += _automations(kit, source, source == "bundled" or _reviewed(kit))
        except Exception as exc:  # noqa: BLE001
            if source == "bundled":
                raise
            # an added kit's bad shape or 200k-deep JSON hides only its own automations
            errors[kit.name] = _why(exc)
    return out, errors


def manual(root: Path = KITS, added: list[tuple[str, Path]] | None = None) -> dict[str, list[str]]:
    """Per MetaHarness, the flows a person starts (`/flow`), for the Autopilot
    page to point at: they run in sessions of the workspaces it is enabled for."""
    return {kit.name: sorted(c.name for c in kit.by_kind("flow")) for kit, _ in _kits(root, added)}


def _why(exc: Exception) -> str:
    return (str(exc) or type(exc).__name__)[:300]


def _kits(
    root: Path, added: list[tuple[str, Path]] | None, errors: dict[str, str] | None = None
) -> list[tuple[manifest.Kit, str]]:
    errors = {} if errors is None else errors
    bundled = [manifest.load(p) for p in sorted(root.iterdir()) if manifest.has_manifest(p)]
    out = [(kit, "bundled") for kit in bundled]
    names = {kit.name for kit in bundled}
    for name, path in _added if added is None else added:
        if name in names:  # a bundled MetaHarness keeps its name
            continue
        try:
            if not manifest.has_manifest(path):
                continue  # the registry also holds suites, which have no automations
            kit = manifest.load(path)
            if kit.name != name:  # a renamed manifest must not stand in for a reviewed kit
                errors[name] = f"its manifest now names it {kit.name!r}"
                continue
        except Exception as exc:  # noqa: BLE001
            # An added kit's files are input: a 200k-deep TOML (RecursionError)
            # or any other error hides only that kit.
            errors[name] = _why(exc)
            continue
        out.append((kit, "added"))
        names.add(kit.name)
    return out


def _automations(kit: manifest.Kit, source: str, reviewed: bool) -> list[Flow]:
    out = []
    for component in kit.by_kind("automation"):
        path = kit.root / str(component.path)
        where = f"{kit.name}/{component.name}"
        # every /api/autopilot response carries the descriptions, so a file is bounded
        if path.stat().st_size > MAX_AUTOMATION_BYTES:
            raise ValueError(f"{where}: larger than {MAX_AUTOMATION_BYTES // 1024} KB")
        data = json.loads(path.read_text())
        # an added kit's file is unvalidated: a wrong shape must raise ValueError,
        # which hides that kit, not a TypeError that takes down every automation
        steps = data.get("steps") or [] if isinstance(data, dict) else None
        if not (
            isinstance(steps, list)
            and all(isinstance(step, dict) for step in steps)
            and isinstance(data.get("inputs") or {}, dict)
        ):
            raise ValueError(f"{where}: not an automation definition")
        triggers = _triggers(data, where)
        if triggers:
            out.append(
                Flow(
                    kit=kit.name,
                    name=str(data.get("name") or component.name),
                    description=str(data.get("description") or ""),
                    kit_path=kit.root,
                    triggers=triggers,
                    gated=any("gate" in step for step in steps),
                    inputs=frozenset(data.get("inputs") or {}),
                    source=source,
                    reviewed=reviewed,
                )
            )
    return out


def _reviewed(kit: manifest.Kit) -> bool:
    """Enabled, and its folder still hashes as the tree the owner reviewed."""
    return reviewed_at(kit.name, kit.root)


def reviewed_at(name: str, folder: Path) -> bool:
    from duckterm.kits import api as kits_api  # heavy, and only added kits need it

    policy = kits_api.policies().get(name)
    return bool(policy and policy.get("digest") == kit_plan.kit_digest(folder))


def changed(flow: Flow) -> str:
    return (
        f"The {flow.kit} MetaHarness changed since you reviewed it, or isn't enabled; "
        "review it on the MetaHarnesses page"
    )


def find(flow_id: str, root: Path = KITS) -> Flow:
    for flow in flows(root):
        if flow.id == flow_id:
            return flow
    raise KeyError(flow_id)


def _triggers(data: dict[str, object], where: str) -> dict[str, str]:
    declared = data.get("triggers") or []
    inputs = data.get("inputs") or {}
    out = {}
    for entry in declared if isinstance(declared, list) else []:
        kind = entry.get("type") if isinstance(entry, dict) else None
        if not isinstance(kind, str) or kind not in TRIGGERS:
            raise ValueError(f"{where}: unknown trigger {kind!r}")
        target = str(entry.get("input") or "")
        if target and target not in inputs:  # type: ignore[operator]
            raise ValueError(f"{where}: trigger {kind} fills undeclared input {target!r}")
        out[str(kind)] = target
    return out
