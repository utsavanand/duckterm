import { useEffect, useId, useRef, useState } from "react";
import { hiddenHost } from "./desktop";
import { splitSessionRef } from "./hostTransport";
import { hostName } from "./hostTransport";
import { SessionActivityBadge } from "./SessionActivityBadge";
import type { SessionView } from "./types";
import "./sessionNavigation.css";

export function FocusSearch({ sessions, onSelect }: { sessions: SessionView[]; onSelect: (key: string) => void }) {
  const [open, setOpen] = useState(false), [query, setQuery] = useState("");
  const input = useRef<HTMLInputElement>(null), toggle = useRef<HTMLButtonElement>(null), root = useRef<HTMLDivElement>(null);
  const id = useId();
  const location = (s: SessionView) => `${s.group || "Ungrouped"} · ${s.hostLabel || hostName(s.key)}`;
  const matches = sessions.filter(s => !hiddenHost(splitSessionRef(s.key).host) && !["archived", "merged"].includes(s.state))
    .filter(s => `${s.label} ${location(s)}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()));
  useEffect(() => {
    if (!open) return;
    input.current?.focus();
    const outside = (e: PointerEvent) => { if (e.target instanceof Node && !root.current?.contains(e.target)) setOpen(false); };
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);
  function select(key: string) { setOpen(false); onSelect(key); toggle.current?.focus(); }
  return <div ref={root} className={`rd-focus-search${open ? " open" : ""}`} onKeyDown={event => {
    if (event.key === "Escape" && open) { event.stopPropagation(); event.preventDefault(); setOpen(false); toggle.current?.focus(); }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const buttons = Array.from(root.current?.querySelectorAll<HTMLButtonElement>(".rd-focus-search-result") ?? []);
      if (!buttons.length) return;
      const index = buttons.indexOf(document.activeElement as HTMLButtonElement);
      const next = event.key === "ArrowDown" ? Math.min(index + 1, buttons.length - 1) : Math.max(index - 1, 0);
      buttons[next]?.focus(); event.preventDefault();
    }
  }}>
    {open && <input ref={input} type="search" aria-label="Search sessions and folders" placeholder="Session or folder…" value={query}
      onChange={e => setQuery(e.target.value)} onKeyDown={e => { if (e.key === "Enter" && matches[0]) { e.preventDefault(); select(matches[0].key); } }} />}
    <button ref={toggle} type="button" className="rd-btn rd-btn-sm rd-btn-ghost" aria-label="Search Focus sessions" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => { setQuery(""); setOpen(!open); }}><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m15.5 15.5 5 5" /></svg></button>
    {open && <div data-native-browser-overlay className="rd-focus-search-results" id={id} aria-label="Matching sessions">
      <p>All sessions · names and folders</p>
      {matches.length ? matches.map(s => <button className="rd-focus-search-result" type="button" key={s.key} onClick={() => select(s.key)}>
        <SessionActivityBadge session={s} initials={s.label.split(/[\s_-]+/).slice(0, 2).map(p => Array.from(p)[0]).join("").toLocaleUpperCase()} />
        <span>{s.label}<small>{location(s)}</small></span><small>{s.pinned ? "Pinned" : "Not pinned"}</small>
      </button>) : <p>No matching sessions. Try a folder name.</p>}
    </div>}
  </div>;
}
