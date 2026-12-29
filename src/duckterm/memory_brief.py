"""Bounded continuation from independent summaries and exact retrieval pointers."""

from __future__ import annotations

import json
from typing import Any

from duckterm import memory_assembly, memory_contract, memory_summary_input
from duckterm.core import memory_folding
from duckterm.core.session_api import APIError

RECENT_BYTES = 16000
MAX_RECENT_MESSAGE_CHARS = 3000
# Escaping can grow text sixfold (a NUL becomes \\u0000), so each message is also
# cut by its encoded size: half the section, so the newest message always fits.
MAX_RECENT_MESSAGE_BYTES = RECENT_BYTES // 2
OMITTED = " [... middle omitted ...] "
# Text DuckTerm and the harness add to the agent's prompt, not the conversation.
# Replayed into a new harness, an old capability notice points at the previous
# instance's instruction file (2026-11-28 switch exam).
INJECTED = (
    "Duckterm session capability:",
    "<system-reminder>",
    "<local-command-",
    "# AGENTS.md instructions for ",
    "<environment_context>",
)
# The owner's own messages carry the rules and rulings a sampled summary keeps
# only some of the time: two summaries of the same 528 records scored 75% and
# 62% on a resume exam, and with the owner's messages both scored 72%
# (2026-11-29). The largest session's owner messages clip to about 20 KB.
OWNER_BYTES = 20000
MAX_OWNER_MESSAGE_CHARS = 600
MAX_OWNER_MESSAGE_BYTES = 2400
# Harness text recorded as user turns, beyond what INJECTED already covers.
NOT_OWNER = (
    *INJECTED,
    "This session is being continued from a previous conversation",
    "[Request interrupted",
    "<task-notification>",
    "<command-",
    "Caveat:",
    "<user_instructions>",
    "<turn_aborted>",
    "Duckterm Oracle:",
)


def delivered_texts(sources: list[dict[str, Any]]) -> set[str]:
    """Text DuckTerm typed into the terminal for anyone but the owner, whitespace-collapsed.

    DuckTerm types relayed answers, Oracle nudges and system prompts and records
    each as a PromptDelivery with its source. Only the owner's own words count
    as the owner's (release-dev security reviews of #594 and #596).
    """
    from duckterm import memory_handoff

    delivered = set()
    for event in memory_handoff.records(sources):
        if event["kind"] != "event":
            continue
        try:
            value = json.loads(event["text"])
        except ValueError:
            continue
        if (
            isinstance(value, dict)
            and value.get("event_type") == "PromptDelivery"
            and value.get("source") != "owner"
            and isinstance(value.get("text"), str)
        ):
            delivered.add(" ".join(value["text"].split()))
    return delivered


def is_owner_text(text: str, delivered: set[str]) -> bool:
    """Whether a user-role turn is the owner's own words, not harness or DuckTerm text."""
    return not text.strip().startswith(NOT_OWNER) and " ".join(text.split()) not in delivered


