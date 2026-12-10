import { FloatingMarker } from "./floatingAgents";
import { sameSiblings, useSidebarOrder } from "./sidebarOrder";
import { useSidebarDrag, type SidebarDrag } from "./useSidebarDrag";
import "./sidebarOrder.css";
import { sessionStateLabel } from "./sessions";
import { sidebarFolders } from "./sidebarFolders";
import { openSessionActions } from "./SessionActionMenu";
import { AgentNameSearch, HighlightName, matchesAgentName } from "./AgentNameSearch";
import { SidebarFilters } from "./SidebarFilters";
import { hasFilters, matchesFilters, sidebarSessions, SidebarFilterControls } from "./sidebarFilterState";
import { desktop } from "./desktop";
import { SessionPin } from "./SessionPin";
import { SessionLocationDuck } from "./SessionLocationDuck";
import { HelperAgents } from "./HelperAgents";
import { ReactNode, useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction, type MutableRefObject } from "react";
import { api } from "./api";
import { Duck, poseFor } from "./Duck";
import { contextLevel, effectiveState, fmtTokens } from "./sessions";
import { SessionView } from "./types";
import { useToast } from "./ui";
import { useFeature } from "./edition";

// The left panel: every session as a row, with forks nested under their parent
// via parentKey. Keep Focus pins beside sessions; session actions live in the right-click menu.
export function AgentTree({
  expansion,
  filterControls,
  sessions,
  now,
  folders: savedFolders,
  selectedKey,
  contextKey,
  selectedFolder,
  onOpenFolder,
  onFolderRenamed,
  onFolderDeleted,
  onOpen,
  onOpenInbox,
  onPin,
  onFoldersChanged,
  onSessionMoved,
  onOpenGrid,
  onNewSessionIn,
  onOpenFolderInbox,
  folderThemes,
  onOpenFolderAppearance,
}: {
  expansion?: { folders: [Set<string>, Dispatch<SetStateAction<Set<string>>>]; archives: [boolean, Dispatch<SetStateAction<boolean>>]; scroll: MutableRefObject<{ tree: number; content: number }> };
  filterControls: SidebarFilterControls;
  sessions: SessionView[];
  now: number;
  folders: string[];
  selectedKey: string | null;
  contextKey?: string | null;
  selectedFolder?: string | null;
  onOpenFolder?: (folder: string) => void;
  onFolderRenamed?: (from: string, to: string) => void;
  onFolderDeleted?: (folder: string) => void;
  onOpen: (key: string) => void;
  onOpenInbox?: (key: string) => void;
  onPin?: (session: SessionView) => Promise<void>;
  onFoldersChanged: () => void;
  onSessionMoved: (key: string, group: string) => void;
  onOpenGrid: (folder: string) => void;
  onNewSessionIn: (folder: string) => void;
  onOpenFolderInbox?: (folder: string) => void;
  folderThemes: Record<string, string>;
  onOpenFolderAppearance?: (folder: string) => void;
}) {
  const { query, setQuery, filters, toggle, clear, saveError, expanded } = filterControls;
  const ordering = useSidebarOrder(sessions);
  const visibleSessions = sidebarSessions(ordering.sessions);
  const dragRoot = useRef<HTMLDivElement | null>(null);
  const savedScroll = expansion?.scroll;
  // Restore on mount, not on every render: a selection or drag update must not
  // rewind scrolling before the browser has dispatched its next scroll event.
  const attachContent = useCallback((node: HTMLDivElement | null) => {
    dragRoot.current = node;
    if (node && savedScroll) node.scrollTop = savedScroll.current.content;
  }, [savedScroll]);
  const attachTree = useCallback((node: HTMLDivElement | null) => {
    if (node && savedScroll) node.scrollTop = savedScroll.current.tree;
  }, [savedScroll]);
  const archivedSessions = sessions.filter(s => ["archived", "merged"].includes(s.state));
  const localArchives = useState(false);
  const [archivesOpen, setArchivesOpen] = expansion?.archives ?? localArchives;
  const search = query.trim();
  const searching = search.length > 0;
  const namedSessions = visibleSessions.filter(s => matchesAgentName(s.label, search) || matchesAgentName(s.group || "Ungrouped", search));
  const matchingSessions = namedSessions.filter(s => matchesFilters(s, filters, now));
  const filtering = hasFilters(filters) || searching;
  const localFolders = useState<Set<string>>(() => new Set());
  const [expandedFolders, setExpandedFolders] = expansion?.folders ?? localFolders;
  useEffect(() => {
    const reveal = (event: Event) => {
      const path = (event as CustomEvent<string>).detail;
      const parts = path.split("/");
      setExpandedFolders(current => new Set([...current, ...parts.map((_, i) => parts.slice(0, i + 1).join("/"))]));
    };
    window.addEventListener("reveal-sidebar-folder", reveal);
    return () => window.removeEventListener("reveal-sidebar-folder", reveal);
  }, [setExpandedFolders]);
  const folders = sidebarFolders(savedFolders, sessions);
  const toast = useToast();
  const roots = buildForest(visibleSessions);
  const drag = useSidebarDrag(dragRoot, visibleSessions, ordering.reorder, moveToGroup);
  function moveByKey(key: string, direction: number) {
    const source = visibleSessions.find(s => s.key === key);
    if (!source) return;
    const siblings = visibleSessions.filter(s => sameSiblings(source, s));
    const index = siblings.findIndex(s => s.key === key);
    const target = siblings[index + direction];
    if (target) { ordering.reorder(key, target.key, direction > 0); drag.announce(`${source.label} reordered.`); }
  }

  // Drop a session onto a folder header (or the ungrouped zone) to move it there.
  async function moveToGroup(key: string, group: string) {
    // Optimistically reflect the move so the row jumps folders immediately; the
    // PATCH doesn't emit an SSE event, so without this the UI lags until refresh.
    onSessionMoved(key, group);
    try {
      await api.setGroup(key, group);
      toast(group ? `Moved to ${group}` : "Removed from workspace");
      onFoldersChanged();
    } catch (e) {
      toast(`Move failed: ${(e as Error).message}`, "err");
    }
  }

  // Drag one folder onto another to nest it; onto the root zone (or the ⬆
  // header button) to un-nest.
  async function moveFolder(name: string, parent: string) {
    if (name === parent || parent.startsWith(name + "/")) return;
    try {
      const r = await api.moveFolder(name, parent);
      if (r.pending) { toast("Workspace change pending sync. Open Settings → Collaboration to review."); onFoldersChanged(); return; }
      // Sessions follow the move server-side; mirror locally or they'd render
      // under a group path that no longer exists (invisible until reload).
      for (const s of sessions) {
        if (s.group === name) onSessionMoved(s.key, r.to);
        else if (s.group?.startsWith(name + "/"))
          onSessionMoved(s.key, r.to + s.group.slice(name.length));
      }
      onFolderRenamed?.(name, r.to);
      toast(`Moved to ${r.to}`);
      onFoldersChanged();
    } catch (e) {
      // A conflicting destination may have been created in another window.
      // Refresh it even when this move failed so the owner can see it.
      onFoldersChanged();
      toast(`Move failed: ${(e as Error).message}`, "err");
    }
  }

  async function renameFolder(path: string) {
    const leaf = path.split("/").pop() ?? path;
    const name = window.prompt(`Rename workspace "${leaf}" to:`, leaf)?.trim();
    if (!name || name === leaf) return;
    if (name.includes("/")) {
      toast("Workspace names can't contain '/'", "err");
      return;
    }
    const parent = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
    const next = parent ? `${parent}/${name}` : name;
    try {
      const result = await api.renameFolder(path, name);
      if (result.pending) { toast("Workspace change pending sync. Open Settings → Collaboration to review."); onFoldersChanged(); return; }
      // Sessions follow the rename server-side; mirror it locally so rows
      // don't jump to Ungrouped until the next refetch.
      for (const s of sessions) {
        if (s.group === path) onSessionMoved(s.key, next);
        else if (s.group?.startsWith(path + "/"))
          onSessionMoved(s.key, next + s.group.slice(path.length));
      }
      onFoldersChanged();
      onFolderRenamed?.(path, next);
      toast(`Renamed to ${next}`);
    } catch (e) {
      toast(`Rename failed: ${(e as Error).message}`, "err");
    }
  }

  async function createSubfolder(parent: string) {
    const name = window.prompt(`New workspace inside "${parent}":`)?.trim();
    if (!name) return;
    try {
      const result = await api.createFolder(`${parent}/${name.replaceAll("/", "-")}`);
      if (result.pending) toast("Workspace creation pending sync. Open Settings → Collaboration to review.");
      onFoldersChanged();
    } catch (e) {
      toast(`Create failed: ${(e as Error).message}`, "err");
    }
  }

  async function removeFolder(name: string) {
    if (
      !window.confirm(
        `Delete workspace "${name}"? Its sessions return to Ungrouped.`,
      )
    )
      return;
    try {
      const result = await api.deleteFolder(name);
      if (result.pending) { toast("Workspace deletion pending sync. Open Settings → Collaboration to review."); onFoldersChanged(); return; }
      for (const s of sessions) {
        if (s.group === name || s.group?.startsWith(name + "/")) onSessionMoved(s.key, "");
      }
      onFolderDeleted?.(name);
      toast(`Deleted workspace ${name}`);
      onFoldersChanged();
    } catch (e) {
      toast(`Delete failed: ${(e as Error).message}`, "err");
    }
  }

  // Group root sessions by their folder label; forks stay nested under their root.
  const ungrouped: Node[] = [];
  const byFolder = new Map<string, Node[]>();
  for (const node of roots) {
    const g = node.session.group;
    if (g) (byFolder.get(g) ?? byFolder.set(g, []).get(g)!).push(node);
    else ungrouped.push(node);
  }

  // `indent` is the FOLDER depth (visual only); TreeRow's own `depth` tracks
  // fork nesting — conflating them made grouped sessions render flush-left,
  // visually outside the folder that contains them.
  const renderNode = (node: Node, indent: number) => (
    <TreeRow
      key={node.session.key}
      node={node}
      depth={0}
      indent={indent}
      drag={drag}
      onMoveBy={moveByKey}
      now={now}
      selectedKey={selectedKey} contextKey={contextKey}
      onOpen={onOpen}
      onOpenInbox={onOpenInbox}
      onPin={onPin}
    />
  );

  const hasFolders = folders.length > 0;
  if (sessions.length === 0 && !hasFolders) {
    return <p className="rd-panel-empty">No agents yet.</p>;
  }

  // Folders nest by path ("orders/refunds"): render the tree recursively.
  const topLevel = folders.filter((f) => !f.includes("/"));
  const childrenOf = (path: string) =>
    folders.filter(
      (f) =>
        f.startsWith(path + "/") && !f.slice(path.length + 1).includes("/"),
    );

  // A folder's count is its whole SUBTREE (own sessions + every descendant
  // folder's) — a parent showing 0 while its child holds 2 read as empty.
  const subtreeCount = (path: string) =>
    [...byFolder.entries()].reduce(
      (n, [g, nodes]) =>
        g === path || g.startsWith(path + "/") ? n + nodes.length : n,
      0,
    );

  const renderFolder = (path: string, depth: number) => (
    <GroupHeader
      key={path}
      name={path}
      collapsed={!expandedFolders.has(path)}
      onToggle={() => setExpandedFolders(current => {
        const next = new Set(current);
        if (next.has(path)) next.delete(path); else next.add(path);
        return next;
      })}
      selected={selectedFolder === path}
      pointerOver={drag.drop !== null && "group" in drag.drop && drag.drop.group === path}
      onOpen={() => onOpenFolder?.(path)}
      depth={depth}
      count={subtreeCount(path)}
      onDropSession={moveToGroup}
      onDropFolder={moveFolder}
      onDelete={() => removeFolder(path)}
      onRename={() => renameFolder(path)}
      onNewSubfolder={() => createSubfolder(path)}
      onNewSession={() => onNewSessionIn(path)}
      onUnnest={path.includes("/") ? () => moveFolder(path, "") : undefined}
      onOpenGrid={() => onOpenGrid(path)}
      onOpenInbox={onOpenFolderInbox && (() => onOpenFolderInbox(path))}
      theme={folderThemes[path]}
      onOpenAppearance={() => onOpenFolderAppearance?.(path)}
    >
      {(byFolder.get(path) ?? []).map((n) => renderNode(n, depth + 1))}
      {childrenOf(path).map((c) => renderFolder(c, depth + 1))}
    </GroupHeader>
  );

  return (
    <div className="rd-sidebar-content" ref={attachContent}
      onScroll={event => { if (expansion) expansion.scroll.current.content = event.currentTarget.scrollTop; }} onKeyDown={event => {
      if (event.key === "Escape" && filtering) {
        event.preventDefault();
        event.stopPropagation();
        if (searching) { setQuery(""); event.currentTarget.querySelector<HTMLInputElement>(".rd-agent-search input")?.focus(); return; }
        clear();
        if (expanded) event.currentTarget.querySelector<HTMLButtonElement>(".rd-filter-chip")?.focus();
        else event.currentTarget.closest(".rd-agents")?.querySelector<HTMLButtonElement>(".rd-filter-toggle")?.focus();
      }
    }}>
    <div className="rd-order-announcement" role="status" aria-live="polite">{drag.message}</div>
    {ordering.error && <p className="rd-order-error" role="alert">{ordering.error}</p>}
    <AgentNameSearch value={query} onChange={setQuery} />
    <SidebarFilters sessions={namedSessions} query={search} totalSessions={visibleSessions.length} now={now} filters={filters} onToggle={toggle} onClear={clear} saveError={saveError} expanded={expanded} />
    <div className="rd-tree" ref={attachTree}
      onScroll={event => { if (expansion) expansion.scroll.current.tree = event.currentTarget.scrollTop; }}>
      {filtering ? <>
        {matchingSessions.map(s => <TreeRow nameQuery={search} key={s.key} node={{ session: s, children: [] }} depth={0} now={now} selectedKey={selectedKey} contextKey={contextKey} onOpen={onOpen} onOpenInbox={onOpenInbox} onPin={onPin} showFolder />)}
        {!matchingSessions.length && <div className="rd-filter-empty">{searching ? `No agents match “${search}”${hasFilters(filters) ? " with these filters" : ""}.` : "No sessions match these filters."}{searching && <button onClick={() => setQuery("")}>Clear search</button>}{hasFilters(filters) && <button onClick={clear}>Clear filters</button>}</div>}
      </> : <>
      {/* All folders render (even empty ones) so you can create then fill them. */}
      {topLevel.map((name) => renderFolder(name, 0))}
      {/* Ungrouped sessions sit at the root; dropping here clears the folder
          (or un-nests a dropped folder to the top level). */}
      <DropZone
        group=""
        onDropSession={moveToGroup}
        onDropFolder={moveFolder}
        active={hasFolders}
        pointerOver={drag.drop !== null && "group" in drag.drop && drag.drop.group === ""}
      >
        {ungrouped.map((n) => renderNode(n, 0))}
      </DropZone>
      {archivedSessions.length > 0 && <div className="rd-archive-list">
        <button aria-expanded={archivesOpen} onClick={() => setArchivesOpen(v => !v)}>{archivesOpen ? "▾" : "▸"} Archived sessions ({archivedSessions.length})</button>
        {archivesOpen && archivedSessions.map(s => <TreeRow key={s.key} node={{ session: s, children: [] }} depth={0} now={now} selectedKey={selectedKey} contextKey={contextKey} onOpen={onOpen} showFolder />)}
      </div>}
      </>}
    </div>
    </div>
  );
}

