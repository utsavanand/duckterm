"""Seed a new harness conversation without changing the DuckTerm card."""

from __future__ import annotations

import re
import shlex
import uuid
from typing import TYPE_CHECKING, Any

from duckterm.core import events
from duckterm.core.saved_progress import file_version, policy_key
from duckterm.core.session_api import APIError
from duckterm.harnesses import runtime_for
from duckterm.persistence.saved_state import fingerprint

if TYPE_CHECKING:
    from duckterm.server import Server


async def prepare(server: Server, key: str) -> dict[str, Any]:
    """Load the owner-approved preparation; callers must recheck turn/draft after this await."""
    previous = server.history.restart_control(key)
    return await server.memory_preparation.prepared(
        key, previous.get("memory"), previous["requested_harness"], previous["requested_model"]
    )


async def validate(server: Server, key: str, prepared: dict[str, Any]) -> None:
    current = await server.progress_coordinator.capture(key)
    saved = prepared["_captured"]
    # A preparation that summarized records stores a capture stamped with a
    # memory hash, which a plain capture never has. validate_sources below
    # rechecks those memory sources, so compare the rest.
    saved_source = {k: v for k, v in saved["source"].items() if k != "memory_hash"}
    if (
        current is None
        or current["source"] != saved_source
        or any(current[k] != saved[k] for k in ("conversation", "policy"))
    ):
        raise APIError(
            409, "Handoff sources changed while preparing the switch. The agent was kept."
        )

    if prepared.get("_memory_job"):
        manager = server.memory_preparation
        await manager.validate_sources(manager.get(key, prepared["_memory_job"]))
    prepared["_validated_fence"] = current["fence"]


def validate_facts(server: Server, key: str, prepared: dict[str, Any]) -> None:
    if prepared.get("_memory_job"):
        manager = server.memory_preparation
        manager.cheap_validate(manager.get(key, prepared["_memory_job"]))
    if fingerprint(server.progress_coordinator.facts(key)) != fingerprint(
        prepared["_captured"]["facts"]
    ):
        raise APIError(409, "Required handoff context changed. The current agent was kept.")

    if prepared["_captured"]["policy"] != policy_key():
        raise APIError(409, "Handoff settings changed. The current agent was kept.")
    fence = prepared.get("_validated_fence")
    if fence is not None and file_version(fence["path"]) != fence["version"]:
        raise APIError(409, "Handoff transcript changed. The current agent was kept.")


def restore(server: Server, key: str) -> None:
    """Restore stopped-card recovery metadata, never start the previous agent."""
    previous = server.restarts.read(key).get("previous_conversation")
    if not previous:
        return
    prior_binding = previous.get("native_binding") or {}
    failed_binding = server.restarts.read(key).get("native_binding") or {}
    retired = list(prior_binding.get("retired_ids") or [])
    failed_id = failed_binding.get("native_id")
    if failed_id and failed_id not in retired:
        retired.append(failed_id)
    control = dict(server.restarts.read(key))
    control.update(
        native_binding={
            **prior_binding,
            "runtime": previous["runtime"],
            "native_id": previous.get("native_id"),
            "generation": uuid.uuid4().hex,
            "retired_ids": retired,
        },
        configured_model=previous.get("configured_model"),
        native_id_pending=False,
    )
    server.history.set_harness_identity(
        key, previous["runtime"], previous.get("command"), previous.get("model"), control=control
    )
    server._set_lifecycle(key, "stopped")


async def launch(
    server: Server, key: str, target: str, binary: str, model: str, prepared: dict[str, Any]
) -> None:
    previous = {k: v for k, v in prepared.items() if k != "seed" and not k.startswith("_")}
    old_binding = prepared.get("native_binding") or {}
    retired = list(old_binding.get("retired_ids") or [])
    if prepared.get("native_id") and prepared["native_id"] not in retired:
        retired.append(prepared["native_id"])
    # This boundary is durable before the new process can emit a hook. Until
    # a new ID is assigned or its start hook arrives, identity is unknown,
    # never the old ID.
    generation = uuid.uuid4().hex
    control = dict(server.restarts.read(key))
    control.update(
        previous_conversation=previous,
        native_binding={
            "runtime": target,
            "native_id": None,
            "retired_ids": retired,
            "generation": generation,
        },
        native_id_pending=True,
    )
    server.history.set_harness_identity(key, target, None, None, control=control)
    adapter = runtime_for(target, binary)
    argv = [binary, *(adapter.model_arguments(model) if model else [])]
    try:
        await server.orchestrator.launch(
            runtime=runtime_for(target, shlex.join(argv)),
            cwd=prepared["cwd"],
            session_key=key,
            prompt=prepared["seed"],
            env={"DUCKTERM_HARNESS_GENERATION": generation},
            record_intention=False,
            test=prepared["test"],
        )
    except BaseException:
        restore(server, key)
        raise
    server.history.clear_heartbeat(key)
    server.bus.publish(
        {
            "event_type": "HarnessSwitched",
            "session_key": key,
            "from_harness": prepared["runtime"],
            "to_harness": target,
            "previous_native_id": prepared["native_id"],
            "checkpoint_id": prepared["checkpoint_id"],
            "context": "seeded_new_conversation",
            "test": prepared["test"],
        }
    )


def accept_hook(server: Server, raw: dict[str, Any]) -> bool:
    """Protect switched cards from late old hooks and native-ID fallthrough.

    Only process-owned start hooks may bind a new conversation here. Shared
    daemon targets are unavailable until the separate nonce resolver ships.
    """
    key = raw.get("session_key")
    if not isinstance(key, str):
        return True
    control = server.restarts.read(key)
    connection = control.get("hook_connection") or {}
    if connection.get("generation") and (
        raw.get("runtime") != connection.get("runtime")
        or raw.get("launch_generation") != connection["generation"]
    ):
        return False
    binding = control.get("native_binding")
    if not binding:
        return True
    if (
        raw.get("runtime") != binding["runtime"]
        or raw.get("hook_host") == "daemon"
        or raw.get("launch_generation") != binding.get("generation")
    ):
        return False
    native_id = raw.get("session_id")
    if binding.get("native_id"):
        if (
            binding.get("source") in {"assigned", "adopted"}
            and isinstance(native_id, str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", native_id)
            and native_id != binding["native_id"]
            and raw.get("event_type") == events.SESSION_START
            and not raw.get("agent_id")
            and native_id not in binding.get("retired_ids", [])
        ):
            server.restarts.save(key, native_binding={**binding, "contested": True})
            return False
        if binding.get("contested"):
            return False
        return bool(native_id == binding["native_id"])
    if (
        raw.get("event_type") != events.SESSION_START
        or raw.get("agent_id")
        or not isinstance(native_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", native_id)
        or native_id in binding.get("retired_ids", [])
    ):
        return False
    server.restarts.save(
        key, native_binding={**binding, "native_id": native_id}, native_id_pending=False
    )
    return True
