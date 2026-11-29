import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { memorySwitchAvailable, memorySwitchService } from "./memorySwitchTransport";
import { initialMemorySwitch, memorySwitchReducer, type SwitchSelection, type SwitchSubmission } from "./memorySwitchState";
import { sessionRef } from "./hostTransport";
import type { RestartOptions } from "./api";

vi.mock("./api", async importOriginal => ({ ...await importOriginal<typeof import("./api")>(), authHeaders: (extra = {}) => ({ "X-Duckterm-Token": "test-owner", ...extra }) }));
const selection: SwitchSelection = { sessionRef: "same.id", sourceGeneration: "generation-a",
  sourceHarness: "claude-code", harness: "codex", model: { mode: "explicit", id: "gpt-6-astra" } };
const binding = { session_key: "same.id", source_generation: "generation-a",
  target: { harness: "codex", model: { mode: "explicit", id: "gpt-6-astra" } } };
const prepId = "a".repeat(32);
const snapshotId = "b".repeat(64);
const prepared = {
  version: 1, preparation_id: prepId, request_key: "another-dialog-lease", sequence: 4,
  binding, state: "ready", coverage: { state: "partial", available_text: "processed", retrieval: "available",
    retention: "retained_snapshot", source_count: 3, covered_source_count: 3, gap_count: 1,
    gaps: [{ source_id: "source1", kind: "unread_attachment", reason: "Image not interpreted", blocking: false }],
    has_more: false, details_cursor: null },
  proof: { snapshot_id: snapshotId, revision_id: "revision1", prepared_at: 1000, expires_at: 2000,
    resolved_model: "gpt-6-astra", overview: "Continue this work." },
};
const submission: SwitchSubmission = { scope: { selection, controllerId: "dialog1", attempt: 1 },
  requestKey: "switch:1", interrupt: false, proof: { selection, preparationId: prepId, snapshotId, expiresAt: 2000 } };
const receipt = { id: "op1", request_key: "switch:1", sequence: 1, binding, preparation_id: prepId,
  status: "queued", can_cancel: true, process_state: "source_running", error: null, code: null,
  target_generation: null, configured_model: null };
const brief = "Keep the café notes 🦆";
const details = { preparation_id: prepId, snapshot_id: snapshotId,
  brief: { text: brief, utf8_bytes: new TextEncoder().encode(brief).length, budget_bytes: 32000 },
  sources: [{ source_id: "source1", source_version: "c".repeat(64), read_handle: `source1:${"c".repeat(64)}` }],
  gaps: [], next_cursor: "50" };
const fetchMock = vi.fn();
function response(value: unknown, status = 200) { fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(value), { status })); }
beforeEach(() => { vi.stubGlobal("fetch", fetchMock); });
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });

it.each(["oldest_unprocessed_first", "newest_unprocessed_first"])("accepts %s without rewriting the opaque selection plan", async order => {
  const plan = { available_records: 47, processed_records: 0, pending_records: 47, default_records: 20, selected_records: 20,
    remaining_records: 27, order, selection_plan: { version: order === "newest_unprocessed_first" ? 2 : 1, ...(order === "newest_unprocessed_first" ? { order } : {}), boundary: "frozen" } };
  response(plan);
  expect(await memorySwitchService(selection).plan()).toEqual(plan);
});
it("accepts an all default and an older host's batch_records without passing it on", async () => {
  const plan = { available_records: 2014, processed_records: 0, pending_records: 2014, default_records: "all", selected_records: 2014,
    remaining_records: 0, order: "oldest_unprocessed_first", selection_plan: { version: 1, boundary: "frozen" } };
  response(plan);
  expect(await memorySwitchService(selection).plan()).toEqual(plan);
  response({ ...plan, default_records: 20, selected_records: 20, remaining_records: 1994, batch_records: 20 });
  expect(await memorySwitchService(selection).plan()).toEqual({ ...plan, default_records: 20, selected_records: 20, remaining_records: 1994 });
});
it("rejects a selected count that disagrees with an all default", async () => {
  response({ available_records: 47, processed_records: 0, pending_records: 47, default_records: "all", selected_records: 20,
    remaining_records: 27, order: "oldest_unprocessed_first", selection_plan: {} });
  await expect(memorySwitchService(selection).plan()).rejects.toMatchObject({ code: "invalid_response" });
});
it("rejects unknown plan ordering", async () => {
  response({ available_records: 47, processed_records: 0, pending_records: 47, default_records: 20, selected_records: 20,
    remaining_records: 27, order: "random", selection_plan: {} });
  await expect(memorySwitchService(selection).plan()).rejects.toMatchObject({ code: "invalid_response" });
});

