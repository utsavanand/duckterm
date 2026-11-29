import { sessionRef } from "./hostTransport";
import { requestCheckpoint } from "./checkpointRequests";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { api } from "./api";
import { SessionActions } from "./SessionActions";
import { CODE, edition, FULL, LITE } from "./test/editions";
import type { SessionView } from "./types";
import { beginRecoveryUndo, finishRecoveryUndo, setRecoveryResumeAllowed, useRecoveryResumeBlocked } from "./resumeReadiness";
import { destinationRequest } from "./desktop";
const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock("./checkpointSelection", () => ({ chooseCheckpoint: (key: string) => requestCheckpoint(key) }));
vi.mock("./api", () => ({ api: { idleStop: vi.fn().mockResolvedValue({ enabled: false, minutes: 30 }), setIdleStop: vi.fn(), checkpointAttempt: vi.fn(), checkpoint: vi.fn() } }));
vi.mock("./ui", () => ({ useToast: () => toast }));
vi.mock("./useResumeSession", () => ({ useResumeSession: (key: string) => ({ resuming: false, recoveryBlocked: useRecoveryResumeBlocked(key), resumeSession: vi.fn() }) }));
vi.mock("./desktop", () => ({ desktop: () => ({ currentTarget: "local" }), destinationRequest: vi.fn() }));
vi.mock("./RestartControls", () => ({ RestartControls: () => null }));
vi.mock("./ForkMergeDialog", () => ({ ForkMergeDialog: () => null }));
beforeEach(() => { vi.mocked(api.idleStop).mockResolvedValue({ enabled: false, minutes: 30 }); });
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.restoreAllMocks(); });
it("checkpoint closes the menu immediately and reports an uncertain transport result honestly", async () => {
  const close = vi.fn();
  const s = { key: "remote:build:one", label: "QA", state: "busy", startedAt: 1, runtime: "generic" } as SessionView;
  render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={close} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition(FULL) });
  vi.mocked(api.checkpoint).mockRejectedValueOnce(new Error("offline"));
  await act(async () => { fireEvent.click(screen.getByRole("menuitem", { name: "Checkpoint" })); });
  expect(api.checkpoint).toHaveBeenCalledWith(s.key, "manual", expect.any(String));
  expect(toast).toHaveBeenLastCalledWith("Checkpoint result not confirmed. Check the latest checkpoint before trying again.", "err");
  expect(close).toHaveBeenCalledOnce();
  vi.mocked(api.checkpoint).mockResolvedValueOnce({ id: "cp", label: "manual", created_at: 1, summary: "", saved: true, summary_state: "unavailable", export_reason: "markdown_unavailable", record: { prompts: [], files: [], tools: [], event_count: 0 } });
  await act(async () => { fireEvent.click(screen.getByRole("menuitem", { name: "Checkpoint" })); });
  expect(toast).toHaveBeenLastCalledWith("Summary unavailable · Markdown export unavailable", "ok");
  expect(close).toHaveBeenCalledTimes(2);
});

it("blocks local continuation while conversation Undo is unresolved, including after reopening the menu", async () => {
  const s = { key: "continue-undo", label: "Recovery", state: "stopped", startedAt: 1, runtime: "codex", launched: true } as SessionView;
  const open = () => render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={vi.fn()} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition(FULL) });
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  const first = open();
  try {
    expect(screen.getByRole("menuitem", { name: "Continue locally" })).toBeEnabled();
    act(() => { beginRecoveryUndo(s.key); });
    expect(screen.getByRole("menuitem", { name: "Continue locally" })).toBeDisabled();
    first.unmount(); open();
    await act(async () => { fireEvent.click(screen.getByRole("menuitem", { name: "Continue locally" })); });
    expect(confirm).not.toHaveBeenCalled();
    expect(destinationRequest).not.toHaveBeenCalled();
    act(() => { finishRecoveryUndo(s.key); });
    expect(screen.getByRole("menuitem", { name: "Continue locally" })).toBeDisabled();
    act(() => { setRecoveryResumeAllowed(s.key, true); });
    await act(async () => { fireEvent.click(screen.getByRole("menuitem", { name: "Continue locally" })); });
    expect(destinationRequest).toHaveBeenCalledExactlyOnceWith("local", "project-continue", { source_session: s.key });
  } finally { cleanup(); finishRecoveryUndo(s.key); setRecoveryResumeAllowed(s.key, true); }
});

