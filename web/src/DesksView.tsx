import { flushSync } from "react-dom";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { GridView } from "./GridView";
import { updateDesks, type Desk } from "./deskState";
import { canFloatDesks, deskWindow, useFloatingDesks } from "./deskWindows";
import { FloatIcon } from "./floatingAgents";
import { desktop } from "./desktop";
import { canBrowseInApp } from "./browserPane";
import { useEdition } from "./edition";
import { useToast } from "./ui";
import type { useDesks } from "./useDesks";
import type { SessionView } from "./types";
import "./desks.css";
import { observeBrowserOverlays } from "./nativeBrowserOverlays";

export function DeskBrowser({ session, visible }: { session?: SessionView; visible: boolean }) {
  const box = useRef<HTMLDivElement>(null), toast = useToast();
  useEffect(() => {
    const bridge = window.webkit?.messageHandlers?.browserPane;
    if (!visible || !box.current || !bridge) return;
    const element = box.current;
    let covered = false;
    const hide = () => { void bridge.postMessage({ operation: "unembed", key: "", label: "" }).catch(() => undefined); };
    const send = () => {
      if (covered) return;
      const r = element.getBoundingClientRect();
      void bridge.postMessage({ operation: "embed", key: session?.key ?? "", label: session?.label ?? "Desk", rect: { x: r.x, y: r.y, width: r.width, height: r.height } }).catch(err => toast(String(err.message), "err"));
    };
    const stopOverlays = observeBrowserOverlays(value => { covered = value; if (covered) hide(); else send(); });
    const observer = new ResizeObserver(send); observer.observe(element); window.addEventListener("resize", send);
    return () => { stopOverlays(); observer.disconnect(); window.removeEventListener("resize", send); hide(); };
  }, [visible, session?.key, session?.label, toast]);
  return <div ref={box} className="rd-desk-browser-web" aria-label="Desk browser" />;
}
export function DesksView({ controller, sessions, themeFor, onClose, navigationButtons, navigationTarget, onFocusSession }: {
  controller: ReturnType<typeof useDesks>; sessions: SessionView[]; themeFor: (s: SessionView) => string; onClose: () => void; navigationButtons?: ReactNode; navigationTarget?: { key: string; revision: number } | null; onFocusSession?: (key: string) => void;
}) {
  const { state, error, unreadable, apply, save } = controller;
  const floating = useFloatingDesks(), own = desktop()?.floatingDesk?.id;
  const toast = useToast(), { has } = useEdition();
  const [saving, setSaving] = useState(false), [busy, setBusy] = useState(false), [focusTarget, setFocusTarget] = useState<{ key: string; revision: number } | null>(null);
  useEffect(() => { setFocusTarget(navigationTarget ?? null); }, [navigationTarget]);
  const [pinned, setPinned] = useState(desktop()?.floatingPinned ?? false);
  const desk = state?.desks.find(d => d.id === (own ?? state.active));
  const away = !own && floating.some(d => d.id === desk?.id);
  const [closing, setClosing] = useState(false);
  // Saved browser membership is not permission to open it. Each Desk visit
  // starts minimized; expanding is temporary and never edits a locked layout.
  const browserViewKey = desk && !away && !closing ? desk.id : null;
  const [browserView, setBrowserView] = useState({ key: browserViewKey, expanded: false });
  if (browserView.key !== browserViewKey) setBrowserView({ key: browserViewKey, expanded: false });
  useEffect(() => {
    const close = () => flushSync(() => setClosing(true)), reopen = () => setClosing(false);
    window.addEventListener("floating-agent-closing", close); window.addEventListener("floating-agent-reopen", reopen);
    return () => { window.removeEventListener("floating-agent-closing", close); window.removeEventListener("floating-agent-reopen", reopen); };
  }, []);
  const deskName = desk?.name;
  useEffect(() => { if (own && deskName) document.title = deskName; }, [own, deskName]);
  const run = async (operation: "open" | "focus" | "dock" | "pin") => {
    if (!desk || busy) return;
    setBusy(true);
    try { await deskWindow(operation, desk.id, operation === "open" ? { members: desk.members } : operation === "pin" ? { pinned: !pinned } : {}); if (operation === "pin") setPinned(!pinned); }
    catch (err) { toast((err as Error).message, "err"); }
    finally { setBusy(false); }
  };
  if (closing) return null;
  if (!state || !desk) return <div className="rd-grid"><p className="rd-panel-empty">{unreadable ? "Saved Desks could not be read. They have been kept unchanged." : "Loading Desks…"}</p><button onClick={onClose}>Back to sessions</button></div>;
  const header = <>
    {!own && <div className="rd-desk-tabs" role="tablist" aria-label="Desks">{state.desks.map(d => <button key={d.id} role="tab" aria-selected={d.id === desk.id} onClick={() => { setFocusTarget(null); apply({ type: "select", id: d.id }); }}>{d.name}{floating.some(f => f.id === d.id) && <span className="rd-desk-floating-label"> · floating</span>}</button>)}<button onClick={() => setSaving(true)}>+ New desk</button></div>}
    {own && <div className="rd-desk-window-bar"><button aria-pressed={pinned} onClick={() => void run("pin")} disabled={busy}>Keep on top</button><span className="rd-spacer" /><button onClick={() => void run("dock")} disabled={busy}>Dock</button></div>}
    {error && <p className="rd-desk-error" role="alert">{error}</p>}
  </>;
  const browserAvailable = has("browser_pane") && desktop()?.canEmbedBrowser && canBrowseInApp();
  const browserMinimized = browserView.key !== desk.id || !browserView.expanded;
  const minimizeBrowser = (minimized: boolean) => setBrowserView({ key: desk.id, expanded: !minimized });
  const actions = <div className="rd-desk-actions">
    {browserAvailable && <label><input type="checkbox" checked={desk.browser.visible} disabled={desk.locked} onChange={e => { minimizeBrowser(!e.target.checked); apply({ type: "browser", id: desk.id, visible: e.target.checked, session: desk.browser.session }); }} />Browser beside</label>}
    <button aria-label={desk.locked ? "Unlock layout" : "Lock layout"} title={desk.locked ? "Unlock layout" : "Lock layout"} aria-pressed={desk.locked} onClick={() => apply({ type: "lock", id: desk.id, locked: !desk.locked })}><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="10" width="14" height="11" /><path d={desk.locked ? "M8 10V6a4 4 0 018 0v4" : "M8 10V6a4 4 0 018 0"} /></svg></button>
    {!own && <button title="Save as desk" aria-label="Save as desk" onClick={() => setSaving(true)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 3h13l3 3v15H4zM8 3v6h8V3M8 21v-8h8v8" /></svg></button>}
    {has("floating_agents") && canFloatDesks() && <button title={own ? "Dock desk" : "Float desk"} aria-label={own ? "Dock desk" : "Float desk"} disabled={busy} onClick={() => void run(own ? "dock" : "open")}><FloatIcon /></button>}
    <small>{desk.locked ? "Locked" : "Unlocked"}</small>
  </div>;
  const browser = browserAvailable && desk.browser.visible && !browserMinimized && !saving ? <aside className="rd-desk-browser"><header>Browser<label>for <select aria-label="Browser follows agent" value={desk.browser.session ?? ""} onChange={e => apply({ type: "browser", id: desk.id, visible: true, session: e.target.value || null })}><option value="">Desk</option>{desk.members.map(key => <option key={key} value={key}>{sessions.find(s => s.key === key)?.label ?? "Unavailable agent"}</option>)}</select></label><button className="rd-desk-browser-minimize" title="Minimize browser" aria-label="Minimize browser" onClick={() => minimizeBrowser(true)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 17h14" /></svg></button></header><DeskBrowser visible session={sessions.find(s => s.key === desk.browser.session)} /></aside> : null;
  return <>
    {away ? <div className="rd-grid">{header}<div className="rd-floating-placeholder"><FloatIcon /><span>{desk.name} is in a separate window</span><div><button disabled={busy} onClick={() => void run("focus")}>Show window</button><button disabled={busy} onClick={() => void run("dock")}>Dock here</button><button onClick={onClose}>Sessions</button></div></div></div> :
      <GridView key={desk.id} title={`${desk.name} · ${desk.members.length} agents`} focus agents={sessions.filter(s => desk.members.includes(s.key))} searchSessions={own ? sessions.filter(s => desk.members.includes(s.key)) : sessions} folders={[]} themeFor={themeFor} onSwitchFolder={() => undefined} onClose={own ? () => void run("dock") : onClose}
        deskLayout={desk.grid} locked={desk.locked} onDeskLayout={grid => apply({ type: "layout", id: desk.id, grid })} deskHeader={header} deskActions={actions} browserSlot={browser} browserSessionKey={browser ? desk.browser.session : null} navigationButtons={navigationButtons}
        dockExtras={browserAvailable && desk.browser.visible && browserMinimized ? <button className="rd-grid-dock-chip" title="Restore browser with its open tabs" aria-label="Restore browser" onClick={() => minimizeBrowser(false)}><span aria-hidden="true">▣</span> Browser</button> : null}
        focusTarget={focusTarget} onFocusSession={key => { onFocusSession?.(key); setFocusTarget(prev => ({ key, revision: (prev?.revision ?? 0) + 1 })); }} />}
    {saving && <SaveDesk desk={desk} sessions={sessions} onClose={() => setSaving(false)} onSave={async (next, float) => { if (!save(next)) return; setSaving(false); if (float) { try { await deskWindow("open", next.id, { members: next.members }); } catch (err) { toast((err as Error).message, "err"); } } }} />}
  </>;
}
function SaveDesk({ desk, sessions, onClose, onSave }: { desk: Desk; sessions: SessionView[]; onClose: () => void; onSave: (desk: Desk, float: boolean) => void }) {
  const { has } = useEdition();
  const [name, setName] = useState(`${desk.name} copy`), [members, setMembers] = useState(desk.members), [browser, setBrowser] = useState(desk.browser.visible), [locked, setLocked] = useState(false), [float, setFloat] = useState(false);
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog ref={ref} className="rd-save-desk" onCancel={onClose} aria-labelledby="desk-save-title"><form onSubmit={e => { e.preventDefault(); if (!name.trim()) return;
    const copy = { ...structuredClone(desk), id: crypto.randomUUID(), name: name.trim(), locked: false };
    const next = updateDesks({ version: 1, active: copy.id, desks: [copy] }, { type: "members", id: copy.id, members }).desks[0];
    onSave({ ...next, locked, browser: { ...next.browser, visible: browser } }, float);
  }}><h2 id="desk-save-title">Save as desk</h2><label className="rd-desk-name">Name<input autoFocus value={name} onChange={e => setName(e.target.value)} maxLength={80} required /></label><fieldset><legend>Agents</legend>{[...new Set([...desk.members, ...sessions.map(s => s.key)])].map(key => <label key={key}><input type="checkbox" checked={members.includes(key)} onChange={e => setMembers(prev => e.target.checked ? [...prev, key] : prev.filter(k => k !== key))} />{sessions.find(s => s.key === key)?.label ?? "Unavailable agent"}</label>)}</fieldset><label><input type="checkbox" checked={browser} onChange={e => setBrowser(e.target.checked)} />Browser beside</label><label><input type="checkbox" checked={locked} onChange={e => setLocked(e.target.checked)} />Lock layout</label>{has("floating_agents") && canFloatDesks() && <label><input type="checkbox" checked={float} onChange={e => setFloat(e.target.checked)} />Open in its own window</label>}<div className="rd-desk-dialog-actions"><button type="button" onClick={onClose}>Cancel</button><button type="submit">Save desk</button></div></form></dialog>;
}