// A collapsible folder header: drop target for sessions AND folders, drag
// source for nesting, with subfolder + grid actions. Folders are paths; the
// header shows only the leaf name.
function GroupHeader({
  collapsed,
  onToggle,
  selected,
  onOpen,
  onDelete,
  name,
  depth,
  count,
  onDropSession,
  onDropFolder,
  onRename,
  onNewSubfolder,
  onNewSession,
  onUnnest,
  onOpenGrid,
  onOpenInbox,
  theme,
  onOpenAppearance,
  children,
  pointerOver = false,
}: {
  name: string;
  collapsed: boolean;
  onToggle: () => void;
  selected: boolean;
  onOpen: () => void;
  depth: number;
  onRename: () => void;
  onDelete: () => void;
  count: number;
  onDropSession: (key: string, group: string) => void;
  onDropFolder: (name: string, parent: string) => void;
  onNewSubfolder: () => void;
  onNewSession: () => void;
  onUnnest?: () => void; // set only for nested folders
  onOpenGrid: () => void;
  onOpenInbox?: () => void;
  theme: string | undefined;
  onOpenAppearance: () => void;
  children: ReactNode;
  pointerOver?: boolean;
}) {
  const [over, setOver] = useState(false);
  const leaf = name.split("/").pop();
  return (
    <div className={`rd-group${over || pointerOver ? " drop-over" : ""}`}>
      <div
        className={`rd-group-head${selected ? " selected" : ""}`}
        data-session-drop-group={name}
        style={{ paddingLeft: 14 + depth * 16 }}
        draggable
        onDragStart={(e) => {
          e.stopPropagation();
          e.dataTransfer.setData("text/rd-folder", name);
          e.dataTransfer.effectAllowed = "move";
        }}
        onDragOver={(e) => {
          if (
            e.dataTransfer.types.includes("text/rd-session") ||
            e.dataTransfer.types.includes("text/rd-folder")
          ) {
            e.preventDefault();
            e.stopPropagation();
            setOver(true);
          }
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          e.stopPropagation();
          setOver(false);
          const key = e.dataTransfer.getData("text/rd-session");
          if (key) onDropSession(key, name);
          const folder = e.dataTransfer.getData("text/rd-folder");
          if (folder) onDropFolder(folder, name);
        }}
      >
        <button className="rd-group-caret" aria-label={`${collapsed ? "Expand" : "Collapse"} ${name}`} aria-expanded={!collapsed} onClick={onToggle}>{collapsed ? "▸" : "▾"}</button>
        <button
          className="rd-group-name"
          aria-pressed={selected}
          onClick={onOpen}
          title="Double-click to rename"
          // Name the workspace in the tooltip only when the ellipsis hides part of it.
          onMouseEnter={(e) => {
            const button = e.currentTarget;
            button.title = button.scrollWidth > button.clientWidth ? `${leaf} · Double-click to rename` : "Double-click to rename";
          }}
          onDoubleClick={(e) => {
            e.stopPropagation();
            onRename();
          }}
        >
          {leaf}
        </button>
        <span className="rd-group-count">{count}</span>
        <div className="rd-workspace-actions" role="group" aria-label={`Actions for ${name}`}>
        {onOpenInbox && <button
          className="rd-group-phone"
          title={desktop() ? "View this workspace’s interactions on This Mac" : "View workspace interactions"}
          aria-label={`View interactions in ${name}`}
          onClick={(e) => { e.stopPropagation(); onOpenInbox(); }}
        >
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
            <path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6 19.8 19.8 0 0 1-3.1-8.7A2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1 1 .3 1.9.7 2.8a2 2 0 0 1-.5 2.1L8 9.9a16 16 0 0 0 6 6l1.3-1.3a2 2 0 0 1 2.1-.5c.9.4 1.8.6 2.8.7a2 2 0 0 1 1.8 2.1z" />
          </svg>
        </button>}
        <button className={`rd-group-theme-wrap${theme ? " set" : ""}`} aria-label={`Terminal colors for ${name}`} title={`Terminal colors for ${name}`} onClick={onOpenAppearance}>
          <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
            <path d="M8 4H4v16h16v-4" />
            <rect x="8" y="4" width="12" height="12" rx="1" />
            <path d="M8 16 20 4" />
          </svg>
        </button>
        <button
          className="rd-group-grid"
          title="Open this workspace's terminals in a grid"
          onClick={(e) => {
            e.stopPropagation();
            onOpenGrid();
          }}
        >
          ⛶
        </button>
        {onUnnest && (
          <button
            className="rd-group-unnest"
            title="Move this workspace to the top level"
            onClick={(e) => {
              e.stopPropagation();
              onUnnest();
            }}
          >
            ⬆
          </button>
        )}
        <button
          className="rd-group-rename"
          title="Rename this workspace (double-clicking the name works too)"
          onClick={(e) => {
            e.stopPropagation();
            onRename();
          }}
        >
          ✎
        </button>
        <button
          className="rd-group-add"
          title="New session in this workspace"
          onClick={(e) => {
            e.stopPropagation();
            onNewSession();
          }}
        >
          +
        </button>
        <button
          className="rd-group-subfolder"
          title="New workspace inside this one"
          onClick={(e) => {
            e.stopPropagation();
            onNewSubfolder();
          }}
        >
          ⊞
        </button>
        <button
          className="rd-group-del"
          title="Delete workspace and its nested workspaces (sessions return to Ungrouped)"
          onClick={(e) => {
            e.stopPropagation();
            onDelete();
          }}
        >
          ✕
        </button>
        </div>
      </div>
      {!collapsed && <div className="rd-group-body">{children}</div>}
    </div>
  );
}

