import { useEffect, useState } from "react";
import { effectiveState } from "./sessions";
import type { SessionView } from "./types";
import { useNow } from "./useNow";

export type SubmittedTurn = { key: string; at: number; eventAt: number };

export function MessageTurnStatus({ session, connected = true, active = true, sending = false, submitted, onOpenTerminal }: {
  session?: SessionView; connected?: boolean; active?: boolean; sending?: boolean;
  submitted?: SubmittedTurn | null; onOpenTerminal?: () => void;
}) {
  const now = useNow(1000, active);
  const state = session ? effectiveState(session, now) : undefined;
  const [observedStart, setObservedStart] = useState<{ key: string; at: number } | null>(null);
  const key = session?.key, lastEventType = session?.lastEventType, updatedAt = session?.updatedAt;
  useEffect(() => {
    if (!key || state !== "busy") { setObservedStart(null); return; }
    if (lastEventType === "UserPromptSubmit" && updatedAt !== undefined) setObservedStart({ key, at: updatedAt });
  }, [key, lastEventType, updatedAt, state]);
  if (!active || !session) return null;
  const offline = !connected || session.hostOffline;
  const pending = submitted?.key === session.key && session.updatedAt <= submitted.eventAt;
  let label = "", detail = "", kind = "quiet";
  if (offline) { label = "Connection lost"; detail = "Status unavailable"; }
  else if (sending) { label = "Sending"; kind = "working"; }
  else if (pending) {
    label = now - submitted.at < 15000 ? "Starting" : "Waiting for status";
    kind = now - submitted.at < 15000 ? "working" : "quiet";
  } else if (state === "busy") {
    label = "Working"; kind = "working";
    if (session.lastEventType === "PreToolUse" && session.lastTool) detail = session.lastTool;
  } else if (state === "waiting") {
    label = "Needs you"; kind = "waiting";
    detail = session.waitingCause === "approval" ? "Review command approval" : session.waitingCause === "question" ? "Answer the agent" : "Input requested";
  } else if (["terminated", "stopped", "interrupted", "archived", "merged"].includes(state ?? "")) label = "Stopped";
  else if (state === "unknown") label = "Status unavailable";
  if (!label) return null;
  // Only show a duration when this view observed the prompt event or submitted
  // the prompt itself. The session's creation time is not the turn start.
  const start = observedStart?.key === session.key ? observedStart.at : pending ? submitted.at : undefined;
  const seconds = start === undefined ? undefined : Math.max(0, Math.floor((now - start) / 1000));
  const elapsed = seconds === undefined ? "" : seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return <div className={`rd-message-turn-status ${kind}`} role="status" aria-label={label}>
    <span className="rd-turn-progress-block" aria-hidden="true" /><strong>{label}</strong>
    {kind === "working" && elapsed && <span aria-hidden="true">· {elapsed}</span>}
    {detail && <span className="rd-turn-progress-detail">· {detail}</span>}
    {!offline && (kind === "waiting" || label === "Stopped") && onOpenTerminal && <button className="rd-btn rd-btn-sm" onClick={onOpenTerminal}>Open terminal</button>}
  </div>;
}
