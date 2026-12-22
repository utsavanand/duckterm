import { BrowserPaneButton } from "./browserPane";
import { FocusSearch } from "./FocusSearch";
import { SessionActivityBadge } from "./SessionActivityBadge";
import { useTerminalCache } from "./terminalCache";
import { sessionStateLabel } from "./sessions";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Edge,
  LayoutNode,
  evenColumns,
  evenRow,
  leaves,
  moveToEdge,
  removeLeaf,
  resizeSplit,
} from "./gridLayout";
import { addPane, loadGrid, reconcileGrid, saveGrid } from "./gridStorage";
import { SessionPin } from "./SessionPin";
import { Terminal } from "./Terminal";
import { SessionView } from "./types";

// Fullscreen grid for ONE folder's terminals (subfolders included). Panes work
// like iTerm/tmux splits: drag a tile's header onto another tile's LEFT/RIGHT
// edge to sit side-by-side, TOP/BOTTOM to stack — the drop zone highlights as
// you hover. Bars between panes drag to resize. Collapsed sessions dock to a
// bottom strip as chips.
export function GridView({
  title,
  agents,
  folders,
  themeFor,
  onSwitchFolder,
  onClose,
  focus = false,
  storageKey,
  onPin, searchSessions, focusTarget, onFocusSession, navigationButtons,
}: {
  title: string;
  searchSessions?: SessionView[];
  focusTarget?: { key: string; revision: number } | null;
  onFocusSession?: (key: string) => void;
  navigationButtons?: ReactNode;
  focus?: boolean;
  storageKey?: string;
  onPin?: (session: SessionView) => Promise<void>;
  agents: SessionView[];
  folders: string[];
  themeFor: (s: SessionView) => string;
  onSwitchFolder: (folder: string) => void;
  onClose: () => void;
}) {
  const available = searchSessions ?? agents;
  const byKey = useMemo(() => new Map(available.map((a) => [a.key, a])), [available]);
  const [spotlight, setSpotlight] = useState<string | null>(null);
  useEffect(() => { setSpotlight(focusTarget?.key ?? null); }, [focusTarget]);
  const focused = focus && spotlight && byKey.has(spotlight) ? spotlight : null;
  const newPaneLimit = focus ? 3 : Infinity;
  const [initial] = useState(() => loadGrid(storageKey, agents.map(a => a.key), newPaneLimit));
  const [tree, setTree] = useState<LayoutNode | null>(initial.tree);
  const [docked, setDocked] = useState<Set<string>>(() => new Set(initial.docked));
  const [dragKey, setDragKey] = useState<string | null>(null);
  const [drop, setDrop] = useState<{ key: string; edge: Edge } | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const visibleKeys = tree ? leaves(tree) : [];
  // Search may reveal an unpinned or docked session without modifying the saved grid.
  const extraKeys = useTerminalCache(available.map(s => s.key).filter(key => !visibleKeys.includes(key)),
    focused && !visibleKeys.includes(focused) ? focused : null);
  const agentKeys = JSON.stringify(agents.map(a => a.key).sort());
  useEffect(() => {
    const next = reconcileGrid({ tree, docked: [...docked] }, JSON.parse(agentKeys), newPaneLimit);
    setTree(next.tree);
    setDocked(new Set(next.docked));
    // Reconcile membership only; layout edits are handled by the controls below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentKeys]);
  useEffect(() => {
    saveGrid(storageKey, reconcileGrid({ tree, docked: [...docked] }, JSON.parse(agentKeys), newPaneLimit));
  }, [storageKey, tree, docked, agentKeys, newPaneLimit]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  function preset(cols: number) {
    const keys = tree ? leaves(tree) : [];
    if (keys.length === 0) return;
    setTree(cols === 0 ? evenRow(keys) : evenColumns(keys, cols));
  }

  function collapse(key: string) {
    setDocked((prev) => new Set(prev).add(key));
    setTree((t) => (t ? removeLeaf(t, key) : t));
  }

  function expand(key: string) {
    setDocked((prev) => {
      const next = new Set(prev);
      next.delete(key);
      return next;
    });
    setTree((t) => addPane(t, key));
  }

  function edgeFor(e: React.DragEvent, el: HTMLElement): Edge {
    const r = el.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width;
    const y = (e.clientY - r.top) / r.height;
    const d: [Edge, number][] = [
      ["left", x],
      ["right", 1 - x],
      ["top", y],
      ["bottom", 1 - y],
    ];
    d.sort((a, b) => a[1] - b[1]);
    return d[0][0];
  }

  function startResize(
    e: React.PointerEvent,
    dir: "row" | "col",
    path: number[],
    index: number,
  ) {
    e.preventDefault();
    e.stopPropagation();
    const container = rootRef.current;
    if (!container) return;
    const rect = container.getBoundingClientRect();
    const px = dir === "row" ? rect.width : rect.height;
    let last = dir === "row" ? e.clientX : e.clientY;
    const onMove = (ev: PointerEvent) => {
      const pos = dir === "row" ? ev.clientX : ev.clientY;
      // Pixel movement scaled into weight units against the full container —
      // approximate for nested splits, but the drag FEELS direct, which is
      // what matters.
      const delta = ((pos - last) / px) * 3;
      last = pos;
      setTree((t) => (t ? resizeSplit(t, path, index, delta) : t));
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  }

  function renderNode(node: LayoutNode, path: number[]): JSX.Element | null {
    if (node.type === "leaf") {
      const s = byKey.get(node.key);
      if (!s) return null;
      const isDrop = drop?.key === node.key;
      return (
        <div
          className="rd-grid-tile" data-browser-session={s.key}
          onDragOver={(e) => {
            if (!dragKey || dragKey === node.key) return;
            e.preventDefault();
            setDrop({ key: node.key, edge: edgeFor(e, e.currentTarget) });
          }}
          onDragLeave={() => setDrop((d) => (d?.key === node.key ? null : d))}
          onDrop={(e) => {
            e.preventDefault();
            if (dragKey && drop?.key === node.key) {
              setTree((t) =>
                t ? moveToEdge(t, dragKey, node.key, drop.edge) : t,
              );
            }
            setDragKey(null);
            setDrop(null);
          }}
        >
          {isDrop && <div className={`rd-grid-dropzone ${drop!.edge}`} />}
          <div
            className="rd-grid-tile-head"
            draggable={!focused}
            title={focused ? undefined : "Drag onto another tile's edge — left/right sits beside it, top/bottom stacks"}
            onDragStart={() => setDragKey(node.key)}
            onDragEnd={() => {
              setDragKey(null);
              setDrop(null);
            }}
          >
            {focus ? <SessionActivityBadge session={s} initials={s.label.split(/[\s_-]+/).slice(0, 2).map(p => Array.from(p)[0]).join("").toLocaleUpperCase()} /> :
              <span className={`rd-state st-${s.state}`}><span className="dot" /></span>}
            <span className="rd-grid-tile-name">{s.label}</span>
            {s.branch && (
              <span className="rd-grid-tile-branch">⎇ {s.branch}</span>
            )}
            <span className="rd-spacer" />
            <BrowserPaneButton sessionKey={s.key} />
            {focus && onFocusSession && <button className="rd-grid-tile-collapse" title={focused ? "Restore grid" : `Focus ${s.label}`}
              aria-label={focused ? "Restore grid" : `Focus ${s.label}`}
              onClick={() => focused ? setSpotlight(null) : onFocusSession(s.key)}>{focused ? "▦" : "⤢"}</button>}
            {focus && onPin && <SessionPin session={s} onToggle={onPin} />}
            <button
              className="rd-grid-tile-collapse"
              title="Collapse to the dock"
              onClick={() => { setSpotlight(null); if (agents.some(a => a.key === node.key)) collapse(node.key); }}
            >
              ▾
            </button>
          </div>
          <div className="rd-grid-tile-term">
            {focus && (["stopped", "archived", "terminated", "interrupted"].includes(s.state) || !s.ptyOwned) ? (
              <p className="rd-focus-at-rest">{["stopped", "archived", "terminated", "interrupted"].includes(s.state)
                ? `${s.label} is ${sessionStateLabel(s.state)}. Its pin is saved.`
                : "This session has no terminal in this app."}</p>
            ) : <Terminal sessionKey={node.key} folder={s.group} theme={themeFor(s)} active={(!focused && visibleKeys.includes(node.key)) || focused === node.key} focusRequest={focused === node.key ? focusTarget?.revision ?? 0 : 0} />}
          </div>
        </div>
      );
    }
    const total = node.weights.reduce((a, b) => a + b, 0);
    return (
      <div className={`rd-grid-split ${node.dir}`}>
        {node.children.map((child, i) => (
          <div
            key={child.type === "leaf" ? child.key : `s${i}`}
            className="rd-grid-cell"
            style={{ flexGrow: node.weights[i] / total, display: focused && !leaves(child).includes(focused) ? "none" : undefined }}
          >
            {renderNode(child, [...path, i])}
            {!focused && i < node.children.length - 1 && (
              <div
                className={
                  node.dir === "row" ? "rd-grid-split-v" : "rd-grid-split-h"
                }
                title="Drag to resize"
                onPointerDown={(e) => startResize(e, node.dir, path, i)}
              />
            )}
          </div>
        ))}
      </div>
    );
  }

  const dockedList = agents.filter((a) => docked.has(a.key));
  const shown = tree ? leaves(tree).length : 0;

  return (
    <div className="rd-grid">
      <div className="rd-grid-bar">
        {focus && navigationButtons}
        <span className="rd-grid-title">
          {focus ? `Focus · ${agents.length} pinned` : `${shown + dockedList.length} running`}
        </span>
        {!focus && <select
          className="rd-grid-folder"
          value={title}
          onChange={(e) => onSwitchFolder(e.target.value)}
        >
          {!folders.includes(title) && <option value={title}>{title}</option>}
          {folders.map((f) => (
            <option key={f} value={f}>
              {f}
            </option>
          ))}
        </select>}
        <select
          className="rd-grid-folder rd-grid-cols"
          title="Reset the arrangement to an even layout"
          value=""
          onChange={(e) => {
            if (e.target.value !== "") preset(Number(e.target.value));
          }}
        >
          <option value="">reset layout…</option>
          <option value={0}>side by side</option>
          <option value={1}>1 column</option>
          <option value={2}>2 columns</option>
          <option value={3}>3 columns</option>
          {!focus && <option value={4}>4 columns</option>}
        </select>
        {focus && <button className="rd-btn rd-btn-sm rd-btn-ghost" onClick={() => setSpotlight(null)} title="Restore the Focus grid">▦ Grid</button>}
        <span className="rd-grid-hint">
          drag a title bar onto a tile's edge to split
        </span>
        <span className="rd-spacer" />
        {focus && onFocusSession && <FocusSearch sessions={available} onSelect={onFocusSession} />}
        <button className="rd-btn rd-btn-sm rd-btn-ghost" onClick={onClose}>
          {focus ? "← Sessions (esc)" : "Exit grid (esc)"}
        </button>
      </div>
      {!tree ? (
        <p className="rd-panel-empty" hidden={!!focused}>
          {dockedList.length > 0
            ? "Every session is collapsed — click a chip below to expand it."
            : focus ? "No pinned sessions. Return to Sessions to pin one." : "No running terminals in this workspace."}
        </p>
      ) : (
        <div ref={rootRef} className="rd-grid-tiles-tree" style={focused && !visibleKeys.includes(focused) ? { display: "none" } : undefined}>
          {renderNode(tree, [])}
        </div>
      )}
      {extraKeys.map(key => <div key={key} className="rd-grid-tiles-tree" style={focused === key ? undefined : { display: "none" }}>
        {renderNode({ type: "leaf", key }, [])}
      </div>)}
      {dockedList.length > 0 && (
        <div className="rd-grid-dock">
          {dockedList.map((s) => (
            <button
              key={s.key}
              className="rd-grid-dock-chip"
              title="Bring back into the grid"
              onClick={() => { setSpotlight(null); expand(s.key); }}
            >
              <span className={`rd-state st-${s.state}`}>
                <span className="dot" />
              </span>
              {s.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