// The catch-all zone for ungrouped sessions. Only a visible drop target when
// groups exist (otherwise it's just the plain list).
function DropZone({
  group,
  onDropSession,
  onDropFolder,
  active,
  children,
  pointerOver = false,
}: {
  group: string;
  onDropSession: (key: string, group: string) => void;
  onDropFolder: (name: string, parent: string) => void;
  active: boolean;
  children: ReactNode;
  pointerOver?: boolean;
}) {
  const [over, setOver] = useState(false);
  return (
    <div
      className={`rd-dropzone${active ? " has-groups" : ""}${over || pointerOver ? " drop-over" : ""}`}
      onDragOver={(e) => {
        if (
          active &&
          (e.dataTransfer.types.includes("text/rd-session") ||
            e.dataTransfer.types.includes("text/rd-folder"))
        ) {
          e.preventDefault();
          setOver(true);
        }
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setOver(false);
        const key = e.dataTransfer.getData("text/rd-session");
        if (key) onDropSession(key, group);
        const folder = e.dataTransfer.getData("text/rd-folder");
        if (folder) onDropFolder(folder, "");
      }}
    >
      {active && <div className="rd-dropzone-label" data-session-drop-group="">Ungrouped</div>}
      {children}
    </div>
  );
}

interface Node {
  session: SessionView;
  children: Node[];
}

