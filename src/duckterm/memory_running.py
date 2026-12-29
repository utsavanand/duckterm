"""Running memory: how this agent works, what is true, and open work.

Owner, 2026-11-29: span summaries are episodic memory; running memory holds
procedures, facts and goals. One call per chunk sees the whole running memory
and the chunk's messages with the agent's commands in place, and returns
changes (add, update, retire), so a procedure is refined rather than derived
again from one chunk. It replaces reconcile wherever checkpoints run (owner,
2026-12-21: on for everyone).
On the Nourish main-dev exam it named the deploy procedure correctly in three
of three runs, where the span writer had guessed "deploy = git push".
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from duckterm import (
    memory_brief,
    memory_commands,
    memory_contract,
    memory_reconcile,
    memory_sources,
    memory_spans,
    memory_summary_input,
    prompts,
)
from duckterm.core import progress
from duckterm.persistence.saved_state import transaction

_CHANGE = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "kind": {"type": "string"},
        "text": {"type": "string"},
        "reason": {"type": "string"},
        "refs": {"type": "array", "items": {"type": "string"}},
    },
}
REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "update": {"type": "array", "items": _CHANGE},
        "retire": {"type": "array", "items": _CHANGE},
        "add": {"type": "array", "items": _CHANGE},
    },
    "required": ["update", "retire", "add"],
}
Provider = Callable[[str], Awaitable[str]]
# The largest running memory today is ~75 KB as one line per item (product, 325).
MEMORY_BYTES = 100_000
# Rules, decisions and authority close or change only on the user's own words:
# items close on evidence (owner), and a transcript line claiming a rule was
# lifted must not lift it (security review of #596).
PROTECTED_KINDS = {"constraint", "decision", "authority", "convention"}


def chunk_rows(key: str, leaf: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The original records a leaf summarized, from this capture or its retained copy."""
    wanted = [
        (r["source"], r["version"], position)
        for r in leaf["span_input"]["ranges"]
        for position in range(r["first"], r["end"])
    ]
    index = {(r["source"], r["version"], r["position"]): r for r in rows}
    if not all(w in index for w in wanted):
        # A leaf from an earlier checkpoint that was never absorbed.
        sources = [
            memory_sources.read_native(
                key, {**{k: v for k, v in s.items() if k != "path"}, "kind": "conversation"}
            )
            for s in leaf["memory_sources"]
        ]
        retained, _ = memory_summary_input.records(sources)
        index = {(r["source"], r["version"], r["position"]): r for r in retained}
    return [index[w] for w in wanted if w in index and not index[w]["reference_only"]]


def build_prompt(
    items: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    commands: list[dict[str, Any]],
    delivered: set[str],
) -> tuple[str, dict[str, str], dict[str, tuple[str, str] | None]]:
    """The prompt, shown item ids -> item ids, and short refs -> (full ref, role).

    Commands map to None: they can be shown but never cited as evidence. A
    user-role turn DuckTerm typed itself is shown as role "duckterm", so it
    cannot stand as the owner's word for a protected item.
    """
    entries = [(r.get("at") or 0, 0, r) for r in rows]
    entries += [(c["at"], 1, c) for c in commands]
    entries.sort(key=lambda e: (e[0], e[1]))
    records = []
    refs: dict[str, tuple[str, str] | None] = {}
    for n, (_, is_command, entry) in enumerate(entries):
        ref = f"#{n}"
        if is_command:
            records.append(
                {"ref": ref, "role": "command", "ok": entry["ok"], "text": entry["text"]}
            )
            refs[ref] = None
        else:
            role = entry["role"]
            if role == "user" and not memory_brief.is_owner_text(entry["text"], delivered):
                role = "duckterm"
            records.append({"ref": ref, "role": role, "text": memory_spans.clip(entry["text"])})
            refs[ref] = (memory_spans.full_ref(entry), role)
    # Newest items first within the bound; older ones beyond it stay as they are.
    shown: list[dict[str, Any]] = []
    size = 0
    for item in reversed(items):
        size += _shown_bytes(item["text"])
        if size > MEMORY_BYTES:
            break
        shown.append(item)
    shown.reverse()
    ids = {f"i{n}": item["id"] for n, item in enumerate(shown, 1)}
    payload = {
        "running_memory": [
            {"id": short, "kind": item["kind"], "text": item["text"]}
            for short, item in zip(ids, shown, strict=True)
        ],
        "records": records,
    }
    return (
        prompts.render("running_update", payload=json.dumps(payload, ensure_ascii=False)),
        ids,
        refs,
    )


def _text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    return text if len(text) <= memory_reconcile.MAX_ITEM_CHARS else None


def _shown_bytes(text: str) -> int:
    return len(json.dumps(text, ensure_ascii=False).encode()) + 40