it.each(["failed", "partial"] as const)("shows a %s summary outcome as an error even when its attempt record saved", async state => {
  const s = { key: "one", label: "QA", state: "busy", startedAt: 1, runtime: "generic" } as SessionView;
  const close = vi.fn();
  render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={close} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition(FULL) });
  vi.mocked(api.checkpoint).mockResolvedValueOnce({ id: "cp", label: "manual", created_at: 1, summary: "", saved: true, summary_state: "unavailable", summary_update: { state, reason: state === "failed" ? "provider_timeout" : "summary_coverage_partial" }, record: { prompts: [], files: [], tools: [], event_count: 0 } });
  await act(async () => { fireEvent.click(screen.getByRole("menuitem", { name: "Checkpoint" })); });
  expect(toast).toHaveBeenLastCalledWith(state === "failed" ? "Summary update failed · The summary provider timed out" : "Checkpoint failed · summary incomplete", "err");
  expect(close).toHaveBeenCalledOnce();
});

it.each([undefined, "parent"])("offers general merge for any session and merge back only for a child (%s)", parentKey => {
  const s = { key: "merge-source", label: "Source", state: "busy", startedAt: 1, runtime: "generic", parentKey } as SessionView;
  render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={vi.fn()} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition(FULL) });
  expect(screen.getByRole("menuitem", { name: "Merge with agent" })).toBeEnabled();
  expect(screen.queryAllByRole("menuitem", { name: "Merge back" })).toHaveLength(parentKey ? 1 : 0);
});
it.each([["Lite", LITE, 1], ["Code", CODE, 1], ["Full", FULL, 1], ["disabled continuity", FULL.filter(feature => !["handoff", "checkpoints"].includes(feature)), 0]] as const)("%s offers merge-back and checkpoint actions only with handoff and checkpoints", (_name, features, count) => {
  const s = { key: "fork", parentKey: "parent", label: "Fork", state: "idle", startedAt: 1, launched: true, runtime: "generic" } as SessionView;
  render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={vi.fn()} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition(features) });
  for (const name of ["Merge back", "Merge with agent", "Checkpoint"]) expect(screen.queryAllByRole("menuitem", { name })).toHaveLength(count);
  expect(screen.getByRole("menuitem", { name: "Rename" })).toBeInTheDocument();
});


it("does not enable remote idle stopping when this dashboard cannot show its Pulse updates", () => {
  const s = { key: sessionRef("another-mac", "agent"), label: "Remote", state: "idle", startedAt: 1, runtime: "codex", launched: true } as SessionView;
  render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={vi.fn()} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition([...FULL, "idle_stopping"]) });
  expect(screen.queryByRole("menuitemcheckbox", { name: "Stop after 30 minutes idle" })).toBeNull();
  expect(api.idleStop).not.toHaveBeenCalled();
});


it.each([false, true])("gates the idle-stop menu and request on the development flag (%s)", async enabled => {
  const s = { key: "agent", label: "Agent", state: "idle", startedAt: 1, runtime: "codex", launched: true } as SessionView;
  render(<SessionActions session={s} anchor={{ key: s.key, x: 10, y: 10, trigger: document.body }} onClose={vi.fn()} onFork={vi.fn()} onRename={vi.fn()} onDelete={vi.fn()} onNotes={vi.fn()} />, { wrapper: edition(enabled ? [...FULL, "idle_stopping"] : FULL) });
  if (enabled) {
    expect(await screen.findByRole("menuitemcheckbox", { name: "Stop after 30 minutes idle" })).toBeInTheDocument();
    expect(api.idleStop).toHaveBeenCalledWith("agent");
  } else {
    expect(screen.queryByRole("menuitemcheckbox", { name: "Stop after 30 minutes idle" })).toBeNull();
    expect(api.idleStop).not.toHaveBeenCalled();
  }
});
