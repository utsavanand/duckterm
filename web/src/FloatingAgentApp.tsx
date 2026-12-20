import { BrowserPaneButton, useBrowserPane } from "./browserPane";
import { desktop } from "./desktop";
import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api } from "./api";
import { useInterfaceAppearance } from "./appearance";
import { Duck, poseFor } from "./Duck";
import { agentWindow } from "./floatingAgents";
import { hostName, routedFetch, splitSessionRef } from "./hostTransport";
import { identityBlocksResume } from "./conversationRecoveryState";
import { SessionShell } from "./SessionShell";
import { effectiveState, sessionStateLabel } from "./sessions";
import { Terminal } from "./Terminal";
import { loadTermThemes, loadThemeOverrides, resolveTermTheme } from "./termThemes";
import { useEventStream } from "./useEventStream";
import { useGlassEffect } from "./useGlassEffect";
import { useNow } from "./useNow";
import { useResumeSession } from "./useResumeSession";
import { useTheme } from "./useTheme";
import { useToast } from "./ui";

export function FloatingAgentApp({ sessionKey }: { sessionKey: string }) {
  const { sessions, loadedHosts, connected } = useEventStream();
  const session = sessions.find(s => s.key === sessionKey);
  useBrowserPane(sessions, session ?? null);
  const { resolved: mode } = useTheme();
  useGlassEffect(mode); useInterfaceAppearance();
  const now = useNow(), toast = useToast();
  const { resuming, recoveryBlocked, resumeSession } = useResumeSession(sessionKey);
  const [closing, setClosing] = useState(false), [pinned, setPinned] = useState(desktop()?.floatingPinned ?? false), [draft, setDraft] = useState(() => { try { return localStorage.getItem(`rd.floatingDraft.${sessionKey}`) ?? ""; } catch { return ""; } }), [sending, setSending] = useState(false);
  const deleted = useRef(false);
  useEffect(() => { try { localStorage.setItem(`rd.floatingDraft.${sessionKey}`, draft); } catch { /* The live draft remains usable. */ } }, [draft, sessionKey]);
  useEffect(() => { document.title = session?.label || "Agent"; }, [session?.label]);
  useEffect(() => {
    const close = () => flushSync(() => setClosing(true));
    const reopen = (event: Event) => { setClosing(false); toast((event as CustomEvent).detail.error, "err"); };
    window.addEventListener("floating-agent-closing", close);
    window.addEventListener("floating-agent-reopen", reopen);
    return () => { window.removeEventListener("floating-agent-closing", close); window.removeEventListener("floating-agent-reopen", reopen); };
  }, [toast]);
  // Confirm deletion against the authoritative endpoint. A disconnected stream
  // or an incomplete initial snapshot must never discard an agent window.
  useEffect(() => {
    let cancelled = false;
    const check = async () => {
      try {
        const response = await routedFetch(`/sessions/${encodeURIComponent(sessionKey)}`);
        if (!cancelled && response.status === 404 && !deleted.current) {
          deleted.current = true; await agentWindow("forget", sessionKey);
        }
      } catch { /* Keep the window and its draft while the host is unavailable. */ }
    };
    const timer = window.setInterval(() => void check(), 5000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [sessionKey]);
  if (closing) return null;
  const offline = !!session?.hostOffline || (splitSessionRef(sessionKey).host === "local" && !connected);
  if (!session) return <main className="rd-floating-agent"><p>{loadedHosts.includes(splitSessionRef(sessionKey).host) ? "Agent unavailable. Reconnecting…" : "Connecting to agent…"}</p><button onClick={() => void agentWindow("dock", sessionKey)}>Dock</button></main>;
  const state = effectiveState(session, now), stopped = ["terminated", "stopped", "interrupted", "archived", "merged"].includes(state);
  const theme = resolveTermTheme(loadThemeOverrides(), loadTermThemes()[mode], mode, sessionKey, session.group);
  const act = (operation: "dock" | "pin") => void agentWindow(operation, sessionKey, operation === "pin" ? !pinned : undefined).then(() => { if (operation === "pin") setPinned(!pinned); }).catch(error => toast(error.message, "err"));
  async function send() {
    const text = draft.trim(); if (!text || sending || stopped || offline) return;
    setSending(true);
    try { await api.submitFollowUp(sessionKey, text); setDraft(""); }
    catch (error) { toast((error as Error).message, "err"); }
    finally { setSending(false); }
  }
  return <main className="rd-floating-agent" data-browser-session={sessionKey}>
    <header><Duck session={session} pose={poseFor(state, !!session.attentionSince)} /><div className="rd-floating-identity"><strong>{session.label}</strong><small>{session.group || "Ungrouped"} · {hostName(sessionKey)}</small></div><span className={`rd-state st-${state}`}>{offline ? "Offline" : sessionStateLabel(state)}</span><button aria-label="Keep on top" title="Keep on top" aria-pressed={pinned} onClick={() => act("pin")}>⌖</button><button title="Return to the main window" onClick={() => act("dock")}>Dock</button></header>
    <div className="rd-floating-toolbar"><span>{session.cwd || session.worktreePath}</span><BrowserPaneButton sessionKey={sessionKey} /><span id="rd-shell-toggle" /></div>
    <section className="rd-floating-body">
      <div className="rd-floating-terminal">{stopped ? <div className="rd-floating-placeholder"><Duck pose="sleeping" size={40} /><span>{session.label} · {sessionStateLabel(state)}</span>{session.launched && !["archived", "merged"].includes(state) && <button disabled={resuming || recoveryBlocked || identityBlocksResume(session) || offline} onClick={() => void resumeSession()}>{resuming ? "Resuming…" : "Resume"}</button>}</div> : <Terminal sessionKey={sessionKey} folder={session.group} theme={theme} active />}</div>
      <SessionShell session={session} active theme={theme} />
    </section>
    {offline && <p role="status" className="rd-floating-offline">Can’t reach {hostName(sessionKey)}. Your draft is kept here.</p>}
    <form className="rd-floating-composer" onSubmit={event => { event.preventDefault(); void send(); }}><textarea aria-label="Message agent" placeholder="Message agent…" value={draft} onChange={e => setDraft(e.target.value)} onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); } }} /><button disabled={!draft.trim() || sending || stopped || offline} title="Send and start the next turn" aria-label="Send message">{sending ? "…" : "↑"}</button></form>
  </main>;
}