def apply(
    reply: dict[str, Any],
    items: list[dict[str, Any]],
    ids: dict[str, str],
    refs: dict[str, tuple[str, str] | None],
    leaf: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Kept items (updated ones moved to the newest end), closed items, rejected changes.

    An invalid change is skipped, which leaves memory as it was: the safe default.
    An add that would push memory past the prompt's window is rejected too, so
    every item stays visible and can still be updated or retired (review).
    """
    by_id = {item["id"]: item for item in items}
    used: set[str] = set()
    updated: dict[str, dict[str, Any]] = {}
    closed: list[dict[str, Any]] = []
    added: list[dict[str, Any]] = []
    rejected = 0

    def evidence(change: dict[str, Any]) -> list[tuple[str, str]]:
        values = change.get("refs")
        found = (
            {refs.get(r) for r in values if isinstance(r, str)}
            if isinstance(values, list)
            else set()
        )
        return sorted(r for r in found if r)

    def cited(change: dict[str, Any]) -> list[str]:
        return [ref for ref, _ in evidence(change)]

    def justified(change: dict[str, Any], target: str) -> bool:
        records = evidence(change)
        if by_id[target]["kind"] in PROTECTED_KINDS:
            return any(role == "user" for _, role in records)
        return bool(records)

    for name in ("update", "retire", "add"):
        changes = reply.get(name)
        for change in changes if isinstance(changes, list) else []:
            if not isinstance(change, dict):
                rejected += 1
                continue
            short = change.get("id")
            target = ids.get(short) if isinstance(short, str) else None
            if name in {"update", "retire"} and (
                target is None or target in used or not justified(change, target)
            ):
                rejected += 1
                continue
            if name == "update":
                text = _text(change.get("text"))
                if text is None or target is None:
                    rejected += 1
                    continue
                old = by_id[target]
                updated[target] = {
                    **old,
                    "text": text,
                    "refs": sorted(set(old["refs"]) | set(cited(change))),
                    "since": leaf,
                }
                used.add(target)
            elif name == "retire":
                assert target is not None
                reason = change.get("reason")
                closed.append(
                    {
                        **by_id[target],
                        "op": "retired",
                        "by": leaf,
                        "reason": reason[:300] if isinstance(reason, str) else "",
                    }
                )
                used.add(target)
            else:
                text = _text(change.get("text"))
                kind = change.get("kind")
                if (
                    text is None
                    or kind not in memory_contract.KIND_FIELD
                    or kind in PROTECTED_KINDS
                    and not any(role == "user" for _, role in evidence(change))
                ):
                    rejected += 1
                    continue
                cited_refs = cited(change)
                identity = memory_contract.claim_id(
                    memory_contract.KIND_FIELD[kind], text, cited_refs
                )
                if identity in by_id or any(a["id"] == identity for a in added):
                    continue
                gone = {c["id"] for c in closed}
                size = sum(
                    _shown_bytes(updated.get(i, item)["text"])
                    for i, item in by_id.items()
                    if i not in gone
                ) + sum(_shown_bytes(a["text"]) for a in added)
                if size + _shown_bytes(text) > MEMORY_BYTES:
                    rejected += 1
                    continue
                added.append(
                    {"id": identity, "kind": kind, "text": text, "refs": cited_refs, "since": leaf}
                )
    kept = [item for item in items if item["id"] not in used]
    # Refreshed items are current again: bounded briefs drop the oldest first.
    kept += [updated[i] for i in by_id if i in updated] + added
    return kept, closed, rejected


async def update(
    store: Any,
    key: str,
    scope: str,
    leaves: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    generate: Provider,
) -> dict[str, Any]:
    """Fold every leaf not yet absorbed into running memory, oldest chunk first."""
    saved = memory_reconcile.latest(store, key, scope)
    new_leaves = memory_reconcile.pending(leaves, saved)
    if not new_leaves:
        return {"state": "current", "id": saved["id"] if saved else None}
    chunks = [(leaf, chunk_rows(key, leaf, rows)) for leaf in new_leaves]
    chunks.sort(key=lambda c: min((r["at"] for r in c[1] if r.get("at")), default=0))
    items = [dict(item) for item in (saved or {}).get("items", [])]
    closed: list[dict[str, Any]] = []
    rejected = 0
    delivered = memory_brief.delivered_texts(sources)
    for leaf, chunk in chunks:
        if not chunk:
            continue
        commands = memory_commands.in_window(key, leaf.get("memory_sources") or sources, chunk)
        prompt, ids, refs = build_prompt(items, chunk, commands, delivered)
        for _ in range(2):
            raw = progress.json_object(await generate(prompt))
            if raw is not None and all(
                isinstance(raw.get(k, []), list) for k in REPLY_SCHEMA["required"]
            ):
                items, retired, bad = apply(raw, items, ids, refs, leaf["id"])
                closed += retired
                rejected += bad
                break
        else:
            raise ValueError("invalid_running_memory_reply")
    value = {
        "format": memory_reconcile.BUCKET,
        "scope_hash": scope,
        "base": saved["id"] if saved else None,
        "absorbed": [*(saved or {}).get("absorbed", []), *(leaf["id"] for leaf in new_leaves)],
        "items": items,
        "closed": closed,
        "rejected_ops": rejected,
        "writer": "running_memory",
        **({"cleaned": saved["cleaned"]} if saved and "cleaned" in saved else {}),
    }
    identity = uuid.uuid4().hex
    conn = store._conn
    with transaction(conn):
        if (memory_reconcile.latest(store, key, scope) or {}).get("id") != value["base"]:
            raise ValueError("reconcile_base_changed")
        now = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO digest_items VALUES (?, ?, ?, ?, 'active', ?, ?)",
            (identity, key, memory_reconcile.BUCKET, json.dumps(value), now, now),
        )
    return {
        "state": "reconciled",
        "id": identity,
        "items": len(items),
        "closed": len(closed),
        "rejected_ops": rejected,
    }
