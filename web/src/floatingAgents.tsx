import { ActionMenuContent } from "./ActionMenuContent";
import { useEffect, useRef, useSyncExternalStore } from "react";
import { flushSync } from "react-dom";
import { desktop } from "./desktop";
import { useFeature } from "./edition";
import { splitSessionRef, waitForTerminalRelease } from "./hostTransport";
import { useToast } from "./ui";
import type { SessionView } from "./types";
import "./floatingAgents.css";

declare global { interface Window { __ducktermReleaseTerminals?: () => Promise<void> } }
window.__ducktermReleaseTerminals = waitForTerminalRelease;
let keys: readonly string[] = window.__rubbertermDesktop?.floatingKeys ?? [];
const subscribers = new Set<() => void>();
const subscribe = (listener: () => void) => { subscribers.add(listener); return () => { subscribers.delete(listener); }; };
window.addEventListener("floating-agents-changed", event => {
  const detail = (event as CustomEvent).detail;
  if (!Array.isArray(detail?.keys) || !detail.keys.every((key: unknown) => typeof key === "string")) return;
  flushSync(() => { keys = detail.keys; subscribers.forEach(listener => listener()); });
  if (detail.docked && !detail.deleted) window.dispatchEvent(new CustomEvent("select-host-session", { detail: detail.docked }));
});
export async function agentWindow(operation: "release" | "restore" | "open" | "focus" | "dock" | "forget" | "pin", key: string, pinned?: boolean): Promise<{ keys: string[]; restore?: string[] }> {
  const bridge = window.webkit?.messageHandlers?.agentWindow;
  if (!desktop()?.canFloatAgents || !bridge) throw new Error("Floating agents require the current Mac app.");
  return await bridge.postMessage({ operation, key, ...(pinned === undefined ? {} : { pinned }) }) as { keys: string[]; restore?: string[] };
}
export function useFloatingKeys() {
  const current = useSyncExternalStore(subscribe, () => keys);
  return desktop()?.canFloatAgents ? current : [];
}
export function useFloatedAway(key: string) {
  const keys = useFloatingKeys();
  return desktop()?.floatingSession !== key && !desktop()?.floatingDesk?.members.includes(key) && keys.includes(key);
}
export function FloatIcon() { return <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true"><path d="M3 7H1v12h12v-2"/><rect x="6" y="1" width="13" height="12" rx="0"/><path d="M6 4h13"/></svg>; }
export function FloatButton({ session, menu = false, onDone }: { session: SessionView; menu?: boolean; onDone?: () => void }) {
  const enabled = useFeature("floating_agents"), keys = useFloatingKeys(), toast = useToast();
  if (!enabled || !desktop()?.canFloatAgents || !window.webkit?.messageHandlers?.agentWindow || !session.ptyOwned || ["archived", "merged"].includes(session.state)) return null;
  const floated = keys.includes(session.key), label = floated ? "Show floating window" : "Float agent";
  return <button role={menu ? "menuitem" : undefined} aria-label={label} title={menu ? undefined : label} onClick={() => {
    void agentWindow(floated ? "focus" : "open", session.key).then(onDone).catch(error => toast(String(error.message), "err"));
  }}>{menu ? <ActionMenuContent icon="float">{label}</ActionMenuContent> : <FloatIcon />}</button>;
}
export function FloatingMarker({ sessionKey }: { sessionKey: string }) {
  return useFloatedAway(sessionKey) ? <span className="rd-floating-marker" title="Open in a floating window" aria-label="Floating window"><FloatIcon /></span> : null;
}
export function FloatingPlaceholder({ sessionKey }: { sessionKey: string }) {
  const toast = useToast();
  const action = (op: "focus" | "dock") => void agentWindow(op, sessionKey).catch(error => toast(error.message, "err"));
  return <div className="rd-floating-placeholder"><FloatIcon /><span>Open in a floating window</span><div><button onClick={() => action("focus")}>Show window</button><button onClick={() => action("dock")}>Dock here</button></div></div>;
}
export function useFloatingRestore(sessions: SessionView[], loadedHosts: string[]) {
  const enabled = useFeature("floating_agents"), started = useRef(false), wasEnabled = useRef(false), saved = useRef<string[]>([]), toast = useToast();
  useEffect(() => {
    if (!enabled && wasEnabled.current) void agentWindow("release", "").catch(error => toast(error.message, "err"));
    wasEnabled.current = enabled;
    if (!enabled || !desktop()?.canFloatAgents || started.current) return;
    started.current = true;
    void agentWindow("restore", "").then(result => { saved.current = result.restore ?? []; window.dispatchEvent(new Event("remote-sessions-refresh")); }).catch(() => { started.current = false; });
  }, [enabled, toast]);
  useEffect(() => {
    if (!enabled) return;
    const known = saved.current.filter(key => loadedHosts.includes(splitSessionRef(key).host));
    saved.current = saved.current.filter(key => !known.includes(key));
    for (const key of known) {
      const session = sessions.find(s => s.key === key);
      if (session?.ptyOwned && !["archived", "merged"].includes(session.state)) void agentWindow("open", key).catch(error => toast(error.message, "err"));
    }
  }, [sessions, loadedHosts, enabled, toast]);
}