it.each([
  ["oldest_unprocessed_first", "oldest_unprocessed_first"],
  ["newest_unprocessed_first", "oldest_unprocessed_first"],
  ["oldest_unprocessed_first", "newest_unprocessed_first"],
])("refuses v2 handoff order mismatch: preview %s, token %s", async (order, tokenOrder) => {
  response({ available_records: 47, processed_records: 0, pending_records: 47, default_records: 20, selected_records: 20,
    remaining_records: 27, order, selection_plan: { version: 2, order: tokenOrder } });
  await expect(memorySwitchService(selection).plan()).rejects.toBeInstanceOf(Error);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0][1].method).toBe("GET");
});
it("refuses a v2 oldest token before sending a preparation mutation", async () => {
  await expect(memorySwitchService(selection).prepare("bad-order", {
    plan: { version: 2, order: "oldest_unprocessed_first" }, records: 20,
  })).rejects.toMatchObject({ code: "selection_order_changed" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("passes an explicit v2 newest token unchanged to preparation", async () => {
  response({ ...prepared, state: "preparing" }, 202);
  const selected = { plan: { version: 2, order: "newest_unprocessed_first", boundary: "frozen" }, records: 20 };
  await memorySwitchService(selection).prepare("newest", selected);
  expect(JSON.parse(fetchMock.mock.calls[0][1].body).selection).toEqual(selected);
});

it("starts preparation with exact binding and auth, without starting a restart", async () => {
  response({ ...prepared, state: "preparing", phase: "reading", sequence: 0 }, 202);
  const service = memorySwitchService(selection);
  const value = await service.prepare("dialog:1");
  expect(value.result.phase).toBe("preparing");
  const [path, init] = fetchMock.mock.calls[0];
  expect(path).toBe("/sessions/same.id/restart-preparation");
  expect(init.headers).toMatchObject({ "X-Duckterm-Token": "test-owner", "Content-Type": "application/json" });
  expect(JSON.parse(init.body)).toEqual({ request_key: "dialog:1", binding });
  expect(fetchMock).toHaveBeenCalledTimes(1);
});
it("passes the chosen bounded count to preparation without changing the target binding", async () => {
  response({ ...prepared, state: "preparing", phase: "reading", sequence: 0 }, 202);
  await memorySwitchService(selection).prepare("dialog:bounded", { plan: { version: 1 }, records: 20 });
  const body = JSON.parse(fetchMock.mock.calls[0][1].body);
  expect(body).toEqual({ request_key: "dialog:bounded", binding,
    selection: { plan: { version: 1 }, records: 20 } });
});
it("accepts a shared-job poll with a different lease and maps readiness into state", async () => {
  response(prepared);
  const value = await memorySwitchService(selection).preparation(prepId);
  const state = memorySwitchReducer(initialMemorySwitch(selection, "dialog1"), { type: "prepare" });
  const next = memorySwitchReducer(state, { type: "prepared", scope: state.scope, sequence: value.sequence, result: value.result });
  expect(next.phase).toBe("ready");
  expect(next.proof?.snapshotId).toBe(snapshotId);
  expect(value.coverage.gaps[0].blocking).toBe(false);
  expect(fetchMock.mock.calls[0][1].headers).toMatchObject({ "X-Duckterm-Token": "test-owner" });
});
it.each([
  { version: 2 }, { preparation_id: "other" },
  { binding: { ...binding, session_key: "other" } },
  { binding: { ...binding, source_generation: "generation-b" } },
  { binding: { ...binding, target: { ...binding.target, model: { mode: "default" } } } },
  { coverage: { ...prepared.coverage, available_text: "not_processed" } },
  { coverage: { ...prepared.coverage, gaps: [{ ...prepared.coverage.gaps[0], blocking: true }] } },
])("rejects inconsistent preparation response %j", async patch => {
  response({ ...prepared, ...patch });
  await expect(memorySwitchService(selection).preparation(prepId)).rejects.toMatchObject({ code: "invalid_response" });
});
it.each(["incomplete_source", "stale_source", "failed", "canceled"])("preserves preparation state %s", async state => {
  response({ ...prepared, state, reason: "Source changed", retryable: state === "failed" });
  expect((await memorySwitchService(selection).preparation(prepId)).result.phase).toBe(state);
});
it("reads full Unicode brief and pages exact source handles bound to the snapshot", async () => {
  response(details);
  const data = await memorySwitchService(selection).details(prepId, snapshotId, "50");
  expect(data.brief.text).toBe(brief);
  expect(data.sources).toEqual(details.sources);
  expect(data.nextCursor).toBe("50");
  expect(fetchMock.mock.calls[0][0]).toBe(`/sessions/same.id/restart-preparation/${prepId}?detail=full&cursor=50`);
});
it.each([
  { snapshot_id: "stale" }, { brief: { ...details.brief, utf8_bytes: brief.length } },
  { brief: { ...details.brief, budget_bytes: 5 } },
  { sources: [{ ...details.sources[0], read_handle: "/tmp/arbitrary" }] },
])("rejects incomplete or wrongly bound detail %j", async patch => {
  response({ ...details, ...patch });
  await expect(memorySwitchService(selection).details(prepId, snapshotId)).rejects.toMatchObject({ code: "invalid_response" });
});
it("releases only the dialog lease and never calls restart cancellation", async () => {
  response({ released: true });
  await memorySwitchService(selection).release(prepId, "dialog:1");
  expect(fetchMock).toHaveBeenCalledWith(`/sessions/same.id/restart-preparation/${prepId}?request_key=dialog%3A1`, expect.objectContaining({ method: "DELETE" }));
  expect(fetchMock).toHaveBeenCalledTimes(1);
});
it("uses existing restart with proof and idempotency key only on explicit switch", async () => {
  response(receipt, 202);
  const result = await memorySwitchService(selection).switch(submission);
  expect(result.phase).toBe("queued");
  expect(fetchMock.mock.calls[0][0]).toBe("/sessions/same.id/restart");
  expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ harness: "codex", model: "gpt-6-astra",
    interrupt: false, request_key: "switch:1", memory: { version: 1, preparation_id: prepId,
      snapshot_id: snapshotId, source_generation: "generation-a" } });
});
it("reconciles a lost response using the original key and does not retry POST", async () => {
  fetchMock.mockRejectedValueOnce(new TypeError("Network lost"));
  const service = memorySwitchService(selection);
  await expect(service.switch(submission)).rejects.toThrow("Network lost");
  response({ ...receipt, status: "restarting", can_cancel: false, sequence: 2, process_state: "source_stopped" });
  const value = await service.operation(submission);
  expect(value).toMatchObject({ phase: "switching", processState: "source_stopped" });
  expect(fetchMock.mock.calls.map(c => c[1].method)).toEqual(["POST", "GET"]);
  expect(fetchMock.mock.calls[1][0]).toBe("/sessions/same.id/restart?request_key=switch%3A1");
});
it("cancels the exact queued operation and returns acknowledged status", async () => {
  response({ ...receipt, status: "canceled", can_cancel: false });
  expect((await memorySwitchService(selection).cancel(submission, "op1")).phase).toBe("canceled");
  expect(fetchMock.mock.calls[0][0]).toBe("/sessions/same.id/restart?operation_id=op1");
});
it.each([{ request_key: "other" }, { preparation_id: "other" }, { binding: { ...binding, source_generation: "other" } }])(
  "rejects an operation that belongs to a different request/proof %j", async patch => {
    response({ ...receipt, ...patch });
    await expect(memorySwitchService(selection).operation(submission)).rejects.toMatchObject({ code: "invalid_response" });
  });
it("preserves structured failure and unknown process state instead of parsing text", async () => {
  response({ error: "The original process was stopped", code: "launch_failed", process_state: "source_stopped", retryable: false }, 409);
  await expect(memorySwitchService(selection).switch(submission)).rejects.toMatchObject({ status: 409, code: "launch_failed", processState: "source_stopped", retryable: false });
  response({ error: "Not found", code: "preparation_expired" }, 409);
  await expect(memorySwitchService(selection).preparation(prepId)).rejects.toMatchObject({ processState: "unknown", code: "preparation_expired" });
});
it("preserves server-reported target generation and an unreported configured model", async () => {
  response({ ...receipt, status: "completed", can_cancel: false, process_state: "target_running", target_generation: "generation-b" });
  expect(await memorySwitchService(selection).operation(submission)).toMatchObject({ phase: "completed", targetGeneration: "generation-b", configuredModel: null });
});
it("does not issue remote memory requests or malformed paths", async () => {
  const remote = memorySwitchService({ ...selection, sessionRef: sessionRef("remote-host", "same.id") });
  await expect(remote.prepare("dialog1")).rejects.toMatchObject({ code: "unsupported" });
  await expect(memorySwitchService(selection).preparation("../escape")).rejects.toMatchObject({ code: "invalid_request" });
  expect(fetchMock).not.toHaveBeenCalled();
});
it("passes abort signals to local reads and treats absent or unknown capability as unavailable", async () => {
  const controller = new AbortController();
  fetchMock.mockImplementationOnce(() => new Promise(() => {}));
  const pending = memorySwitchService(selection).preparation(prepId, controller.signal);
  const assertion = expect(pending).rejects.toMatchObject({ name: "AbortError" });
  controller.abort();
  await assertion;
  expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true);
  const options = { current: { harness: "claude-code", model: "", conversation_generation: "gen" },
    memory_switch: { version: 1, available: true }, resume_restart: { available: true }, harnesses: [] } satisfies RestartOptions;
  expect(memorySwitchAvailable(options)).toBe(true);
  expect(memorySwitchAvailable({ ...options, memory_switch: { version: 2, available: true } })).toBe(false);
  expect(memorySwitchAvailable({ ...options, memory_switch: undefined })).toBe(false);
  expect(memorySwitchAvailable({ ...options, current: { harness: "claude-code", model: "" } })).toBe(false);
});

const maintained = {
  method: "maintained", summary_revision_id: "revision1", summary_generated_at: 900,
  summary_state: "partial", available_records: 500, summarized_records: 120,
  included_records: 8, omitted_records: 372,
};
it.each(["partial", "unavailable", "current", "legacy"])("accepts a valid maintained packet with %s summary coverage", async state => {
  const h = { ...maintained, summary_state: state,
    ...(state === "unavailable" || state === "legacy" ? { summarized_records: 0, omitted_records: 492 } : {}),
    ...(state === "unavailable" ? { summary_revision_id: null, summary_generated_at: null } : {}),
    ...(state === "current" ? { summarized_records: 500, included_records: 0, omitted_records: 0 } : {}),
  };
  response({ ...prepared, coverage: { ...prepared.coverage, handoff: h,
    available_text: state === "current" ? "processed" : state === "partial" ? "partial" : "not_processed" },
    proof: { ...prepared.proof, revision_id: h.summary_revision_id } });
  const value = await memorySwitchService(selection).prepare("maintained-dialog");
  expect(value.result.phase).toBe("ready");
  expect(value.coverage.handoff).toEqual(h);
  expect(value.revisionId).toBe(h.summary_revision_id);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock.mock.calls[0][0]).toMatch(/restart-preparation$/);
});
it.each([
  { handoff: { ...maintained, method: "future" } },
  { handoff: { ...maintained, summarized_records: 501 } },
  { handoff: { ...maintained, included_records: 9 } },
  { handoff: { ...maintained, summary_revision_id: null } },
  { handoff: { ...maintained, summary_state: "current" } },
  { handoff: { ...maintained, summary_state: "unavailable" } },
  { retrieval: "partial" }, { retention: "native_conditional" },
  { available_text: "processed" },
  { gap_count: 2, has_more: false, details_cursor: null },
  { gaps: [{ ...prepared.coverage.gaps[0], blocking: true }] },
])("refuses inconsistent maintained coverage or incomplete retrieval %j", async patch => {
  response({ ...prepared, coverage: { ...prepared.coverage, available_text: "partial", handoff: maintained, ...patch } });
  await expect(memorySwitchService(selection).preparation(prepId)).rejects.toMatchObject({ code: "invalid_response" });
});
it("does not accept a maintained proof pointing to another summary revision", async () => {
  response({ ...prepared, coverage: { ...prepared.coverage, available_text: "partial", handoff: maintained },
    proof: { ...prepared.proof, revision_id: "different-revision" } });
  await expect(memorySwitchService(selection).preparation(prepId)).rejects.toMatchObject({ code: "invalid_response" });
});
it("keeps nonblocking source-detail pagination available on a ready maintained packet", async () => {
  response({ ...prepared, coverage: { ...prepared.coverage, available_text: "partial", handoff: maintained,
    gap_count: 60, has_more: true, details_cursor: "50", gaps: Array.from({ length: 50 }, () => prepared.coverage.gaps[0]) } });
  const value = await memorySwitchService(selection).preparation(prepId);
  expect(value.result.phase).toBe("ready");
  expect(value.coverage.has_more).toBe(true);
  expect(value.coverage.gap_count).toBe(60);
});