// Nest sessions by parentKey. A session whose parent isn't in the visible set
// (e.g. filtered out) becomes its own root so it's never hidden.
function buildForest(sessions: SessionView[]): Node[] {
  const byKey = new Map(sessions.map((s) => [s.key, s]));
  const nodes = new Map<string, Node>(
    sessions.map((s) => [s.key, { session: s, children: [] }]),
  );
  const roots: Node[] = [];
  for (const s of sessions) {
    const node = nodes.get(s.key)!;
    if (s.parentKey && byKey.has(s.parentKey)) {
      nodes.get(s.parentKey)!.children.push(node);
    } else {
      roots.push(node);
    }
  }
  return roots;
}

function TreeRow({
  node,
  depth,
  indent = 0,
  showFolder = false,
  nameQuery = "",
  now,
  selectedKey,
  contextKey,
  onOpen,
  onOpenInbox,
  onPin,
  drag,
  onMoveBy,
}: {
  drag?: SidebarDrag;
  onMoveBy?: (key: string, direction: number) => void;
  node: Node;
  depth: number;
  indent?: number; // folder depth — visual offset only, unlike fork `depth`
  showFolder?: boolean;
  nameQuery?: string;
  now: number;
  selectedKey: string | null;
  contextKey?: string | null;
  onOpen: (key: string) => void;
  onOpenInbox?: (key: string) => void;
  onPin?: (session: SessionView) => Promise<void>;
}) {
  const s = node.session;
  const effState = effectiveState(s, now);
  const live = !["terminated", "stopped", "interrupted", "archived"].includes(effState);
  const stateLabel = sessionStateLabel(effState);
  const context = useFeature("context");
  const ctxLevel = context ? contextLevel(s.contextTokens, s.model, s.contextWindowTokens) : null;
  const hasChildren = node.children.length > 0;
  const [collapsed, setCollapsed] = useState(false);
  const drop = drag?.drop && "key" in drag.drop && drag.drop.key === s.key ? drag.drop : null;
  return (
    <div className={`rd-session-family${drag?.dragKey === s.key ? " rd-order-dragging" : ""}${drop ? (drop.after ? " rd-order-after" : " rd-order-before") : ""}`}>
      <div
        className={`rd-row${live ? "" : " terminated"}${ctxLevel ? ` ctx-${ctxLevel}` : ""}${s.key === selectedKey ? " selected" : ""}${s.key === contextKey ? " context-target" : ""}${s.inboxPending ? " has-inbox" : ""}`}
        title={`${s.label} · ${s.branch ? `${s.repoName ?? "repo"} · ${s.branch}` : (s.cwd ?? "—")} · ${s.runtime ?? "agent"} · ${stateLabel} · ${s.eventCount} events`}
        style={{ paddingLeft: 12 + indent * 16 + depth * 18 }}
        tabIndex={0}
        aria-label={`${s.label} session`}
        aria-haspopup="menu"
        aria-expanded={s.key === contextKey}
        data-session-key={s.key}
        data-sidebar-order-key={drag ? s.key : undefined}
        aria-description={drag ? "Drag to reorder. Alt and arrow keys move within the workspace or parent." : undefined}
        {...(drag?.bindings(s) ?? {})}
        onClickCapture={e => { if (drag?.consumeClick(s.key, e.detail)) { e.preventDefault(); e.stopPropagation(); } }}
        onContextMenu={e => { e.preventDefault(); e.stopPropagation(); openSessionActions({ key: s.key, x: e.clientX, y: e.clientY, trigger: e.currentTarget }); }}
        onKeyDown={e => {
          if (e.target !== e.currentTarget) return;
          if (onMoveBy && e.altKey && ["ArrowUp", "ArrowDown"].includes(e.key)) {
            e.preventDefault(); e.stopPropagation(); onMoveBy(s.key, e.key === "ArrowUp" ? -1 : 1);
          } else if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
            e.preventDefault(); e.stopPropagation(); const rect = e.currentTarget.getBoundingClientRect();
            openSessionActions({ key: s.key, x: rect.left + 24, y: rect.bottom, trigger: e.currentTarget });
          } else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(s.key); }
        }}
        // Only root sessions are draggable into groups; forks follow their parent.
        draggable={!drag && depth === 0 && !s.parentKey && !["archived", "merged"].includes(effState)}
        onDragStart={(e) => {
          if (drag) { e.preventDefault(); return; }
          e.dataTransfer.setData("text/rd-session", s.key);
          e.dataTransfer.effectAllowed = "move";
        }}
      >
        <div className="rd-row-main">
          {drag && <span className="rd-order-grip" aria-hidden="true">⠿</span>}
          {hasChildren ? (
            <button
              className="rd-row-collapse"
              title={collapsed ? "Show forks" : "Hide forks"}
              onClick={(e) => {
                e.stopPropagation();
                setCollapsed((c) => !c);
              }}
            >
              {collapsed ? "▸" : "▾"}
            </button>
          ) : (
            depth > 0 && <span className="rd-row-twig">⑂</span>
          )}
          {desktop() ? <SessionLocationDuck key={s.key} session={s} pose={poseFor(effState, !!s.attentionSince)} /> : <Duck key={s.key} session={s} pose={poseFor(effState, !!s.attentionSince)} size={24} celebrating={s.celebration} />}
          <span className="rd-row-click" onClick={() => onOpen(s.key)}>
            {s.branch && (
              <span
                className="rd-row-git"
                title={
                  s.worktreePath
                    ? `Working in a git worktree on ${s.branch}`
                    : `On git branch ${s.branch}`
                }
              >
                ⎇
              </span>
            )}
            <span className="rd-row-name"><HighlightName name={s.label} query={nameQuery} /></span>
            <FloatingMarker sessionKey={s.key} />
            <span className={`rd-state st-${effState}`} title={stateLabel} aria-label={stateLabel}>{stateLabel}</span>
            {!!s.inboxPending && (
              <button
                className="rd-inbox-badge"
                title={`${s.inboxPending} pending questions — answer when ready`}
                aria-label={`Open ${s.label} inbox, ${s.inboxPending} pending`}
                onClick={(event) => { event.stopPropagation(); (onOpenInbox ?? onOpen)(s.key); }}
              >Inbox {s.inboxPending}</button>
            )}
            {ctxLevel && (
              <span
                className={`rd-ctx-chip ${ctxLevel}`}
                title={`${fmtTokens(s.contextTokens!)} tokens in context — ${
                  ctxLevel === "high"
                    ? "checkpoint or compact now"
                    : "consider a checkpoint soon"
                }`}
              >
                {fmtTokens(s.contextTokens!)}
              </span>
            )}
          </span>
          {onPin && <SessionPin session={s} onToggle={onPin} />}

        </div>
        {showFolder && <div className="rd-row-folder" title={s.group || "Ungrouped"} onClick={() => onOpen(s.key)}>{s.group || "Ungrouped"}</div>}
        <div className="rd-row-meta" onClick={() => onOpen(s.key)}>
          {s.branch ? `${s.repoName ?? "repo"} · ${s.branch}` : (s.cwd ?? "—")}
          {" · "}
          {s.eventCount} ev
        </div>
        <div className="rd-row-density-detail">
          {s.runtime ?? "agent"} · {effState === "waiting" ? "Waiting for input" : s.lastTool && effState === "busy" ? `Running ${s.lastTool}` : stateLabel}
        </div>
        {s.subagents && <HelperAgents agents={s.subagents} sessionKey={s.key} showCompleted={false} />}
      </div>
      {!collapsed &&
        node.children.map((child) => (
          <TreeRow
            key={child.session.key}
            node={child}
            depth={depth + 1}
            indent={indent}
            drag={drag}
            onMoveBy={onMoveBy}
            now={now}
            selectedKey={selectedKey} contextKey={contextKey}
            onOpen={onOpen}
            onOpenInbox={onOpenInbox}
      onPin={onPin}
          />
        ))}
    </div>
  );
}
