import { useCallback, useEffect, useRef, useState, type PointerEvent } from "react";
import "./sidePanels.css";

export function useSidePanels() {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      const saved = JSON.parse(localStorage.getItem("rd.panelsCollapsed") || "{}");
      return { left: saved?.left === true, right: saved?.right === true };
    } catch { return { left: false, right: false }; }
  });
  useEffect(() => {
    try { localStorage.setItem("rd.panelsCollapsed", JSON.stringify(collapsed)); }
    catch { /* Panel controls still work when storage is unavailable. */ }
  }, [collapsed]);
  const show = useCallback((side: "left" | "right") => setCollapsed(current => current[side] ? { ...current, [side]: false } : current), []);
  return { collapsed, show, toggle: (side: "left" | "right") => setCollapsed(current => ({ ...current, [side]: !current[side] })) };
}

export function PanelToggle({ side, collapsed, onToggle }: { side: "left" | "right"; collapsed: boolean; onToggle: () => void }) {
  const label = `${collapsed ? "Show" : "Collapse"} ${side === "left" ? "Agents" : "Context"} panel`;
  const pointsLeft = side === "left" ? !collapsed : collapsed;
  return <button className="rd-panel-toggle" type="button" title={label} aria-label={label} aria-expanded={!collapsed} onClick={onToggle}>
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <rect x="2" y="2" width="12" height="12" rx="2" />
      <path d={`M${pointsLeft ? 6 : 10} 2v12`} />
      <path d={pointsLeft ? "M10 6l-2 2 2 2" : "M6 6l2 2-2 2"} />
    </svg>
  </button>;
}

const AGENTS_WIDTH_KEY = "rd.agentsWidth";
const AGENTS_WIDTH_STEP = 16;

// The defaults the Mono lab grid uses (monoWorkspace.css); they are also the minimum.
export function defaultAgentsWidth(viewport: number) { return viewport >= 1700 ? 286 : 264; }

export function clampAgentsWidth(width: number, viewport: number) {
  const min = defaultAgentsWidth(viewport);
  return Math.round(Math.min(Math.max(width, min), Math.max(min, viewport / 2)));
}

function readAgentsWidth(): number | null {
  try {
    const saved = Number(localStorage.getItem(AGENTS_WIDTH_KEY));
    return saved > 0 && Number.isFinite(saved) ? saved : null;
  } catch { return null; }
}

function writeAgentsWidth(width: number | null) {
  try {
    if (width === null) localStorage.removeItem(AGENTS_WIDTH_KEY);
    else localStorage.setItem(AGENTS_WIDTH_KEY, String(width));
  } catch { /* Resizing still works for this page when storage is unavailable. */ }
}

/** The Agents panel width the user dragged to, or null for the CSS default. The
    saved value is re-clamped against the current window, so shrinking the window
    narrows the panel and widening it again restores the chosen width. */
export function useAgentsWidth() {
  const [saved, setSaved] = useState(readAgentsWidth);
  const [viewport, setViewport] = useState(() => window.innerWidth);
  useEffect(() => {
    const measure = () => setViewport(window.innerWidth);
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, []);
  const set = useCallback((width: number, persist = true) => {
    const next = clampAgentsWidth(width, window.innerWidth);
    setSaved(next);
    if (persist) writeAgentsWidth(next);
  }, []);
  const reset = useCallback(() => { setSaved(null); writeAgentsWidth(null); }, []);
  return {
    width: saved === null ? null : clampAgentsWidth(saved, viewport),
    min: defaultAgentsWidth(viewport),
    max: Math.max(defaultAgentsWidth(viewport), Math.round(viewport / 2)),
    set,
    reset,
  };
}

export function AgentsResizeHandle({ agentsWidth }: { agentsWidth: ReturnType<typeof useAgentsWidth> }) {
  const { width, min, max, set, reset } = agentsWidth;
  const current = width ?? min;
  const drag = useRef<{ startX: number; startWidth: number; next: number; frame: number } | null>(null);
  useEffect(() => () => window.cancelAnimationFrame(drag.current?.frame ?? 0), []);
  const finish = (event: PointerEvent<HTMLDivElement>) => {
    const state = drag.current;
    if (!state) return;
    window.cancelAnimationFrame(state.frame);
    drag.current = null;
    delete event.currentTarget.dataset.dragging;
    if (state.next !== state.startWidth) set(state.next);
  };
  return <div
    className="rd-agents-resize"
    role="separator"
    aria-orientation="vertical"
    aria-label="Resize Agents panel"
    aria-valuenow={current}
    aria-valuemin={min}
    aria-valuemax={max}
    title="Drag to resize. Double-click to reset."
    tabIndex={0}
    onPointerDown={event => {
      if (event.button !== 0) return;
      event.preventDefault();
      event.currentTarget.setPointerCapture(event.pointerId);
      const startWidth = event.currentTarget.parentElement?.getBoundingClientRect().width ?? current;
      drag.current = { startX: event.clientX, startWidth, next: startWidth, frame: 0 };
      event.currentTarget.dataset.dragging = "true";
    }}
    onPointerMove={event => {
      const state = drag.current;
      if (!state) return;
      state.next = state.startWidth + event.clientX - state.startX;
      // One layout per frame: each width change refits the terminal and sends
      // the agent a resize, so pointer events must not drive it directly.
      if (!state.frame) state.frame = window.requestAnimationFrame(() => { state.frame = 0; set(state.next, false); });
    }}
    onPointerUp={finish}
    onPointerCancel={finish}
    onDoubleClick={reset}
    onKeyDown={event => {
      const step = { ArrowLeft: -AGENTS_WIDTH_STEP, ArrowRight: AGENTS_WIDTH_STEP }[event.key];
      if (step) { event.preventDefault(); set(current + step); }
      else if (event.key === "Home") { event.preventDefault(); reset(); }
      else if (event.key === "End") { event.preventDefault(); set(max); }
    }}
  />;
}
