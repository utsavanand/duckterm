import { ActionMenuContent, type ActionMenuIconName } from "./ActionMenuContent";
import { FloatButton } from "./floatingAgents";
import { IdleStopToggle } from "./IdleStopControls";
import { MoveSessionFolderDialog } from "./MoveSessionFolderDialog";
import { useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { requestArchive } from "./ArchiveUndo";
import { AgentMergeDialog } from "./AgentMergeDialog";
import { ForkMergeDialog } from "./ForkMergeDialog";
import { api, agentMergeService, forkMergeService } from "./api";
import { desktop, destinationRequest, selectLaunchTarget } from "./desktop";
import { splitSessionRef } from "./hostTransport";
import { effectiveState } from "./sessions";
import { identityBlocksResume } from "./conversationRecoveryState";
import { checkpointRequestError, useCheckpointAttempt } from "./checkpointRequests";
import { chooseCheckpoint } from "./checkpointSelection";
import { checkpointAttemptFailed, checkpointNotice } from "./checkpointState";
import { recoveryBlocksResume } from "./resumeReadiness";
import { SessionView } from "./types";
import { useResumeSession } from "./useResumeSession";
import { useNow } from "./useNow";
import { Modal, useToast } from "./ui";
import { RestartControls } from "./RestartControls";
import { SessionActionMenu, type SessionActionAnchor } from "./SessionActionMenu";
import { useEdition } from "./edition";

export function SessionActions({ session: s, anchor, onClose, onFork, onDelete, onRename, onNotes, onUngroup, folders = [], onMoveFolder }: {
  session: SessionView; anchor: SessionActionAnchor; onClose: () => void;
  onFork: (key: string) => void; onDelete: (key: string) => Promise<boolean>;
  onRename: (key: string, name: string) => void; onNotes: (key: string) => void;
  onUngroup?: () => Promise<void>;
  folders?: string[]; onMoveFolder?: (folder: string) => Promise<void>;
}) {
  const toast = useToast();
  const { has } = useEdition();
  const state = effectiveState(s, useNow());
  const archived = ["archived", "merged"].includes(state);
  const ended = state === "terminated";
  const live = !["stopped", "interrupted", "terminated", "archived", "merged"].includes(state);
  const resumable = !live && !archived && s.launched;
  const [busy, setBusy] = useState("");
  const [dialog, setDialog] = useState<"rename" | "delete" | "merge" | "agent-merge" | "folder" | null>(null);
  const mergeService = useMemo(() => dialog === "agent-merge" ? agentMergeService(s.key) : null, [dialog, s.key]);
  const forkService = useMemo(() => dialog === "merge" ? forkMergeService(s.key) : null, [dialog, s.key]);
  const [restartExpanded, setRestartExpanded] = useState(false);
  const [draft, setDraft] = useState(s.label);
  const { resuming, recoveryBlocked, resumeSession } = useResumeSession(s.key);
  const checkpointPending = useCheckpointAttempt(s.key)?.state === "running";
  const disabled = !!busy || resuming;
  async function act(label: string, action: () => Promise<unknown>) {
    if (disabled) return;
    setBusy(label);
    try { const result = await action(); toast(typeof result === "string" ? result : label); onClose(); }
    catch (error) { toast(`${label} failed: ${(error as Error).message}`, "err"); }
    finally { setBusy(""); }
  }
  async function checkpoint() {
    if (disabled || checkpointPending) return;
    const request = chooseCheckpoint(s.key, s.label);
    onClose();
    try {
      const cp = await request;
      if (!cp) return;
      toast(checkpointNotice(cp), checkpointAttemptFailed(cp) ? "err" : "ok");
    } catch (error) { toast(checkpointRequestError(error), "err"); }
  }

  const item = (icon: ActionMenuIconName, label: string, action: () => void, danger = false, blocked = false) => <button role="menuitem" className={danger ? "rd-btn-danger" : ""} disabled={disabled || blocked} onClick={action}><ActionMenuContent icon={icon}>{label}</ActionMenuContent></button>;
  const canMove = has("remote_workspaces") && resumable && splitSessionRef(s.key).host === "local" && desktop()?.currentTarget === "local" && ["claude-code", "codex"].includes(s.runtime ?? "");
  return <>
    <SessionActionMenu anchor={anchor} label={s.label} expanded={!!dialog || restartExpanded} onClose={onClose}>
      {s.launched && <fieldset disabled={disabled}><RestartControls session={s} showActions={live} menu onExpanded={setRestartExpanded} onDismiss={onClose} onActionComplete={onClose} /></fieldset>}
      {resumable && <button role="menuitem" disabled={disabled || recoveryBlocked || identityBlocksResume(s)}
        title={identityBlocksResume(s) ? "Choose a conversation in the session’s recovery panel before resuming" : undefined}
        onClick={async () => { await resumeSession(); onClose(); }}><ActionMenuContent icon="resume">{resuming ? "Resuming…" : "Resume"}</ActionMenuContent></button>}
      {has("checkpoints") && !archived && !ended && item("checkpoint", checkpointPending ? "Updating summary…" : "Checkpoint", () => void checkpoint(), false, checkpointPending)}
      {live && (s.branch || s.runtime === "claude-code") && item("fork", "Fork", () => { onFork(s.key); onClose(); })}
      {has("handoff") && s.parentKey && !archived && item("merge", "Merge back", () => setDialog("merge"))}
      {has("handoff") && !archived && item("merge", "Merge with agent", () => setDialog("agent-merge"))}
      {!archived && <FloatButton session={s} menu onDone={onClose} />}
      <hr role="separator" />
      {!archived && !ended && item("rename", "Rename", () => setDialog("rename"))}
      {item("notes", "Notes", () => { onNotes(s.key); onClose(); })}
      {onMoveFolder && !archived && item("folder", "Move to workspace", () => setDialog("folder"))}
      {onUngroup && !archived && item("ungroup", "Remove from workspace", () => void act("Removed from workspace", onUngroup))}
      {canMove && <>
        <hr role="separator" />
        {item("remote", "Move to remote", () => { window.dispatchEvent(new CustomEvent("move-to-remote", { detail: s.key })); onClose(); })}
        {item("terminal", "Continue locally", () => {
          if (recoveryBlocksResume(s.key)) return;
          if (!window.confirm("Continue this session locally as a separate continuation? A remote session, if created, will remain running.")) return;
          void act("Continuing locally", async () => { await destinationRequest("local", "project-continue", { source_session: s.key }); localStorage.removeItem(`moved-session:${s.key}`); await resumeSession(); });
        }, false, recoveryBlocked)}
        {(s.remoteTransfer?.stage === "moved" || localStorage.getItem(`moved-session:${s.key}`)) && item("remote", "Open remote session", () => {
          const moved = s.remoteTransfer?.stage === "moved" ? s.remoteTransfer : JSON.parse(localStorage.getItem(`moved-session:${s.key}`)!);
          selectLaunchTarget(moved.target, {}, moved.session_key ?? moved.key); onClose();
        })}
      </>}
      {(s.launched || archived || ended || !live) && <hr role="separator" />}
      {has("idle_stopping") && s.launched && !archived && splitSessionRef(s.key).host === "local" && ["codex", "claude-code"].includes(s.runtime ?? "") && <IdleStopToggle sessionKey={s.key} disabled={disabled} />}
      {live && s.launched && item("stop", busy === "Stopped" ? "Stopping…" : "Stop", () => void act("Stopped", () => api.stop(s.key)), true)}
      {!archived && s.launched && item("archive", "Archive", () => void act("Archived — Undo is available", () => requestArchive(s.key)))}
      {(archived || ended) && item("delete", "Delete permanently", () => setDialog("delete"), true)}
      {!s.launched && !ended && !archived && item("stop", "Stop watching", () => setDialog("delete"))}
    </SessionActionMenu>
    {dialog === "folder" && onMoveFolder && <MoveSessionFolderDialog session={s} folders={folders} onMove={onMoveFolder} onClose={onClose} />}
    {mergeService && <AgentMergeDialog key={s.key} sourceKey={s.key} service={mergeService} sourceName={s.label} onClose={onClose} />}
    {forkService && <ForkMergeDialog sourceKey={s.key} service={forkService} onClose={onClose} onSaved={() => toast("Merge summary saved")} />}
    {(dialog === "rename" || dialog === "delete") && createPortal(<Modal title={dialog === "rename" ? "Rename session" : !s.launched && live ? "Stop watching session" : "Delete session permanently"} onClose={onClose}>
      <form className="rd-session-action-dialog" role="dialog" aria-label={dialog === "rename" ? "Rename session" : "Confirm session removal"} aria-modal="true" onKeyDown={e => {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); onClose(); }
        if (e.key === "Tab") {
          const items = [...e.currentTarget.querySelectorAll<HTMLElement>("input:not(:disabled),button:not(:disabled)")];
          const first = items[0], last = items[items.length - 1];
          if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last?.focus(); }
          else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first?.focus(); }
        }
      }} onSubmit={async e => {
        e.preventDefault(); if (disabled) return;
        if (dialog === "rename") { if (draft.trim()) await act("Renamed", async () => { await api.updateSession(s.key, { name: draft.trim() }); onRename(s.key, draft.trim()); }); }
        else { setBusy("Deleting"); try { if (await onDelete(s.key)) onClose(); } finally { setBusy(""); } }
      }}><p>{s.label}</p>
        {dialog === "rename" ? <input autoFocus aria-label="Session name" value={draft} onChange={e => setDraft(e.target.value)} /> : <p>{!s.launched && live ? "Remove this session and its saved history from the dashboard. Its external agent keeps running." : "Remove this session, its saved history and its managed worktree, if any. This cannot be undone."}</p>}
        <footer><button autoFocus={dialog === "delete"} type="button" className="rd-btn" onClick={onClose}>Cancel</button><button className={`rd-btn ${dialog === "delete" ? "rd-btn-danger" : "rd-btn-primary"}`} disabled={disabled || (dialog === "rename" && !draft.trim())}>{busy || (dialog === "rename" ? "Save" : !s.launched && live ? "Stop watching" : "Delete permanently")}</button></footer>
      </form></Modal>, document.body)}
  </>;
}