const spanHandoff = {
  method: "independent_spans", summary_revision_id: "revision1", summary_generated_at: 900,
  summary_state: "current", available_records: 100, eligible_records: 25, reference_only_records: 75,
  summarized_records: 25, included_records: 0, omitted_records: 75,
  coverage: { declared: true, unknown: false, omitted: [] },
};
it("accepts complete eligible span coverage without calling tool bodies unsummarized conversation", async () => {
  response({ ...prepared, coverage: { ...prepared.coverage, handoff: spanHandoff } });
  const value = await memorySwitchService(selection).prepare("spans");
  expect(value.result.phase).toBe("ready");
  expect(value.coverage.handoff).toEqual(spanHandoff);
});
it.each([
  { eligible_records: 26 }, { reference_only_records: 74 }, { included_records: 1 },
  { summarized_records: 24 }, { omitted_records: 74 },
  { coverage: { declared: false, unknown: false, omitted: [] } },
  { coverage: undefined },
])("rejects inconsistent independent-span coverage %j", async overrides => {
  response({ ...prepared, coverage: { ...prepared.coverage, handoff: { ...spanHandoff, ...overrides } } });
  await expect(memorySwitchService(selection).prepare("bad-spans")).rejects.toThrow("Invalid memory response");
});
it("preserves unknown coverage separately from an empty omitted list", async () => {
  response({ ...prepared, coverage: { ...prepared.coverage, handoff: { ...spanHandoff,
    coverage: { declared: true, unknown: true, omitted: [] } } } });
  const value = await memorySwitchService(selection).prepare("unknown-span-coverage");
  expect(value.coverage.handoff?.coverage).toEqual({ declared: true, unknown: true, omitted: [] });
});

