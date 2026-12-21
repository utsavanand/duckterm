"""Session-owned history discovery and retrieval over existing canonical records."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sqlite3
import time
import urllib.parse
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any

from duckterm import (
    memory_access,
    memory_graph,
    memory_index,
    memory_lifecycle,
    memory_records,
    memory_sources,
    memory_versions,
    memory_view,
)
from duckterm.core.saved_progress import file_version, required_context
from duckterm.core.session_api import APIError
from duckterm.persistence.saved_state import (
    current_revision,
    fingerprint,
    is_status_observation,
    transaction,
)

if TYPE_CHECKING:
    from duckterm.server import Server


class Memory:
    def __init__(self, server: Server) -> None:
        self.server = server
        self.locks: dict[str, asyncio.Lock] = {}
        self.cache: dict[str, dict[str, dict[str, Any]]] = {}
        self.tasks: set[asyncio.Task[dict[str, Any]]] = set()
        self.db_path = Path(server.history._conn.execute("PRAGMA database_list").fetchone()[2])

    def catalog(self, key: str, *, retrieval: bool = False) -> dict[str, Any]:
        row = self.server.history.session(key)
        if row is None:
            raise APIError(404, "Session not found")
        conn = self.server.history._conn
        required = required_context(self.server, key, row)
        root = required["scope"].get("root", "")
        cwd = str(row.get("worktree_path") or row.get("cwd") or ".")
        canonical = memory_records.canonical(self.server, key, required["scope"])
        sources: dict[str, dict[str, Any]] = {}
        retained_sources: dict[str, dict[str, Any]] = {}

        def native(value: dict[str, Any], *, current: bool = False) -> None:
            runtime, native_id = value.get("runtime"), value.get("native_id")
            if not isinstance(runtime, str) or not isinstance(native_id, str):
                return
            identity = memory_sources.identity(key, runtime, native_id)
            entry: dict[str, Any] = {
                "id": identity,
                "kind": "conversation",
                "runtime": runtime,
                "native_id": native_id,
                "cwd": value.get("cwd") or cwd,
                "title": runtime + " conversation",
                "current": current,
            }
            for field in ("snapshot", "records_sha256", "path", "root"):
                if field in value:
                    entry[field] = value[field]
            if entry.get("root", root) != root:
                entry["unavailable"] = "Conversation was retained under another sharing scope"
            sources[identity] = entry
            if entry.get("snapshot"):
                retained_sources[identity + ":" + entry["snapshot"]] = dict(entry)

        for value in canonical["revisions"] + canonical["links"]:
            for ref in value.get("memory_sources", []):
                native(ref)

        # Oldest to newest: the latest retained boundary for each native identity
        # is searchable; exact older snapshot handles are resolved separately later.
        for cp in conn.execute(
            "SELECT record_json FROM checkpoints WHERE session_key=? ORDER BY created_at,rowid",
            (key,),
        ):
            try:
                record = json.loads(cp[0])
                conversation = record.get("conversation")
                if isinstance(conversation, dict):
                    native(conversation)
                for retained_item in record.get("memory_sources", []):
                    if isinstance(retained_item, dict):
                        native(retained_item)
                retained = record.get("memory_source")
                if isinstance(retained, dict):
                    native(retained)
            except (ValueError, TypeError, AttributeError):
                continue
        previous = self.server.history.restart_control(key).get("previous_conversation")
        if isinstance(previous, dict):
            native_id = previous.get("native_id")
            runtime = previous.get("runtime")
            if isinstance(native_id, str) and isinstance(runtime, str):
                identity = memory_sources.identity(key, runtime, native_id)
                if identity not in sources:
                    native(previous)
        current_id = self.server.history.session_id_for(key)
        if current_id:
            native(
                {"runtime": row.get("runtime"), "native_id": current_id, "cwd": cwd}, current=True
            )
        missing_identity = current_id is None

        def text_source(kind: str, identity: str, title: str, text: str, role: str) -> None:
            if text:
                source_id = fingerprint([key, kind, identity])[:32]
                records = [{"id": "0", "role": role, "text": text}]
                sources[source_id] = {
                    "id": source_id,
                    "kind": kind,
                    "title": title,
                    "version": fingerprint(records),
                    "records": records,
                }

        text_source(
            "session",
            key,
            "Current role and notes",
            json.dumps(
                {name: required[name] for name in ("name", "purpose", "intention", "notes")},
                ensure_ascii=False,
            ),
            "current_facts",
        )
        permitted = bool(root and required["scope"].get("folder") == (row.get("grp") or ""))
        if permitted:
            for task_row in conn.execute(
                "SELECT id,title,note,status FROM folder_tasks WHERE owner_session=? "
                "AND (folder=? OR substr(folder,1,length(?)+1)=?||'/') ORDER BY id",
                (key, root, root, root),
            ):
                task = dict(task_row)
                text_source("task", task["id"], task["title"], json.dumps(task), "task")
            for mail_row in conn.execute(
                "SELECT q.id,q.sender,q.recipient,q.question,q.answer,q.status "
                "FROM session_questions q WHERE (q.recipient=? OR q.sender=?) AND q.root=? "
                "AND (q.sender='owner' OR EXISTS (SELECT 1 FROM session_api_members m "
                "JOIN sessions s ON s.session_key=m.session_key "
                "WHERE m.session_key=CASE WHEN q.sender=? THEN q.recipient ELSE q.sender END "
                "AND m.root=? AND m.folder=coalesce(s.grp,''))) ORDER BY q.rowid",
                (key, key, root, key, root),
            ):
                mail = dict(mail_row)
                text_source(
                    "inbox",
                    mail["id"],
                    "Owner decision" if mail["sender"] == "owner" else "Peer message",
                    json.dumps(mail, ensure_ascii=False),
                    "owner" if mail["sender"] == "owner" else "peer",
                )
        for event in conn.execute(
            "SELECT id,event_type,payload_json FROM events WHERE session_key=? ORDER BY rowid",
            (key,),
        ):
            if is_status_observation(event["event_type"], event["payload_json"]):
                continue
            text_source("event", event["id"], event["event_type"], event["payload_json"], "event")
        for item in self.server.digests.items(key):
            text_source("progress", item["id"], item["bucket"], item["text"], "derived_progress")
        for artifact in conn.execute(
            "SELECT id,title,sha256,media_type FROM artifacts WHERE session_key=? ORDER BY id",
            (key,),
        ):
            source_id = fingerprint([key, "artifact", artifact["id"]])[:32]
            if not artifact["media_type"].startswith("text/"):
                sources[source_id] = {
                    "id": source_id,
                    "kind": "attachment",
                    "title": artifact["title"],
                    "version": artifact["sha256"],
                    "records": [],
                    "unprocessed_attachments": 1,
                }
                continue
            sources[source_id] = {
                "id": source_id,
                "kind": "artifact",
                "title": artifact["title"],
                "artifact_id": artifact["id"],
                "version": artifact["sha256"],
            }
        text_retained = {}
        for value in memory_records.references(canonical):
            for ref in value.get("retained_sources", []):
                if (
                    isinstance(ref, dict)
                    and ref.get("id") in sources
                    and ref.get("root") == root
                    and isinstance(ref.get("version"), str)
                ):
                    text_retained[ref["id"] + ":" + ref["version"]] = ref
        return {
            "session": key,
            "root": root,
            "folder": row.get("grp"),
            "grant": required["scope"],
            "sources": list(sources.values()),
            "missing_identity": missing_identity,
            "retained": retained_sources,
            "text_retained": text_retained,
            "lifecycle": [r for r in canonical["links"] if r.get("lifecycle_version") == 1],
            **(
                {
                    "canonical": canonical,
                    "retrieval": True,
                    "current_revision": current_revision(row),
                }
                if retrieval
                else {}
            ),
        }

    async def retain_current(self, key: str, captured: dict[str, Any]) -> dict[str, Any] | None:
        row = self.server.history.session(key)
        conv = captured["conversation"]
        # Mechanical checkpoints still save when there is no native source.
        if row is None or captured["fence"] is None or not conv.get("native_id"):
            return None
        source = {
            "id": memory_sources.identity(key, conv["runtime"], conv["native_id"]),
            "runtime": conv["runtime"],
            "native_id": conv["native_id"],
            "cwd": str(row.get("worktree_path") or row.get("cwd") or "."),
            "path": captured["fence"]["path"],
            "root": captured["facts"]["required"]["scope"].get("root", ""),
        }
        if conv["runtime"] not in {"claude-code", "codex"}:
            return None
        result = await asyncio.to_thread(memory_sources.read_native, key, source, retain=True)
        if result["fence"] != captured["fence"]["version"]:
            raise APIError(409, "Conversation changed before retention")
        return {
            **source,
            "snapshot": result["snapshot"],
            "records_sha256": result["records_sha256"],
            "bytes": result["bytes"],
            "coverage": result["coverage"],
            "unprocessed_attachments": result["unprocessed_attachments"],
        }

    def _read_native(self, key: str, source: dict[str, Any]) -> dict[str, Any]:
        """Reuse bounded normalized records only while the exact file fence holds."""
        snapshot = source.get("snapshot")
        if snapshot is not None and (
            not isinstance(snapshot, str) or not re.fullmatch(r"[a-f0-9]{64}", snapshot)
        ):
            raise APIError(409, "Invalid retained conversation reference")
        path = (
            memory_sources.retained_path(key, snapshot, source.get("records_sha256"))
            if snapshot is not None
            else memory_sources.native_path(source)
        )
        if path is not None and path.is_symlink():
            raise APIError(409, "Conversation must not be a symbolic link")
        stamp = file_version(str(path)) if path is not None else None
        identity = fingerprint([source, str(path), stamp])
        cache = self.cache.setdefault(key, {})
        loaded = cache.pop(identity, None)
        if loaded is not None:
            cache[identity] = loaded
            return loaded
        loaded = memory_sources.read_native(key, source)
        # Retained versions used to bypass the cache altogether. Keep current
        # and retained sources together under the existing 8 MiB/session cap.
        # Only a current file goes stale in place; retained versions of an
        # appended conversation share one copy and must not evict each other.
        if snapshot is None:
            for old in list(cache):
                if cache[old].get("path") == str(path):
                    del cache[old]
        size = sum(len(r["text"].encode()) for r in loaded["records"])
        if size <= 8 * 1024 * 1024:

            def bytes_used() -> int:
                return sum(len(r["text"].encode()) for v in cache.values() for r in v["records"])

            while cache and bytes_used() + size > 8 * 1024 * 1024:
                del cache[next(iter(cache))]
            cache[identity] = loaded
        return loaded

    def materialize(
        self, catalog: dict[str, Any], *, retain: bool = False
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        key = catalog["session"]
        available, unavailable = [], []
        if catalog["missing_identity"]:
            unavailable.append(
                {"id": "current", "reason": "Current native conversation ID is unknown"}
            )
        for source in catalog["sources"]:
            try:
                if source.get("unavailable"):
                    raise APIError(409, source["unavailable"])
                if source["kind"] == "conversation" and retain:
                    # A checkpoint verifies every conversation now, bypassing the cache, and
                    # retains the live one in the same pass instead of reading it again.
                    # Its result names a snapshot, so it stays out of the shared cache.
                    available.append(memory_sources.read_native(key, source, retain=True))
                elif source["kind"] == "conversation":
                    loaded = self._read_native(key, source)
                    available.append(loaded)
                elif source["kind"] == "artifact":
                    with closing(
                        sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True)
                    ) as conn:
                        row = conn.execute(
                            "SELECT content,sha256 FROM artifacts WHERE id=? AND session_key=?",
                            (source["artifact_id"], key),
                        ).fetchone()
                    if row is None or row[1] != source["version"]:
                        raise APIError(409, "Artifact changed or was removed")
                    raw = bytes(row[0])
                    if hashlib.sha256(raw).hexdigest() != source["version"]:
                        raise APIError(409, "Artifact checksum does not match")
                    available.append(
                        {
                            **source,
                            "records": [
                                {"id": "0", "role": "artifact", "text": raw.decode("utf-8")}
                            ],
                        }
                    )
                else:
                    available.append(source)
            except memory_sources.RetentionFailed:
                raise
            except (APIError, OSError, UnicodeError) as exc:
                unavailable.append({"id": source["id"], "reason": str(exc)})
                # Search can still expose a clearly versioned saved checkpoint
                # when the live generation disappeared. Preparation remains
                # incomplete: a retained prefix cannot stand in for later work.
                if source.get("current") and not source.get("unavailable"):
                    retained = [
                        s
                        for s in catalog["retained"].values()
                        if s["id"] == source["id"] and not s.get("unavailable")
                    ]
                    if retained:
                        try:
                            loaded = self._read_native(key, retained[-1])
                            available.append({**loaded, "retained_fallback": True})
                        except (APIError, OSError, UnicodeError):
                            pass
        if catalog.get("retrieval"):
            available, missing = memory_records.retained(
                catalog, available, native_reader=self._read_native
            )
            unavailable.extend(missing)
            available.extend(memory_records.project(catalog, available))
        return available, unavailable

    @staticmethod
    def _read_catalog(catalog: dict[str, Any], handle: str) -> dict[str, Any]:
        """Exact original reads need one source, not every conversation generation."""
        match = re.fullmatch(r"([a-f0-9]{32}):([a-f0-9]{64})", handle)
        if match is None:
            raise APIError(400, "Invalid memory source handle")
        source = next((s for s in catalog["sources"] if s["id"] == match[1]), None)
        if source is None:
            # Derived revisions/checkpoints still require all their evidence.
            return catalog
        retained = catalog["retained"].get(handle)
        if retained is not None and not source.get("unavailable"):
            source = retained
        return {
            **catalog,
            "sources": [source],
            "retained": {handle: retained} if retained is not None else {},
            "text_retained": {k: v for k, v in catalog["text_retained"].items() if k == handle},
            "canonical": {"revisions": [], "links": [], "checkpoints": []},
            "current_revision": None,
            "missing_identity": False,
        }

    @staticmethod
    def _catalog_valid(captured: dict[str, Any], current: dict[str, Any]) -> bool:
        """New sources may arrive; captured sources and their grants must be unchanged."""
        # Retrieval is an as-of read. An unrelated new hook event need not abort
        # it, but edits, removals, scope changes and derived-state changes do.
        if {k: v for k, v in captured.items() if k != "sources"} != {
            k: v for k, v in current.items() if k != "sources"
        }:
            return False
        latest = {s["id"]: s for s in current["sources"]}
        return all(latest.get(s["id"]) == s for s in captured["sources"])

    async def operate(self, key: str, action: str, query: dict[str, list[str]]) -> dict[str, Any]:
        allowed = {
            "view": {
                "revision",
                "checkpoint",
                "claims_cursor",
                "claims_limit",
                "revisions_cursor",
                "revisions_limit",
            },
            "revisions": {"cursor", "limit"},
            "sources": {"kind", "limit", "cursor"},
            "items": {"category"},
            "search": {"q", "limit"},
            "read": {"source", "record", "offset", "limit"},
            "related": {"source", "record", "limit", "cursor"},
        }
        if (
            action not in allowed
            or set(query) - allowed[action]
            or any(len(v) != 1 for v in query.values())
        ):
            raise APIError(400, "Unknown memory operation or query parameter")
        # Keep a canceled HTTP client from releasing a per-session index lock
        # while its worker is still writing. Different sessions have separate indexes.
        task = asyncio.create_task(self._operate(key, action, query))
        self.tasks.add(task)

        def finished(done: asyncio.Task[dict[str, Any]]) -> None:
            self.tasks.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        return await asyncio.shield(task)

    def reconciled(self, key: str, catalog: dict[str, Any]) -> dict[str, Any] | None:
        from duckterm import memory_reconcile

        scope = memory_records.current_scope(key, catalog["canonical"]["revisions"])
        return memory_reconcile.latest(self.server.digests, key, scope) if scope else None

    async def _operate(self, key: str, action: str, query: dict[str, list[str]]) -> dict[str, Any]:
        if action == "items":
            # A handoff can leave older facts out; this lists every current item.
            from duckterm import memory_contract

            category = query.get("category", [""])[0]
            if category and category not in memory_contract.CATEGORIES:
                raise APIError(400, "Unknown memory item category")
            saved = self.reconciled(key, self.catalog(key, retrieval=True)) or {}
            return {
                "items": [
                    {k: item[k] for k in ("id", "kind", "text", "refs")}
                    for item in saved.get("items", [])
                    if not category or memory_contract.category(item["kind"]) == category
                ]
            }
        if action == "revisions":
            return memory_view.revision_headers(
                self.server.history._conn,
                key,
                cursor=query.get("cursor", [None])[0],
                limit=self._number(query, "limit", 20, 1, 100),
            )
        async with self.locks.setdefault(key, asyncio.Lock()):
            catalog = self.catalog(key, retrieval=True)
            read_catalog = (
                self._read_catalog(catalog, query.get("source", [""])[0])
                if action == "read"
                else catalog
            )
            sources, unavailable = await asyncio.to_thread(self.materialize, read_catalog)
            coverage = {
                "available": len(sources),
                "unavailable": unavailable,
                "complete": not unavailable,
                "scope": "own_session",
                "selection": "requested_source" if read_catalog is not catalog else "catalog",
                "consistency": "captured_sources",
                "unprocessed_attachments": sum(
                    s.get("unprocessed_attachments", 0) for s in sources
                ),
            }
            result: dict[str, Any] = {"coverage": coverage}
            if action == "view":
                if "checkpoint" in query:
                    if {"revision", "claims_cursor", "claims_limit"} & query.keys():
                        raise APIError(400, "Choose checkpoint or revision/current memory scope")
                    result.update(
                        await asyncio.to_thread(
                            memory_view.checkpoint,
                            catalog,
                            sources,
                            query["checkpoint"][0],
                            cursor=query.get("revisions_cursor", [None])[0],
                            limit=self._number(query, "revisions_limit", 20, 1, 100),
                        )
                    )
                else:
                    result.update(
                        await asyncio.to_thread(
                            memory_view.project,
                            catalog,
                            sources,
                            query.get("revision", [None])[0],
                            claims_cursor=query.get("claims_cursor", [None])[0],
                            claims_limit=self._number(query, "claims_limit", 25, 1, 100),
                            revisions_cursor=query.get("revisions_cursor", [None])[0],
                            revisions_limit=self._number(query, "revisions_limit", 20, 1, 100),
                            items=self.reconciled(key, catalog),
                        )
                    )
            elif action == "sources":
                kind = query.get("kind", [""])[0]
                cursor = query.get("cursor", [""])[0]
                if len(kind) > 32 or len(cursor) > 128:
                    raise APIError(400, "Invalid source listing query")
                limit = self._number(query, "limit", 20, 1, 100)

                def source_cursor(source: dict[str, Any]) -> str:
                    # Preserve current-before-retained ordering, while giving
                    # each version a distinct cursor at a page boundary.
                    order = 0 if source.get("current") else 1
                    return f"{source['id']}:{order}:{source['version']}"

                selected = sorted(
                    (
                        s
                        for s in sources
                        if source_cursor(s) > cursor and (not kind or s["kind"] == kind)
                    ),
                    key=source_cursor,
                )
                result["sources"] = [
                    {
                        k: s[k]
                        for k in (
                            "id",
                            "kind",
                            "title",
                            "version",
                            "runtime",
                            "native_id",
                            "current",
                            "retained",
                            "revision_id",
                            "checkpoint_id",
                        )
                        if k in s
                    }
                    for s in selected[:limit]
                ]
                result["next_cursor"] = (
                    source_cursor(selected[limit - 1]) if len(selected) > limit else None
                )
            elif action == "search":
                text = query.get("q", [""])[0].strip()
                if not text or len(text.encode()) > 1024:
                    raise APIError(400, "Search text must contain 1–1024 UTF-8 bytes")
                limit = self._number(query, "limit", 20, 1, 50)

                def search() -> list[dict[str, Any]]:
                    path = memory_sources.directory(key) / "index.sqlite3"
                    try:
                        return memory_index.query(path, sources, text, limit)
                    except sqlite3.DatabaseError:
                        # Only this derived, per-session cache is discarded.
                        path.unlink(missing_ok=True)
                        return memory_index.query(path, sources, text, limit)

                matches = await asyncio.to_thread(search)
                identities = {(m["source_id"], m["version"], m["record_id"]) for m in matches}
                records_by_ref = {
                    (s["id"], s["version"], r["id"]): r
                    for s in sources
                    for r in s["records"]
                    if (s["id"], s["version"], r["id"]) in identities
                }
                for found in matches:
                    found["source"] = found["source_id"] + ":" + found["version"]
                    record = records_by_ref[
                        (found["source_id"], found["version"], found["record_id"])
                    ]
                    found["role"] = record["role"]
                    if record["role"] == "derived_claim":
                        for name in ("kind", "state", "preview", "preview_truncated"):
                            found[name] = record[name]
                        found.update(
                            memory_lifecycle.effective(
                                json.loads(record["text"]), catalog.get("lifecycle", []), sources
                            )
                        )
                result["results"] = matches
            elif action == "related":
                handle = query.get("source", [""])[0]
                record = query.get("record", [""])[0]
                memory_graph.resolve(sources, {"source": handle, "record": record})
                result.update(
                    await asyncio.to_thread(
                        memory_graph.related,
                        catalog,
                        sources,
                        handle,
                        record,
                        self._number(query, "limit", 20, 1, 50),
                        query.get("cursor", [None])[0],
                    )
                )
            else:
                handle = query.get("source", [""])[0]
                match = re.fullmatch(r"([a-f0-9]{32}):([a-f0-9]{64})", handle)
                if match is None:
                    raise APIError(400, "Invalid memory source handle")
                source = next(
                    (s for s in sources if s["id"] == match[1] and s["version"] == match[2]), None
                )
                if source is None or source["version"] != match[2]:
                    retained = catalog["retained"].get(handle)
                    if retained is not None and not retained.get("unavailable"):
                        source = await asyncio.to_thread(memory_sources.read_native, key, retained)
                        sources.append(source)
                    else:
                        raise APIError(409, "Memory source changed or was removed; search again")
                record_id = query.get("record", [""])[0]
                records = source["records"]
                if record_id:
                    # Old locators addressed a whole native line. A mixed line
                    # now has typed groups; reading its old ID still returns
                    # all groups with their roles, without duplicating evidence.
                    records = [
                        r
                        for r in records
                        if r["id"] == record_id
                        or (
                            source["kind"] == "conversation"
                            and record_id.isdecimal()
                            and r["id"].startswith(record_id + ":")
                        )
                    ]
                    if not records:
                        raise APIError(404, "Memory record is unavailable")
                text = "\n\n".join(str(r["role"]) + ": " + r["text"] for r in records)
                offset = self._number(query, "offset", 0, 0, len(text))
                limit = self._number(query, "limit", 8000, 1, 16000)
                end = min(len(text), offset + limit)
                result.update(
                    source=handle,
                    title=source["title"],
                    text=text[offset:end],
                    offset=offset,
                    next_offset=end if end < len(text) else None,
                )
                if source["kind"] == "revision":
                    result["current_claim_states"] = [
                        {
                            "record": r["id"],
                            **memory_lifecycle.effective(
                                json.loads(r["text"]), catalog.get("lifecycle", []), sources
                            ),
                        }
                        for r in records
                        if r["role"] == "derived_claim"
                    ]
            if not self._catalog_valid(catalog, self.catalog(key, retrieval=True)):
                raise APIError(409, "Memory permissions or sources changed; retry")
            # File replacement between worker completion and response must not
            # publish a stale excerpt, even when size and mtime were preserved.
            for source in sources:
                if (
                    source.get("fence") is not None
                    and file_version(source["path"]) != source["fence"]
                ):
                    raise APIError(409, "Conversation changed; retry")
            return result

    @staticmethod
    def _number(query: dict[str, list[str]], key: str, default: int, low: int, high: int) -> int:
        try:
            value = int(query.get(key, [str(default)])[0])
        except ValueError as exc:
            raise APIError(400, "Invalid " + key) from exc
        if not low <= value <= high:
            raise APIError(400, "Invalid " + key)
        return value

    async def link(
        self,
        key: str,
        body: Any,
        headers: dict[str, str],
        *,
        lifecycle: bool = False,
        owner: bool = False,
    ) -> dict[str, Any]:
        async with self.locks.setdefault(key, asyncio.Lock()):
            catalog = self.catalog(key, retrieval=True)
            sources, _ = await asyncio.to_thread(self.materialize, catalog)
            request = (
                memory_lifecycle.request(body, sources, catalog)
                if lifecycle
                else memory_graph.request(body, sources)
            )
            namespace = "memory_lifecycle_v1" if lifecycle else "memory_link_v1"
            identity = fingerprint([key, namespace, request["request_key"]])
            content_hash = fingerprint(request)
            old = next((r for r in catalog["canonical"]["links"] if r["id"] == identity), None)
            if old and old["content_hash"] != content_hash:
                raise APIError(
                    409, "Memory link request_key was already used for different content"
                )
            text_refs, native_refs = {}, {}
            for ref in [request["from"], request["to"], *request["evidence"]]:
                source, _ = memory_graph.resolve(sources, ref)
                if source["kind"] == "conversation":
                    saved = await asyncio.to_thread(
                        memory_sources.read_native, key, source, retain=True
                    )
                    if saved["version"] != source["version"]:
                        raise APIError(409, "Conversation changed before link retention")
                    native_refs[ref["source"]] = {
                        **{
                            k: saved[k]
                            for k in (
                                "id",
                                "runtime",
                                "native_id",
                                "cwd",
                                "path",
                                "snapshot",
                                "records_sha256",
                            )
                        },
                        "root": catalog["root"],
                    }
                elif source["kind"] not in {"revision", "checkpoint", "attachment"}:
                    text_refs[ref["source"]] = await asyncio.to_thread(
                        memory_versions.retain, key, source, catalog["root"]
                    )
            now = int(time.time() * 1000)
            value = {
                **request,
                "id": identity,
                "content_hash": content_hash,
                "root": catalog["root"],
                "provenance": {
                    "kind": "explicit_claim_transition" if lifecycle else "agent_assertion",
                    "author": "owner" if owner else key,
                    "created_at": now,
                    "authority": ("owner" if owner else "owning_session") if lifecycle else "none",
                },
                "retained_sources": list(text_refs.values()),
                "memory_sources": list(native_refs.values()),
            }
            conn = self.server.history._conn
            with transaction(conn):
                if owner:
                    from duckterm.helpers import security

                    if not security.token_valid(headers, self.server.token):
                        raise APIError(403, "Owner access changed")
                elif self.server.history.session_api.authenticate(headers) != key:
                    raise APIError(403, "Session access changed")
                if fingerprint(catalog) != fingerprint(self.catalog(key, retrieval=True)):
                    raise APIError(409, "Memory permissions or sources changed; retry")
                for source in sources:
                    if source.get("fence") and file_version(source["path"]) != source["fence"]:
                        raise APIError(409, "Conversation changed before saving link")
                if old:
                    return {
                        "relation": {
                            k: old[k]
                            for k in ("id", "from", "to", "relation", "evidence", "provenance")
                        },
                        "replayed": True,
                    }
                if lifecycle:
                    memory_lifecycle.validate_new(value, catalog["canonical"]["links"])
                # A request key is session scoped even after a sharing-scope move.
                existing = conn.execute(
                    "SELECT id FROM digest_items WHERE id=?", (identity,)
                ).fetchone()
                if existing:
                    raise APIError(409, "Memory link request_key already exists in another scope")
                conn.execute(
                    "INSERT INTO digest_items VALUES (?, ?, ?, ?, 'active', ?, ?)",
                    (identity, key, memory_records.LINK_BUCKET, json.dumps(value), now, now),
                )
            return {
                "relation": {
                    k: value[k] for k in ("id", "from", "to", "relation", "evidence", "provenance")
                },
                "replayed": False,
            }

    async def session_request(
        self, method: str, path: str, headers: dict[str, str], body: bytes = b""
    ) -> dict[str, Any]:
        api = self.server.history.session_api
        key = api.authenticate(headers)
        parsed = urllib.parse.urlsplit(path)
        action = parsed.path.removeprefix("/api/v1/session/memory/")
        if method == "POST" and action in {"link", "claim"}:
            if parsed.query or len(body) > 32768:
                raise APIError(400, "Invalid memory link request")
            try:
                request = json.loads(body)
            except (ValueError, UnicodeError) as exc:
                raise APIError(400, "Invalid memory link JSON") from exc
            result = await self.link(key, request, headers, lifecycle=action == "claim")
        elif method == "GET" and action not in {"link", "claim"}:
            query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            if action == "sessions":
                if set(query) - {"limit", "cursor"} or any(len(v) != 1 for v in query.values()):
                    raise APIError(400, "Invalid linked-session query")
                cursor = query.get("cursor", [""])[0]
                if len(cursor) > 128:
                    raise APIError(400, "Invalid linked-session cursor")
                result = memory_access.sessions(
                    self.server, key, self._number(query, "limit", 20, 1, 100), cursor
                )
            else:
                # New own-session endpoints do not inherit linked-source access
                # merely by being added to operate(). Keep their query contract.
                if "session" in query and action not in {
                    "view",
                    "sources",
                    "search",
                    "read",
                    "related",
                }:
                    raise APIError(400, "This memory operation does not accept a source session")
                selected = query.pop("session", [key])
                if len(selected) != 1 or not selected[0] or len(selected[0]) > 128:
                    raise APIError(400, "Invalid source session")
                source = selected[0]
                access = (
                    memory_access.authorize(self.server, key, source) if source != key else None
                )
                result = await self.operate(source, action, query)
                if access is not None:
                    if memory_access.authorize(self.server, key, source) != access:
                        raise APIError(409, "Memory link changed during retrieval; retry")
                    result["coverage"]["scope"] = "linked_session"
                    result["source_session"] = source
                    result["relation"] = access["relation"]
        else:
            raise APIError(405, "Use GET for memory retrieval or POST for a typed link")
        # Enrollment/token may have been revoked during a worker read.
        if api.authenticate(headers) != key:
            raise APIError(403, "Session access changed")
        return result
