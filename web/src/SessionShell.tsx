import { useFloatedAway } from "./floatingAgents";
import type { ComponentProps } from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { authHeaders } from "./api";
import { hostName, routedFetch, splitSessionRef } from "./hostTransport";
import { useFeature } from "./edition";
import { Terminal } from "./Terminal";
import type { SessionView } from "./types";
import "./sessionShell.css";

type ShellStatus = { id?: string; name?: string; cwd?: string; shells?: ShellStatus[]; multiple?: boolean; agent_read?: boolean; selected_id?: string; open: boolean; pane_id?: string; foreground?: string | null; confirmation_required: boolean; confirmation_token?: string; closed?: boolean };
type Preference = { expanded: boolean; height: number; selected?: string };
const storageKey = (key: string) => `rd.sessionShell.${key}`;
function load(key: string): Preference {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey(key)) ?? "null");
    return { selected: typeof value?.selected === "string" ? value.selected : undefined, expanded: value?.expanded === true, height: typeof value?.height === "number" && Number.isFinite(value.height) ? Math.max(130, Math.min(800, value.height)) : 230 };
  } catch { return { expanded: false, height: 230 }; }
}
function OwnedSessionShell({ session, active, theme }: { session: SessionView; active: boolean; theme: string }) {
  const key = session.key;
  const enabled = useFeature("multiple_shells");
  const [renameId, setRenameId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [preference, setPreference] = useState(() => load(key));
  const [status, setStatus] = useState<ShellStatus | null>(null);
  const multiple = enabled && status?.multiple === true;
  const shells = multiple ? status?.shells ?? [] : [];
  const selected = shells.find(shell => shell.id === preference.selected) ?? shells[0] ?? status;
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [connected, setConnected] = useState(false);
  const [confirmation, setConfirmation] = useState<ShellStatus | null>(null);
  const [changedJob, setChangedJob] = useState(false);
  const [portal, setPortal] = useState<HTMLElement | null>(null);
  const [maxHeight, setMaxHeight] = useState(500);
  const root = useRef<HTMLDivElement>(null), dialog = useRef<HTMLDialogElement>(null), toggle = useRef<HTMLButtonElement>(null);
  const sequence = useRef(0), alive = useRef(true), acting = useRef(false);
  const invalidate = useCallback(() => { ++sequence.current; }, []);
  const supported = !!session.ptyOwned && !["archived", "merged"].includes(session.state);
  const offline = !!session.hostOffline;
  const unavailable = !supported ? "This agent isn’t running in a terminal DuckTerm owns. A companion shell is available for sessions with a DuckTerm-owned terminal." : offline ? `Can’t reach ${hostName(key)}. Reconnect to use the shell on that host.` : error;
  const remote = splitSessionRef(key).host !== "local";
  const path = `/sessions/${encodeURIComponent(key)}/shell`;
  const remember = useCallback((patch: Partial<Preference>) => {
    setPreference(old => {
      const next = { ...old, ...patch };
      try { localStorage.setItem(storageKey(key), JSON.stringify(next)); } catch { /* The pane still works without storage. */ }
      return next;
    });
  }, [key]);
  useEffect(() => { alive.current = true; setPortal(document.getElementById("rd-shell-toggle")); return () => { alive.current = false; invalidate(); }; }, [invalidate]);
  const refresh = useCallback(async () => {
    if (!supported || offline || acting.current) return;
    const stamp = ++sequence.current;
    try {
      const response = await routedFetch(path, { headers: authHeaders(), cache: "no-store" });
      const next = await response.json();
      if (!response.ok) throw new Error(next.error ?? "Shell unavailable on this host.");
      if (typeof next.open !== "boolean") throw new Error("This host returned an invalid shell status.");
      if (!alive.current || stamp !== sequence.current) return;
      setStatus(next); setError("");
      if (!next.open) { remember({ expanded: false }); setConfirmation(null); }
    } catch (e) { if (alive.current && stamp === sequence.current) setError((e as Error).message); }
  }, [supported, offline, path, remember]);
  useEffect(() => {
    if (!active) return;
    void refresh();
    const interval = window.setInterval(() => void refresh(), 3000);
    return () => { window.clearInterval(interval); invalidate(); };
  }, [active, refresh, invalidate]);
  useEffect(() => {
    const parent = root.current?.parentElement;
    if (!parent) return;
    const measure = () => { if (parent.clientHeight) setMaxHeight(Math.max(130, parent.clientHeight - 260)); };
    const observer = new ResizeObserver(measure); observer.observe(parent); measure();
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (confirmation && active && !offline) { if (!dialog.current?.open) dialog.current?.showModal(); }
    else if (dialog.current?.open) dialog.current.close();
  }, [confirmation, active, offline]);
  async function open(create = false) {
    remember({ expanded: true });
    if (!supported || offline || acting.current) return;
    if (status?.open && !create) { void refresh(); return; }
    acting.current = true; ++sequence.current; setBusy(true); setError("");
    try {
      const response = await routedFetch(path, { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(create ? { create: true } : {}) });
      const next = await response.json();
      if (!response.ok) throw new Error(next.error ?? "Could not open shell.");
      if (!alive.current) return;
      setStatus(next);
      if (next.selected_id) { setConnected(false); remember({ selected: next.selected_id }); }
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { acting.current = false; if (alive.current) setBusy(false); }
  }
  function collapse() { setConnected(false); remember({ expanded: false }); setConfirmation(null); toggle.current?.focus(); }
  async function close(expected?: string, shell: ShellStatus | null = selected) {
    if (acting.current || offline) return;
    acting.current = true; ++sequence.current; setBusy(true); setError("");
    try {
      const response = await routedFetch(multiple && shell?.id ? `${path}/${shell.id}` : path, { method: "DELETE", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(expected ? { force: true, confirmation_token: expected } : {}) });
      const next = await response.json();
      if (!alive.current) return;
      if (response.status === 409 && next.confirmation_required && next.confirmation_token) {
        if (!multiple) setStatus(next); setConfirmation({ ...next, name: shell?.name }); setChangedJob(!!expected); return;
      }
      if (!response.ok) throw new Error(next.error ?? "Could not close shell.");
      setStatus(next); setConfirmation(null); setConnected(false); if (!next.open) { remember({ expanded: false }); toggle.current?.focus(); }
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { acting.current = false; if (alive.current) setBusy(false); }
  }
  async function rename() {
    const id = renameId, name = renameText.trim();
    if (!id || acting.current || offline) return;
    setRenameId(null);
    if (!name) return;
    acting.current = true; ++sequence.current; setBusy(true); setError("");
    try {
      const response = await routedFetch(`${path}/${id}`, { method: "PATCH", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ name }) });
      const next = await response.json();
      if (!response.ok) throw new Error(next.error ?? "Could not rename shell.");
      if (alive.current) setStatus(next);
    } catch (e) { if (alive.current) setError((e as Error).message); }
    finally { acting.current = false; if (alive.current) setBusy(false); }
  }
  function select(id: string | undefined) { setConnected(false); remember({ selected: id }); }
  const running = shells.filter(shell => shell.confirmation_required).length;
  const expanded = preference.expanded;
  const show = active && (expanded || !!status?.open);
  const process = selected?.confirmation_required ? selected.foreground || "Unknown process" : "Idle";
  useEffect(() => {
    if (expanded && active && multiple && selected?.id) {
      root.current?.querySelector<HTMLElement>(`[data-shell-id="${selected.id}"]`)?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
    }
  }, [expanded, active, multiple, selected?.id]);
  const height = Math.min(preference.height, maxHeight);
  const heading = remote ? `☁ ${hostName(key)} · ${selected?.cwd || session.worktreePath || session.cwd || "Project folder"}` : selected?.cwd || session.worktreePath || session.cwd || "Project folder";
  return <>
    {portal && active && createPortal(<button ref={toggle} className={expanded ? "active" : ""} aria-expanded={expanded} aria-controls="rd-session-shell" disabled={busy} onClick={() => expanded ? collapse() : void open()}>›_ Shell{!expanded && status?.open ? unavailable ? " · Unavailable" : status.confirmation_required ? " · Running" : " · Idle" : ""}</button>, portal)}
    <div ref={root} className="rd-shell-root" style={{ display: show ? "flex" : "none" }} onKeyDownCapture={e => {
      if (!multiple || busy || offline || renameId) return;
      if (e.ctrlKey && e.shiftKey && e.code === "Backquote") { e.preventDefault(); e.stopPropagation(); if (shells.length < 8) void open(true); }
      else if ((e.ctrlKey && e.key === "Tab") || (e.target instanceof HTMLElement && e.target.getAttribute("role") === "tab" && ["ArrowLeft", "ArrowRight"].includes(e.key))) {
        e.preventDefault(); e.stopPropagation();
        const next = shells[(shells.findIndex(shell => shell.id === selected?.id) + (e.shiftKey || e.key === "ArrowLeft" ? -1 : 1) + shells.length) % shells.length];
        if (next) { select(next.id); root.current?.querySelector<HTMLButtonElement>(`[data-shell-id="${next.id}"]`)?.focus(); }
      }
    }}>
      {expanded ? <>
        <div className="rd-shell-divider" role="separator" aria-label="Resize shell" aria-orientation="horizontal" aria-valuemin={130} aria-valuemax={maxHeight} aria-valuenow={height} tabIndex={0}
          onKeyDown={e => { if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return; e.preventDefault(); remember({ height: e.key === "Home" ? 130 : e.key === "End" ? maxHeight : Math.max(130, Math.min(maxHeight, height + (e.key === "ArrowUp" ? 24 : -24))) }); }}
          onPointerDown={e => {
            if (e.button !== 0) return;
            const bar = e.currentTarget, start = e.clientY, initial = height;
            bar.setPointerCapture(e.pointerId);
            const move = (event: PointerEvent) => remember({ height: Math.max(130, Math.min(maxHeight, initial + start - event.clientY)) });
            const done = () => { bar.removeEventListener("pointermove", move); bar.removeEventListener("pointerup", done); bar.removeEventListener("pointercancel", done); };
            bar.addEventListener("pointermove", move); bar.addEventListener("pointerup", done); bar.addEventListener("pointercancel", done);
          }} />
        <section id="rd-session-shell" className="rd-session-shell" aria-label="Session shell" style={{ height }}>
          {multiple ? <header className="rd-shell-tab-header">
            <div className="rd-shell-tabs" role="tablist" aria-label="Shells">
              {shells.map(shell => <div key={shell.id} className={`rd-shell-tab${shell.id === selected?.id ? " selected" : ""}`}>
                {renameId === shell.id ? <input autoFocus className="rd-shell-rename" aria-label="Shell name" maxLength={32} value={renameText} onFocus={e => e.currentTarget.select()} onChange={e => setRenameText(e.target.value)} onBlur={() => void rename()} onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); void rename(); } if (e.key === "Escape") { e.preventDefault(); setRenameId(null); } }} />
                  : <button role="tab" aria-label={shell.name} data-shell-id={shell.id} aria-selected={shell.id === selected?.id} aria-controls="rd-shell-content" tabIndex={shell.id === selected?.id ? 0 : -1} disabled={busy} title={`${shell.name} · ${shell.cwd} · ${shell.foreground}. Double-click or press F2 to rename.`} onClick={() => select(shell.id)} onDoubleClick={() => { setRenameId(shell.id!); setRenameText(shell.name || ""); }} onKeyDown={e => { if (e.key === "F2") { e.preventDefault(); setRenameId(shell.id!); setRenameText(shell.name || ""); } }}>
                    <span>{shell.confirmation_required && <i className="rd-shell-running" aria-label="Running" />}{shell.name}</span><small>{shell.cwd?.split("/").filter(Boolean).slice(-2).join("/")} · {shell.foreground}</small>
                  </button>}
                <button className="rd-shell-tab-close" aria-label={`Close ${shell.name}`} title={`Close ${shell.name}`} disabled={busy || !!unavailable} onClick={() => void close(undefined, shell)}>×</button>
              </div>)}
            </div>
            <div className="rd-shell-actions"><button aria-label="New shell" title={shells.length >= 8 ? "Eight-shell limit reached" : "New shell (Control+Shift+`)"} disabled={busy || !!unavailable || shells.length >= 8} onClick={() => void open(true)}>+</button><button aria-label="Collapse shells" title="Collapse shells — commands keep running" onClick={collapse}>⌄</button></div>
          </header> : <header><strong>›_ Shell</strong><span className="rd-shell-path" title={heading}>{heading}</span><span className={`rd-shell-state${unavailable ? " unavailable" : ""}`}>{unavailable ? "Unavailable" : busy ? "Working…" : status?.open ? connected ? process : "Connecting…" : "Checking…"}</span><div className="rd-shell-actions"><button onClick={collapse}>⌄ Collapse</button><button aria-label="Close shell" title="Close shell" disabled={busy || !!unavailable || !status?.open} onClick={() => void close()}>×</button></div></header>}
          {unavailable ? <div className="rd-shell-unavailable"><strong>{supported ? "Shell unavailable" : "Shell not supported for this session"}</strong><p>{unavailable}</p>{remote && <p>Commands stay on the owning host.</p>}{supported && <button disabled={busy} onClick={() => void refresh()}>Retry connection</button>}</div>
            : active && selected?.open ? <div id="rd-shell-content" className="rd-shell-content" role={multiple ? "tabpanel" : undefined} aria-label={multiple ? selected.name : undefined}><Terminal key={selected.pane_id} sessionKey={key} kind="shell" shellId={multiple ? selected.id : undefined} active folder={session.group} theme={theme} onConnection={setConnected} /></div>
              : <p className="rd-shell-loading" role="status">{busy ? "Opening shell…" : "Checking shell…"}</p>}
          {(multiple || status?.agent_read) && <div className="rd-shell-footer"><span title={status?.agent_read ? `This agent can read output from its own shells. It cannot type, open or close shells. ${heading}` : heading}>{status?.agent_read && "Agent can read · "}{heading}</span><span>{process} · {hostName(key)}</span></div>}
        </section>
      </> : <div className="rd-shell-collapsed"><strong>›_ {multiple ? `${shells.length} ${shells.length === 1 ? "shell" : "shells"}` : "Shell"}</strong><span className={unavailable ? "unavailable" : ""}>{unavailable ? "Unavailable" : multiple ? `${running} running` : process}</span><small>{unavailable ? "Reconnect to continue" : status?.confirmation_required ? "Keeps running" : "Ready when you return"}</small><button onClick={() => void open()}>Expand</button>{!multiple && <button aria-label="Close collapsed shell" disabled={busy || !!unavailable} onClick={() => void close()}>×</button>}</div>}
    </div>
    {createPortal(<dialog ref={dialog} className="rd-shell-confirm" aria-labelledby="rd-shell-confirm-title" onCancel={e => { if (busy) e.preventDefault(); else setConfirmation(null); }} onClose={() => { setConfirmation(null); toggle.current?.focus(); }}>
      <h2 id="rd-shell-confirm-title">{multiple ? `Close ${confirmation?.name || "this shell"}?` : "Close this shell?"}</h2><p>{changedJob ? "The running process changed. Review it before closing." : "A command may still be running in this shell."}</p>
      <div className="rd-shell-process"><code>{confirmation?.foreground || "Unknown process"}</code><small>{session.label} · {hostName(key)}</small></div>
      <p>Closing will stop the command and end the shell. The agent terminal will keep running.</p><p>To hide the pane and leave the command running, choose Collapse.</p>
      {error && <p role="alert">{error}</p>}
      <footer><button disabled={busy} autoFocus onClick={() => setConfirmation(null)}>Keep open</button><button disabled={busy} onClick={collapse}>Collapse</button><button className="rd-shell-danger" disabled={busy || offline || !confirmation?.confirmation_token} onClick={() => void close(confirmation?.confirmation_token, confirmation)}>{busy ? "Closing…" : "Close shell"}</button></footer>
    </dialog>, document.body)}
  </>;
}

export function SessionShell(props: ComponentProps<typeof OwnedSessionShell>) {
  const away = useFloatedAway(props.session.key);
  return away ? null : <OwnedSessionShell {...props} />;
}