def assemble(
    key: str,
    sources: list[dict[str, Any]],
    required: str,
    revisions: list[dict[str, Any]],
    launch: dict[str, Any] | None,
    *,
    links: list[dict[str, Any]] | None = None,
    evidence_sources: list[dict[str, Any]] | None = None,
    items: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any], list[dict[str, str]]]:
    from duckterm import memory_lifecycle, memory_reconcile
    from duckterm.memory_handoff import TOOLS

    try:
        assembled = memory_assembly.assemble(
            revisions, links=links, sources=evidence_sources or sources, active_only=True
        )
    except memory_contract.BudgetExceeded as exc:
        raise APIError(
            409,
            "Open memory claims exceed the handoff budget ("
            + ", ".join(exc.kinds)
            + "); source agent kept",
        ) from exc
    except ValueError as exc:
        raise APIError(409, "Saved span memory cannot be resolved; source agent kept") from exc
    leaves = [
        r
        for r in revisions
        if r.get("span") == "incremental" and r.get("fold", {}).get("tier") == 0
    ]
    original_rows, _ = memory_summary_input.records(sources)
    rows = [r for r in original_rows if r["kind"] in {"conversation", "event"}]
    eligible_count = sum(not r["reference_only"] for r in rows)
    missing = [
        r
        for r in rows
        if not r["reference_only"]
        and assembled["processed"].get(r["source"], {}).get(r["record"]) != r["hash"]
    ]
    summarized_count = eligible_count - len(missing)
    # An explicit bounded handoff can summarize current work while older
    # originals remain available through the read tools. Declare that gap;
    # never present selected coverage as complete history coverage.
    # Reconciled items, plus unmerged items from leaves not yet reconciled. The
    # handoff writer never closes an item itself.
    protected: dict[str, Any] = memory_reconcile.brief_items(
        items, leaves, set(memory_lifecycle.transitions(links or []))
    )
    # Every ref repeats a ~97-character source handle; name each handle once.
    handles: dict[str, str] = {}
    for entries in protected.values():
        for item in entries:
            short = []
            for ref in item["refs"]:
                source, version, record = ref.split(":", 2)
                handle = source + ":" + version
                name = handles.setdefault(handle, f"T{len(handles) + 1}")
                short.append(name + ":" + record)
            item["refs"] = short
    # The latest exchanges carry who did what most recently, which summaries
    # compress; measured 2026-10-30, a raw tail removed most wrong answers about
    # current state.
    recent: list[dict[str, str]] = []
    size = 0
    for row in reversed(original_rows):
        if row["kind"] != "conversation" or row["reference_only"]:
            continue
        if row["role"] not in {"user", "assistant"} or row["text"].lstrip().startswith(INJECTED):
            continue
        text = row["text"]
        if len(text) > MAX_RECENT_MESSAGE_CHARS:
            half = MAX_RECENT_MESSAGE_CHARS // 2
            text = text[:half] + OMITTED + text[-half:]
        text = memory_summary_input.fit(text, MAX_RECENT_MESSAGE_BYTES, OMITTED)
        name = handles.setdefault(row["source"] + ":" + row["version"], f"T{len(handles) + 1}")
        message = {"ref": f"{name}:{row['record']}", "role": row["role"], "text": text}
        # Bytes inside the indented JSON list, with its comma and indent.
        size += len(json.dumps(message, ensure_ascii=False).encode()) + 4
        if size > RECENT_BYTES:
            break
        recent.append(message)
    in_recent = {message["ref"] for message in recent}
    delivered = delivered_texts(sources)
    owner: list[dict[str, str]] = []
    owner_cut = 0
    size = 0
    for row in reversed(original_rows):
        text = row["text"].strip()
        if (
            row["kind"] != "conversation"
            or row["role"] != "user"
            or not text
            or not is_owner_text(text, delivered)
            or memory_summary_input.is_routine_notice("user", text)
        ):
            continue
        # Owner messages go to another vendor's model; a pasted token must not.
        text = memory_summary_input.redact(text)
        name = handles.setdefault(row["source"] + ":" + row["version"], f"T{len(handles) + 1}")
        ref = f"{name}:{row['record']}"
        if ref in in_recent:
            continue
        if len(text) > MAX_OWNER_MESSAGE_CHARS:
            half = (MAX_OWNER_MESSAGE_CHARS - len(OMITTED)) // 2
            text = text[:half] + OMITTED + text[-half:]
        text = memory_summary_input.fit(text, MAX_OWNER_MESSAGE_BYTES, OMITTED)
        if owner and owner[-1]["text"] == text:
            continue
        message = {"ref": ref, "text": text}
        size += len(json.dumps(message, ensure_ascii=False).encode()) + 4
        if size > OWNER_BYTES:
            owner_cut += 1  # declared in coverage, never dropped silently
            continue
        owner.append(message)
    protected["ref_sources"] = {
        "usage": "T1:3282 is record 3282 of source handle T1: "
        "duckterm memory read <handle> --record 3282",
        **{name: handle for handle, name in handles.items()},
    }
    from duckterm import checkpoint_settings, memory_checkpoint

    # Owner, 2026-11-15: messages written while automatic checkpoints were off
    # stay unsummarized and are declared as that gap, not as pending work.
    periods = checkpoint_settings.off_periods(checkpoint_settings.load())
    gap = [r for r in missing if memory_checkpoint.in_gap(r, periods)]
    pending = [r for r in missing if not memory_checkpoint.in_gap(r, periods)]
    coverage: dict[str, Any] = {
        "declared": True,
        "unknown": False,
        "omitted": [
            {
                "reason": reason,
                "count": len(rows_),
                "sample_refs": [
                    r["source"] + ":" + r["version"] + ":" + r["record"] for r in rows_[:8]
                ],
            }
            for reason, rows_ in (("pending_update", pending), ("automatic_checkpoints_off", gap))
            if rows_
        ],
    }
    newest = memory_folding.furthest(leaves)
    handoff: dict[str, Any] = {
        "method": "independent_spans",
        "summary_state": "partial" if missing else "current",
        "summary_revision_id": newest["id"] if newest else None,
        "summary_generated_at": newest.get("created_at") if newest else None,
        "available_records": len(rows),
        "eligible_records": eligible_count,
        "reference_only_records": len(rows) - eligible_count,
        "summarized_records": summarized_count,
        "included_records": 0,
        "omitted_records": len(rows) - summarized_count,
        "protected_kinds": {
            kind: sum(
                c["kind"] == kind for name in memory_contract.CATEGORIES for c in protected[name]
            )
            for kind in sorted(memory_contract.KIND_FIELD)
        },
        "protected_categories": {name: len(protected[name]) for name in memory_contract.CATEGORIES},
        "coverage": coverage,
    }
    # One line per item: JSON keys cost ~45 bytes an item, which at 226 items
    # pushed the oldest history out of a full brief (2026-10-31).
    lines: dict[str, Any] = {
        name: [
            f"{c['kind']} #{c['id']}: {c['text']} [{', '.join(c['refs'])}]" for c in protected[name]
        ]
        for name in memory_contract.CATEGORIES
    }
    lines["ref_sources"] = protected["ref_sources"]
    from duckterm import memory_budget

    if assembled["omitted_narratives"]:
        coverage["omitted"].append(
            {
                "reason": "budget_exhausted",
                "count": assembled["omitted_narratives"],
                "sample_refs": [],
            }
        )
    text = memory_budget.render(
        introduction=(
            f"Continue the same named DuckTerm session ({key}) " "in this new native conversation."
        ),
        launch=launch or {"session_key": key},
        required=required,
        protected=lines,
        narratives=assembled["narratives"],
        metadata=handoff,
        source_map=[
            {"kind": source["kind"], "source": source["id"] + ":" + source["version"]}
            for source in sources
            if source["kind"] == "session"
        ],
        tools=TOOLS,
        recent=list(reversed(recent)),
        owner=list(reversed(owner)),
        owner_omitted=owner_cut,
    )
    return text, handoff, []