it("decodes preparation counts and timestamps without inferring readiness", async () => {
  const progress = { stage: "assembling", started_at: 1000, updated_at: 1200, completed: 20, total: 20 };
  response({ ...prepared, state: "preparing", progress });
  const value = await memorySwitchService(selection).preparation(prepId);
  expect(value.progress).toEqual({ stage: "assembling", startedAt: 1000, updatedAt: 1200, completed: 20, total: 20 });
  expect(value.result.phase).toBe("preparing");
  response({ ...prepared, state: "preparing", progress: { stage: "capturing", started_at: 1000, updated_at: 1000 } });
  expect((await memorySwitchService(selection).preparation(prepId)).progress?.total).toBeUndefined();
  response(prepared);
  expect((await memorySwitchService(selection).preparation(prepId)).progress).toBeUndefined();
});
// The summary step reports this between writing and checking. Rejecting it
// failed every switch that had records to summarize (2026-11-28).
it("accepts the reconciling stage the summary step reports", async () => {
  response({ ...prepared, state: "preparing", progress: { stage: "reconciling", started_at: 1000, updated_at: 1200, completed: 3, total: 3 } });
  const value = await memorySwitchService(selection).preparation(prepId);
  expect(value.progress?.stage).toBe("reconciling");
  expect(value.result.phase).toBe("preparing");
});
it.each([
  { stage: "invented" }, { started_at: -1 }, { updated_at: 999 }, { total: 10 },
  { completed: -1, total: 20 }, { completed: 21, total: 20 }, { completed: 1.5, total: 20 },
  { completed: 1, total: "20" }, { completed: 1 },
])("rejects malformed progress %j", async patch => {
  response({ ...prepared, progress: { stage: "checking", started_at: 1000, updated_at: 1000, ...patch } });
  await expect(memorySwitchService(selection).preparation(prepId)).rejects.toMatchObject({ code: "invalid_response" });
});
