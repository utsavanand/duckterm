import { BrowserPaneButton, useBrowserPane } from "./browserPane";
import { FloatButton, useFloatingRestore } from "./floatingAgents";
import { FloatingAgentApp } from "./FloatingAgentApp";
import { SessionTab } from "./SessionTab";
import { CollaborationPanel } from "./CollaborationPanel";
import { TerminalAppearance } from "./TerminalAppearance";
import { AppearanceSettings } from "./AppearanceSettings";
import { useInterfaceAppearance } from "./appearance";
import { sidebarFolders } from "./sidebarFolders";
import { SessionActions } from "./SessionActions";
import type { SessionActionAnchor } from "./SessionActionMenu";
import { useDesktopNotifications } from "./useDesktopNotifications";
import { SidebarFilterToggle } from "./SidebarFilters";
import { useSidebarFilters } from "./sidebarFilterState";
import fullDuckMark from "./assets/duckmark.svg?no-inline";
import codeDuckMark from "./assets/duckmark-code.svg?no-inline";
import { ArchiveUndo, useArchiveRequests } from "./ArchiveUndo";
import { sessionFetch, sessionRef } from "./hostTransport";
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { AgentsMdModal } from "./AgentsMdModal";
import { FolderView } from "./FolderView";
import { api, HarnessPreferences } from "./api";
import { canSetUpAgents, clearLaunchDraft, desktop, openNativeBugReport, rememberRuntimeSetup, runtimeSetupRequest, type RuntimeSetupState } from "./desktop";
import { Connectors } from "./Connectors";
import { SessionPanelSection } from "./SessionPanelSection";
import { ContextViews } from "./ContextViews";
import { Analytics } from "./Analytics";
import { AnalyticsTab } from "./analyticsData";
import { useRelayCount } from "./relay";
import { ForkModal } from "./ForkModal";
import { GridView } from "./GridView";
import { FloatingSessionShortcuts } from "./FloatingSessionShortcuts";
import { orderShortcuts, useShortcutPreferences } from "./shortcutPreferences";
import { CheckpointSettingsModal } from "./CheckpointSettingsModal";
import { AiModelsModal } from "./AiModelsModal";
import { FeatureFlagsModal } from "./FeatureFlagsModal";
import { RuntimeSetupWizard } from "./RuntimeSetupWizard";
import { CheckpointDialogHost } from "./CheckpointDialog";
import { BackupModal } from "./BackupModal";
import { BugReport } from "./BugReport";
import { DashboardMenus } from "./DashboardMenus";
import { LiveAgentTree, LiveControlTower, LiveHome, LiveContextPanel, LiveInboxView, LiveSessionCard } from "./liveSessionViews";
import { HarnessesModal } from "./HarnessesModal";
import { SkillKitsPage } from "./SkillKitsPage";
import { FlowsView } from "./FlowsView";
import { MemoryView } from "./MemoryView";
import { TimelineView } from "./TimelineView";
import { SessionFilesView } from "./SessionFilesView";
import { PrList } from "./review/PrList";
import { ReviewWorkspace } from "./review/ReviewWorkspace";
import type { PrRow } from "./api";
import { InboxView } from "./InboxView";
import { MessageFolderModal } from "./MessageFolderModal";
import { useInboxCounts } from "./useInboxCounts";
import { MoveRemoteModal } from "./RemoteProject";
import { LaunchModal } from "./LaunchModal";
import { Messages } from "./Messages";
import { MessagePinStrip, PinTarget, useMessagePins } from "./MessagePins";
import { NewFolderModal } from "./NewFolderModal";
import { NewTeamModal } from "./NewTeamModal";
import { Terminal } from "./Terminal";
import { SessionShell } from "./SessionShell";
import { useTerminalCache } from "./terminalCache";
import { AgentsResizeHandle, PanelToggle, useAgentsWidth, useSidePanels } from "./SidePanels";
import { SessionView } from "./types";
import {
  TermMode,
  ThemeOverrides,
  loadTermThemes,
  loadThemeOverrides,
  resolveTermTheme,
  saveThemeOverrides,
} from "./termThemes";
import { Modal, ToastProvider, useToast } from "./ui";
import { useEventStream } from "./useEventStream";
import { useSessionHistory } from "./useSessionHistory";
import { SessionNavigationButtons } from "./SessionNavigationButtons";
import { useSessionSelection } from "./useSessionSelection";
import { useTheme } from "./useTheme";
import { useGlassEffect } from "./useGlassEffect";
import { useSidebarDensity } from "./useSidebarDensity";
import { useFolders } from "./useFolders";
import "./sidebarDensity.css";
import "./oracleNavigation.css";
import { AutopilotPage, useAutopilotSummary } from "./Autopilot";
import { SupportChat } from "./SupportChat";
import { useAttended } from "./useAttended";
import { EditionProvider, useEdition } from "./edition";

function Dashboard() {
  const { sessions: sourceSessions, connected, loadedHosts, removeSessions, patchSession } =
    useEventStream();
  const { id: editionId, displayName, has, refresh: refreshEdition } = useEdition();
  useFloatingRestore(sourceSessions, loadedHosts);
  const duckMark = editionId === "full" ? fullDuckMark : codeDuckMark;
  useEffect(() => {
    const icon = document.querySelector<HTMLLinkElement>('link[rel="icon"]');
    if (!icon) return;
    const previous = icon.getAttribute("href");
    icon.setAttribute("href", duckMark);
    return () => {
      if (previous === null) icon.removeAttribute("href");
      else icon.setAttribute("href", previous);
    };
  }, [duckMark]);
  const wasConnected = useRef(false);
  useEffect(() => {
    if (connected && !wasConnected.current) refreshEdition();
    wasConnected.current = connected;
  }, [connected, refreshEdition]);
  const { pending: inboxCounts, unanswered: unansweredCounts } = useInboxCounts(has("inbox"));
  const archives = useArchiveRequests();
  const sidePanels = useSidePanels();
  const agentsWidth = useAgentsWidth();
  const sidebarFilters = useSidebarFilters();
  // Transient view state survives Focus/grid remounts; a new app launch still starts collapsed.
  const folderExpansion = useState<Set<string>>(() => new Set());
  const archiveExpansion = useState(false);
  const sidebarScroll = useRef({ tree: 0, content: 0 });
  const { preferences: shortcutPreferences } = useShortcutPreferences();
  const sessions = useMemo(
    () => sourceSessions.filter(s => !archives.requests.some(r => r.session_key === s.key)).map((s) => ({ ...s, inboxPending: inboxCounts[s.key] ?? 0, inboxUnanswered: unansweredCounts[s.key] ?? 0 })),
    [sourceSessions, inboxCounts, unansweredCounts, archives.requests],
  );
  const toast = useToast();
  const { theme, resolved: mode, setTheme } = useTheme();
  const glassControls = useGlassEffect(mode);
  const appearance = useInterfaceAppearance();
  const { density, setDensity } = useSidebarDensity();

  const [modal, setModal] = useState<
    "launch" | "agentsmd" | "folder" | "team" | "harnesses" | "backup" | "bugreport" | "collaboration" | "checkpointing" | "aimodels" | "appearance" | "agentsetup" | "featureflags" | null
  >(desktop()?.draft ? "launch" : null);
  const setupState = useRef<Promise<RuntimeSetupState> | null>(null);
  useEffect(() => {
    if (!has("harness_management") || !canSetUpAgents()) return;
    let active = true;
    setupState.current ??= runtimeSetupRequest("state", {});
    void setupState.current.then(state => {
      if (!active || !canSetUpAgents()) return;
      rememberRuntimeSetup(state);
      if (state.show_on_launch) setModal(current => current === null ? "agentsetup" : current);
    }).catch(() => undefined);
    return () => { active = false; };
  }, [has]);
  const [bugSession, setBugSession] = useState<string | null>(null);
  const [towerChosen, setTowerOpen] = useState(false);
  // Home is where the dashboard opens; choosing a session or Teams leaves it.
  const [homeChosen, setHomeOpen] = useState(true);
  const homeOpen = homeChosen && has("home");
  // Once opened, Home stays mounted while hidden so returning to it shows the
  // last data at once instead of loading every widget again.
  const [homeMounted, setHomeMounted] = useState(homeOpen);
  if (homeOpen && !homeMounted) setHomeMounted(true);
  const towerOpen = towerChosen && has("overview");
  const sidebarOracle = editionId === "full" && has("oracle") && has("overview");
  // Autopilot shares the Oracle layer: a sidebar row above Oracle opens it.
  const sidebarAutopilot = sidebarOracle && has("autopilot");
  const sidebarSupport = sidebarOracle && has("support");
  const [towerMode, setTowerMode] = useState<"oracle" | "autopilot" | "support">("oracle");
  const autopilotSummary = useAutopilotSummary(sidebarAutopilot);
  const [analyticsTab, setAnalyticsTab] = useState<AnalyticsTab | null>(null);
  const relayOpen = useRelayCount(has("oracle"));
  const defaultSelection = sessions.find(s => s.state !== "archived")?.key ?? null;
  const { selectedKey, selectSession } = useSessionSelection(sessions, defaultSelection, loadedHosts);
  const navigation = useSessionHistory(sessions, selectedKey, selectSession);
  const { navigate } = navigation;
  const [terminalFocus, setTerminalFocus] = useState({ key: "", revision: 0 });
  const [appearanceFolder, setAppearanceFolder] = useState<string | null>(null);
  const [chosenFolder, setSelectedFolder] = useState<string | null>(null);
  // Opening a workspace from the Autopilot page lands on its Flows tab; the
  // count remounts the view when that workspace is already the selected one.
  const [folderOpen, setFolderOpen] = useState<{ tab?: "flows"; n: number }>({ n: 0 });
  const selectedFolder = has("overview") ? chosenFolder : null;
  const setSelectedKey = useCallback((key: string | null) => {
    setTowerOpen(false);
    setHomeOpen(false);
    setSelectedFolder(null);
    setAppearanceFolder(null);
    navigate(key);
  }, [navigate]);
  useEffect(() => {
    const select = (event: Event) => {
      const key = (event as CustomEvent<string>).detail;
      setSelectedKey(key);
    };
    const selectNative = (event: Event) => {
      const detail = (event as CustomEvent<{host:string; key:string}>).detail;
      select(new CustomEvent("select-host-session", { detail: sessionRef(detail.host, detail.key) }));
    };
    window.addEventListener("native-select-session", selectNative);
    window.addEventListener("select-host-session", select);
    return () => { window.removeEventListener("select-host-session", select); window.removeEventListener("native-select-session", selectNative); };
  }, [setSelectedKey]);
  const showPanel = sidePanels.show;
  useEffect(() => {
    const show = (event: Event) => {
      setSelectedKey((event as CustomEvent<string>).detail);
      setTowerOpen(false);
      showPanel("right");
    };
    window.addEventListener("duckterm-checkpoint-started", show);
    return () => window.removeEventListener("duckterm-checkpoint-started", show);
  }, [setSelectedKey, showPanel]);
  const messagePins = useMessagePins(selectedKey);
  const [pinTarget, setPinTarget] = useState<(PinTarget & { sessionKey: string }) | null>(null);
  const pinSequence = useRef(0);
  const [moveKey, setMoveKey] = useState<string | null>(null);
  const remote = has("remote_workspaces");
  useEffect(() => {
    if (!remote) return;
    const move = (event: Event) => setMoveKey((event as CustomEvent<string>).detail);
    window.addEventListener("move-to-remote", move);
    return () => window.removeEventListener("move-to-remote", move);
  }, [remote]);
  const moveSession = remote ? sessions.find(s => s.key === moveKey) : undefined;
  const [actionAnchor, setActionAnchor] = useState<SessionActionAnchor | null>(null);
  const [notesKey, setNotesKey] = useState<string | null>(null);
  useEffect(() => {
    const show = (event: Event) => setActionAnchor((event as CustomEvent<SessionActionAnchor>).detail);
    window.addEventListener("session-actions", show);
    return () => window.removeEventListener("session-actions", show);
  }, []);
  const actionSession = sessions.find(s => s.key === actionAnchor?.key);
  const actionAnchorRef = useRef(actionAnchor); actionAnchorRef.current = actionAnchor;
  const closeActions = () => { if (actionAnchorRef.current !== actionAnchor) return; actionAnchor?.trigger.focus({ preventScroll: true }); setActionAnchor(null); };
  const [forkKey, setForkKey] = useState<string | null>(null);
  // Folder the next launched session should land in (folder + button).
  const [launchGroup, setLaunchGroup] = useState<string | undefined>(undefined);
  // The default coding harness (Settings): what Create team starts a role's session on.
  const [harnessPrefs, setHarnessPrefs] = useState<HarnessPreferences | null>(null);
  useEffect(() => {
    if (!has("skill_kits")) return;
    // Shown only once the server answered in full; a stub or an older server leaves the select out.
    api.harnessPreferences().then((p) => setHarnessPrefs(Array.isArray(p?.present) ? p : null), () => setHarnessPrefs(null));
  }, [has]);
  const [checkpointTarget, setCheckpointTarget] = useState<{ key: string; request: number } | null>(null);
  const [memoryTarget, setMemoryTarget] = useState<{ key: string; revision: string; checkpoint?: string } | null>(null);
  const [chosenView, setView] = useState<"terminal" | "messages" | "history" | "inbox" | "code" | "artifacts" | "memory" | "prs" | "flows">(
    "terminal",
  );
  // Live code and saved outputs are separate destinations.
  const viewFeature = { history: has("checkpoints") || has("context"), memory: has("context"), inbox: has("inbox"),
    code: has("explorer"), artifacts: has("artifacts"), prs: has("pr_review"), flows: has("skill_kits") } as Record<string, boolean>;
  const view = viewFeature[chosenView] === false ? "terminal" : chosenView;
  const [artifactTarget, setArtifactTarget] = useState<{ key: string; id: string } | null>(null);
  const [messageFolder, setMessageFolder] = useState<string | null>(null);
  // The PR open in the review workspace (PRs view); null shows the list.
  const [review, setReview] = useState<{ repo: string; ref: string; from?: string } | null>(null);
  const openReview = (row: PrRow) => setReview({ repo: row.repo, ref: row.pr ? String(row.pr.number) : row.branch, from: row.session?.name });
  const [inboxFolder, setInboxFolder] = useState<string | null>(null);
  // The folder whose terminals are tiled fullscreen; null = grid closed.
  const [gridFolder, setGridFolder] = useState<string | null>(null);
  const [focusOpen, setFocusOpen] = useState(false);
  const [focusTarget, setFocusTarget] = useState<{ key: string; revision: number } | null>(null);
  function focusSession(key: string) {
    setSelectedKey(key);
    setFocusTarget(previous => ({ key, revision: (previous?.revision ?? 0) + 1 }));
  }
  function visitSession(direction: "back" | "forward") {
    const key = navigation[direction]();
    if (!key) return;
    setTowerOpen(false); setHomeOpen(false); setSelectedFolder(null); setAppearanceFolder(null);
    setView("terminal");
    setTerminalFocus(previous => ({ key, revision: previous.revision + 1 }));
    if (focusOpen) setFocusTarget(previous => ({ key, revision: (previous?.revision ?? 0) + 1 }));
  }
  const pinnedSessions = orderShortcuts(sessions.filter((s) => s.pinned), shortcutPreferences.order);
  useEffect(() => {
    if (focusOpen && pinnedSessions.length === 0) setFocusOpen(false);
  }, [focusOpen, pinnedSessions.length]);
  async function toggleSessionPin(s: SessionView) {
    try {
      const saved = await api.setFocusPin(s.key, !s.pinned);
      patchSession(s.key, saved);
    } catch (e) {
      toast((e as Error).message, "err");
    }
  }
  // Terminal color theme, per app mode: the terminal follows the light/dark
  // toggle, and each mode remembers its own pick ("auto" = the mode default).
  // Keep earlier global preferences as a fallback; new color choices belong
  // to folders and sessions, never the text-size dialog.
  const [termThemes] = useState<Record<TermMode, string>>(loadTermThemes);
  const termTheme = termThemes[mode];
  // Per-session / per-folder theme overrides (session > nearest folder > global).
  const [themeOverrides, setThemeOverrides] =
    useState<ThemeOverrides>(loadThemeOverrides);
  useEffect(() => {
    saveThemeOverrides(themeOverrides);
  }, [themeOverrides]);
  const themeFor = (s: SessionView) =>
    resolveTermTheme(themeOverrides, termTheme, mode, s.key, s.group);
  const setSessionTheme = (key: string, theme: string | null) =>
    setThemeOverrides((o) => {
      const sessions = { ...o.sessions };
      if (theme) sessions[key] = theme;
      else delete sessions[key];
      return { ...o, sessions };
    });
  const setFolderTheme = (folder: string, theme: string | null) =>
    setThemeOverrides((o) => {
      const folders = { ...o.folders };
      if (theme) folders[folder] = theme;
      else delete folders[folder];
      return { ...o, folders };
    });

  const { folders, refreshFolders } = useFolders();
  useEffect(() => {
    void refreshFolders();
  }, [sessions.length, refreshFolders]);
  // A team's sessions reach the sidebar through the stream before the server
  // sets their group, so they would sit ungrouped until a reload (main-qa on
  // #518); patch them the way LaunchModal's handler does.
  const teamCreated = (folder: string, sessionKeys: string[]) => {
    for (const key of sessionKeys) patchSession(key, { group: folder });
    window.dispatchEvent(new CustomEvent("reveal-sidebar-folder", { detail: folder }));
    refreshFolders();
    setModal(null);
    setSelectedFolder(folder);
  };

  async function deleteSession(key: string): Promise<boolean> {
    try {
      let res = await api.remove(key);
      if (res.status === 409 && res.unmerged_commits) {
        const ok = window.confirm(
          `Branch ${res.branch} has ${res.unmerged_commits} commit(s) not merged into main. ` +
            `Delete anyway and discard that work?`,
        );
        if (!ok) return false;
        res = await api.remove(key, true);
      }
      removeSessions([key]);
      if (selectedKey === key) setSelectedKey(null);
      toast("Deleted");
      return true;
    } catch (e) {
      toast(`Delete failed: ${(e as Error).message}`, "err");
      return false;
    }
  }

  // Waiting and archived membership never change during idle settling. Read
  // raw state here; only the time-rendering children need effectiveState.
  const agents = useMemo(
    () => sessions.filter((s) => s.state !== "archived"),
    [sessions],
  );

  // "Needs you": the whole point of a fleet view is not staring at it. The
  // count rides the tab title; sessions that ENTER waiting fire a browser
  // notification (if the user granted permission via the bell).
  const waiting = useMemo(
    () => sessions.filter((s) => s.state === "waiting"),
    [sessions],
  );
  const notificationSessions = useMemo(() => sessions.map(s => ({ key: s.key, label: s.label,
    waiting: s.state === "waiting" })), [sessions]);
  const notifications = useDesktopNotifications(notificationSessions, loadedHosts);
  useEffect(() => {
    document.title = waiting.length ? `(${waiting.length}) ${(editionId ? displayName : "Loading workspace…")}` : (editionId ? displayName : "Loading workspace…");
  }, [waiting.length, displayName, editionId]);

  const selected = sessions.find((s) => s.key === selectedKey) ?? null;
  useBrowserPane(sessions, selected);
  useAttended(selected?.key ?? null, !!selected?.attentionSince);
  const forkSession = sessions.find((s) => s.key === forkKey) ?? null;
  // Grid membership includes every owned PTY; the single-session view keeps
  // only recently visited terminals mounted so hidden output stays bounded.
  const terminalAgents = useMemo(
    // Pending archives leave their cached terminal mounted during Undo.
    () => sourceSessions.filter(s => s.ptyOwned && s.state !== "archived"),
    [sourceSessions],
  );

  const mountedTerminalKeys = useTerminalCache(
    terminalAgents.map(s => s.key), view === "terminal" && selectedFolder === null ? selectedKey : null,
  );
  const mountedTerminals = terminalAgents.filter(s => mountedTerminalKeys.includes(s.key));

  // The selected agent's working directory anchors AGENTS.md (per-folder file).
  const agentsMdDir = selected?.worktreePath ?? selected?.cwd ?? null;

  // Pending rule candidates for that folder badge the AGENTS.md button — the
  // recurring-review nudge. Re-fetched when the editor closes (a save may
  // have promoted/rejected them all).
  const [ruleCandidates, setRuleCandidates] = useState(0);
  // Manual AGENTS.md editing is core; generated rule suggestions are separate.
  const candidates = has("rule_suggestions");
  useEffect(() => {
    if (!candidates || !agentsMdDir || modal === "agentsmd") return;
    let stale = false;
    sessionFetch(selected?.key ?? "", `/agents-md?dir=${encodeURIComponent(agentsMdDir)}`)
      .then((r) => r.json())
      .then((d: { rules?: { status: string }[]; proposals?: { status: string }[] }) => {
        if (!stale)
          setRuleCandidates(
            (d.rules ?? []).filter((r) => r.status === "candidate").length + (d.proposals ?? []).filter(p => p.status === "pending").length,
          );
      })
      .catch(() => undefined);
    return () => {
      stale = true;
    };
  }, [candidates, agentsMdDir, modal, selected?.key]);

  const towerVisible = towerOpen && !focusOpen && gridFolder === null;
  const closeHome = useCallback(() => setHomeOpen(false), []);
  const homeAutopilot = useMemo(() => sidebarAutopilot
    ? { summary: autopilotSummary, open: () => { setHomeOpen(false); setTowerMode("autopilot"); setTowerOpen(true); setAnalyticsTab(null); } }
    : null, [sidebarAutopilot, autopilotSummary]);
  const towerLayer = towerVisible && <div className="rd-tower-layer">
    {towerMode === "autopilot" && sidebarAutopilot ? <AutopilotPage onOpenTerminal={key => { setTowerOpen(false); setSelectedKey(key); setView("terminal"); }}
      onOpenWorkspace={folder => { setTowerOpen(false); setFolderOpen(o => ({ tab: "flows", n: o.n + 1 })); setSelectedFolder(folder); }} /> : towerMode === "support" && sidebarSupport ? <SupportChat /> : analyticsTab ? <Analytics initialTab={analyticsTab} sessions={agents} onBack={() => setAnalyticsTab(null)} /> : <LiveControlTower
      onAnalytics={setAnalyticsTab}
      agents={agents}
      onBack={() => setTowerOpen(false)}
      onOpenTerminal={key => { setSelectedKey(key); setView("terminal"); }}
    />}
  </div>;

  return (
    <div className="rd-app" data-density={density}>
      <ArchiveUndo {...archives} />
      <header className="rd-topbar">
        <span className="rd-brand">
          <img
            className="rd-brand-mark"
            src={duckMark}
            alt=""
            width={22}
            height={22}
          />
          <span className="rd-brand-name">{editionId ? displayName : ""}</span>
        </span>
        <span className="rd-live">
          <span className={`dot ${connected ? "on" : "off"}`} />
          {connected ? "Live" : "Disconnected"}
        </span>
        <span className="rd-spacer" />
        {has("home") && <button className={`rd-btn rd-btn-ghost rd-btn-sm${homeOpen ? " rd-btn-active" : ""}`} aria-pressed={homeOpen}
          onClick={() => { setHomeOpen(open => !open); setTowerOpen(false); setFocusOpen(false); setGridFolder(null); }}>
          Home
        </button>}
        <button className={`rd-btn rd-btn-ghost rd-btn-sm${focusOpen ? " rd-btn-active" : ""}`}
          disabled={!pinnedSessions.length} aria-pressed={focusOpen}
          title={pinnedSessions.length ? "Open pinned terminals" : "Pin a session to open Focus"}
          onClick={() => { setFocusTarget(null); setFocusOpen((open) => !open); setTowerOpen(false); setHomeOpen(false); }}>
          Focus · {pinnedSessions.length}
        </button>
        {has("overview") && <button
          className={`rd-btn rd-btn-ghost rd-btn-sm${towerOpen ? " rd-btn-active" : ""}`}
          aria-pressed={towerOpen}
          onClick={() => { setTowerMode("oracle"); setTowerOpen((o) => !o); setFocusOpen(false); setGridFolder(null); setHomeOpen(false); }}
          title={has("oracle") && has("fleet_monitor") ? "Fleet monitor: Ask Oracle, your agent fleet and analytics" : has("oracle") ? "Control tower: fleet insights, every agent at a glance, and Oracle chat" : "Control tower: fleet insights and every agent at a glance"}
        >
          {has("oracle") ? (has("fleet_monitor") ? "Fleet monitor" : "Oracle") : "Overview"}
          {has("oracle") && relayOpen > 0 && <span className="rd-rules-badge" aria-label={`${relayOpen} need you`}>{relayOpen}</span>}
        </button>}
        <button
          className="rd-btn rd-btn-ghost rd-btn-sm"
          onClick={() => setModal("agentsmd")}
          disabled={!agentsMdDir}
          title={
            agentsMdDir
              ? candidates && ruleCandidates
                ? `${ruleCandidates} proposed rule(s) awaiting review`
                : "Edit the AGENTS.md rules for this agent's folder"
              : "Select an agent to edit its AGENTS.md"
          }
        >
          AGENTS.md
          {candidates && ruleCandidates > 0 && (
            <span className="rd-rules-badge">{ruleCandidates}</span>
          )}
        </button>
        <DashboardMenus glassControls={glassControls} theme={theme} onTheme={setTheme} sessions={sessions} density={density} onDensity={setDensity} notifyOn={notifications.on} onNotify={() => void notifications.toggle()} notificationHelp={notifications.help}
          harness={harnessPrefs ? { present: harnessPrefs.present, value: harnessPrefs.default_harness, effective: harnessPrefs.effective, onChange: (value) => api.setHarnessPreferences(value).then(setHarnessPrefs, (e) => toast(`Could not save the default harness: ${(e as Error).message}`, "err")) } : undefined}
          onAction={(action) => {
          if (action === "bugreport") {
            try { if (openNativeBugReport()) return; }
            catch (e) { toast(`Could not open the bug reporter: ${(e as Error).message}`, "err"); return; }
            setBugSession(selectedKey);
          }

          if (action === "launch") setLaunchGroup(undefined);
          setModal(action);
        }} />
      </header>

      <div className="rd-workspace">
      {/* Keep terminals mounted at their existing size beneath the tower. Full
          leaves Agents interactive; other editions retain the fleet overview. */}
      {homeMounted && has("home") && <div className="rd-home-layer" hidden={!homeOpen}>
        <LiveHome active={homeOpen} agents={agents} onTeams={closeHome} onOpenTerminal={key => { setSelectedKey(key); setView("terminal"); }}
          autopilot={homeAutopilot}
          onAnalytics={tab => { setHomeOpen(false); setTowerOpen(true); setAnalyticsTab(tab); }} />
      </div>}
      {!sidebarOracle && towerLayer}
      <div className="rd-workspace-panes" {...((towerVisible && !sidebarOracle) || homeOpen ? { inert: "" } : {})}>
      {focusOpen ? (
        <GridView key="focus" title="Focus" focus storageKey="rd.grid.focus.v2"
          agents={pinnedSessions} folders={[]} themeFor={themeFor}
          searchSessions={sessions} focusTarget={focusTarget} onFocusSession={focusSession}
          navigationButtons={<SessionNavigationButtons previous={navigation.previous} next={navigation.next} onBack={() => visitSession("back")} onForward={() => visitSession("forward")} />}
          onPin={toggleSessionPin} onSwitchFolder={() => undefined}
          onClose={() => setFocusOpen(false)} />
      ) : gridFolder !== null ? (
        <GridView
          key={gridFolder}
          storageKey={`rd.grid.folder.${gridFolder}`}
          title={gridFolder}
          themeFor={themeFor}
          agents={terminalAgents.filter(
            (s) =>
              s.group === gridFolder || s.group?.startsWith(gridFolder + "/"),
          )}
          folders={folders}
          onSwitchFolder={setGridFolder}
          onClose={() => setGridFolder(null)}
        />
      ) : (
        <div className={`rd-panels-3${sidebarOracle ? " rd-oracle-navigation" : ""}${selectedFolder !== null ? " rd-folder-selected" : ""}${sidePanels.collapsed.left ? " rd-agents-collapsed" : ""}${sidePanels.collapsed.right ? " rd-context-collapsed" : ""}`}
          style={agentsWidth.width !== null && !sidePanels.collapsed.left ? { "--agents-width": `${agentsWidth.width}px` } as CSSProperties : undefined}>
          {sidebarOracle && towerLayer}
          <section className={`rd-agents${sidePanels.collapsed.left ? " rd-side-collapsed" : ""}`}>
            <div className="rd-panel-head">
              <span>Agents</span>
              {(agents.length > 0 || folders.length > 0) && <SidebarFilterToggle filters={sidebarFilters.filters} expanded={sidebarFilters.expanded} onToggle={sidebarFilters.toggleExpanded} />}
              <PanelToggle side="left" collapsed={sidePanels.collapsed.left} onToggle={() => sidePanels.toggle("left")} />
            </div>
            {/* With Autopilot or Support on, the rows share one strip of icons (autopilot.css). */}
            <div className={sidebarAutopilot || sidebarSupport ? "rd-sidebar-tops" : "rd-sidebar-tops-single"}>
              {sidebarAutopilot && <button className="rd-autopilot-row" type="button" aria-label="Autopilot" title={autopilotSummary ? `Autopilot · ${autopilotSummary.active} running` : "Autopilot"} aria-pressed={towerVisible && towerMode === "autopilot"}
                onClick={() => { setTowerMode("autopilot"); setTowerOpen(true); setAnalyticsTab(null); }}>
                <svg viewBox="0 0 26 26" aria-hidden="true"><rect x="1" y="1" width="24" height="24" rx="7" fill="var(--brand-green)" /><path d="M8 17.5 13 7l5 10.5-5-2.6z" fill="#fff" /></svg>
                <span>Autopilot<small>{autopilotSummary ? `${autopilotSummary.active} running` : "Flows on autopilot"}</small></span>
                {autopilotSummary && autopilotSummary.waiting_gate > 0 && <span className="rd-autopilot-badge" aria-label={`${autopilotSummary.waiting_gate} need you`}>{autopilotSummary.waiting_gate}</span>}
              </button>}
              {sidebarOracle && <button className="rd-oracle-row" type="button" aria-label="Oracle main chat" title={sidebarAutopilot || sidebarSupport ? "Oracle · all workspaces" : undefined} aria-pressed={towerVisible && towerMode === "oracle"}
                onClick={() => { setTowerMode("oracle"); setTowerOpen(true); setAnalyticsTab(null); }}>
                <img src={fullDuckMark} alt="" />
                <span>Oracle<small>All workspaces</small></span>
              </button>}
              {sidebarSupport && <button className="rd-oracle-row rd-support-row" type="button" aria-label="Support" title={`Support · how ${displayName} works`} aria-pressed={towerVisible && towerMode === "support"}
                onClick={() => { setTowerMode("support"); setTowerOpen(true); setAnalyticsTab(null); }}>
                <svg viewBox="0 0 26 26" aria-hidden="true"><rect x="1" y="1" width="24" height="24" rx="7" fill="var(--accent)" /><path d="M10 10.2a3 3 0 1 1 4.4 2.6c-.9.5-1.4 1.1-1.4 2.1v.6" fill="none" stroke="var(--accent-fg)" strokeWidth="2" strokeLinecap="round" /><circle cx="13" cy="19" r="1.3" fill="var(--accent-fg)" /></svg>
                <span>Support<small>How {displayName} works</small></span>
              </button>}
            </div>
            {sessions.length === 0 && folders.length === 0 ? (
              <p className="rd-panel-empty">
                No agents yet. Choose New → New session to start one.
              </p>
            ) : (
              <LiveAgentTree
                expansion={{ folders: folderExpansion, archives: archiveExpansion, scroll: sidebarScroll }}
                filterControls={sidebarFilters}
                sessions={sessions}
                active={(!towerOpen || sidebarOracle) && !sidePanels.collapsed.left}
                folders={folders}
                selectedKey={!towerOpen && selectedFolder === null ? selectedKey : null}
                contextKey={actionSession?.key}
                selectedFolder={towerOpen ? null : selectedFolder}
                onOpenFolder={has("overview") ? folder => { setTowerOpen(false); setFolderOpen(o => ({ n: o.n })); setSelectedFolder(folder); } : undefined}
                onFolderRenamed={(from, to) => setSelectedFolder(current => current === from ? to : current?.startsWith(from + "/") ? to + current.slice(from.length) : current)}
                onFolderDeleted={path => setSelectedFolder(current => current === path || current?.startsWith(path + "/") ? null : current)}
                onOpen={key => { setSelectedKey(key); setTerminalFocus(previous => ({ key, revision: previous.revision + 1 })); }}
                onOpenInbox={has("inbox") ? (key) => { setSelectedKey(key); setView("inbox"); } : undefined}
                onPin={toggleSessionPin}
                onFoldersChanged={refreshFolders}
                onSessionMoved={(key, group) =>
                  patchSession(key, { group: group || undefined })
                }
                onOpenGrid={folder => { setTowerOpen(false); setGridFolder(folder); }}
                onOpenFolderInbox={has("inbox") ? setInboxFolder : undefined}
                onNewSessionIn={(folder) => {
                  setLaunchGroup(folder);
                  setModal("launch");
                }}
                folderThemes={themeOverrides.folders}
                onOpenFolderAppearance={folder => { setTowerOpen(false); setAppearanceFolder(folder); setSelectedFolder(null); sidePanels.show("right"); }}
              />
            )}
            <AgentsResizeHandle agentsWidth={agentsWidth} />
          </section>

          <div className="rd-workspace-content" {...(towerVisible && sidebarOracle ? { inert: "" } : {})}>
          {selectedFolder !== null && <FolderView key={`${selectedFolder}:${folderOpen.n}`} folder={selectedFolder} initialTab={folderOpen.tab} onOpenSession={setSelectedKey} onGrid={() => setGridFolder(selectedFolder)} onMessage={has("inbox") ? () => setInboxFolder(selectedFolder) : undefined} onNewSession={() => { setLaunchGroup(selectedFolder); setModal("launch"); }} />}
          <section className="rd-terminal-pane" data-browser-session={selected?.key} style={selectedFolder !== null ? { display: "none" } : undefined}>
            <div className="rd-view-toggle">
              <BrowserPaneButton sessionKey={selected?.key} />
              <SessionNavigationButtons previous={navigation.previous} next={navigation.next} onBack={() => visitSession("back")} onForward={() => visitSession("forward")} />
              <SessionTab icon="Terminal" selected={view === "terminal"} onClick={() => setView("terminal")} />
              <SessionTab icon="Messages" selected={view === "messages"} onClick={() => setView("messages")} />
              {viewFeature.history && <SessionTab icon="Timeline" selected={view === "history"} onClick={() => { setCheckpointTarget(null); setView("history"); }} />}
              {viewFeature.inbox && <SessionTab icon="Inbox" count={selected ? inboxCounts[selected.key] : undefined} selected={view === "inbox"} onClick={() => setView("inbox")} />}
              {viewFeature.code && <SessionTab icon="Code explorer" selected={view === "code"} onClick={() => setView("code")} />}
              {viewFeature.artifacts && <SessionTab icon="Artifacts" selected={view === "artifacts"} onClick={() => { setArtifactTarget(null); setView("artifacts"); }} />}
              {viewFeature.prs && <SessionTab icon="PRs" selected={view === "prs"} onClick={() => setView("prs")} />}
              {viewFeature.flows && <SessionTab icon="Flows" selected={view === "flows"} onClick={() => setView("flows")} />}
              {selected && <FloatButton session={selected} />}
              <span id="rd-shell-toggle" />
            </div>
            {selected && (view === "terminal" || view === "messages") && (
              <MessagePinStrip pins={messagePins.pins} error={messagePins.error} onOpen={(pin) => {
                setPinTarget({ sessionKey: selected.key, pin, request: ++pinSequence.current });
                setView("messages");
              }} />
            )}
            {/* Messages view: structured HTML render of the latest reply, with
              select-to-annotate. */}
            {view === "messages" && selected && (
              <div className="rd-messages-wrap">
                <Messages key={selected.key} sessionKey={selected.key} sessionName={selected.label} session={selected} connected={selected.host && selected.host !== "local" ? !selected.hostOffline : connected} onOpenTerminal={() => setView("terminal")} active={!towerOpen && selectedFolder === null}
                  pins={messagePins.pins} pinPending={messagePins.pending || !!messagePins.error}
                  onTogglePin={messagePins.toggle}
                  target={pinTarget?.sessionKey === selected.key ? pinTarget : null}
                  onClearTarget={() => setPinTarget(null)} />
              </div>
            )}
            {view === "memory" && selected && <div className="rd-messages-wrap"><MemoryView key={`${selected.key}:${memoryTarget?.key === selected.key ? (memoryTarget.checkpoint ?? memoryTarget.revision) : ""}`} sessionKey={selected.key} name={selected.label} active={!towerOpen && selectedFolder === null}
              initialRevision={memoryTarget?.key === selected.key ? memoryTarget.revision : ""} initialCheckpoint={memoryTarget?.key === selected.key ? memoryTarget.checkpoint : undefined} onBack={memoryTarget?.key === selected.key ? () => setView("history") : undefined} /></div>}
            {view === "history" && selected && (
              <div className="rd-messages-wrap">
                <TimelineView key={selected.key} session={selected} active={!towerOpen && selectedFolder === null} checkpointTarget={checkpointTarget?.key === selected.key ? checkpointTarget.request : undefined} onArtifacts={() => setView("artifacts")} onMessages={() => setView("messages")}
                  onMemory={(key, revision) => { setMemoryTarget({ key, revision }); setView("memory"); }} onCheckpointMemory={(key, checkpoint) => { setMemoryTarget({ key, revision: "", checkpoint }); setView("memory"); }} />
              </div>
            )}
            {view === "inbox" && (
              <div className="rd-messages-wrap rd-inbox-wrap">
                {selected ? (
                  <LiveInboxView key={selected.key} session={selected} active={!towerOpen && selectedFolder === null} />
                ) : (
                  <p className="rd-panel-empty">Select a session to see its inbox.</p>
                )}
              </div>
            )}
            {(view === "code" || view === "artifacts") && (
              <div className="rd-messages-wrap rd-files-wrap">
                {selected ? <SessionFilesView key={`${selected.key}:${view}`} session={selected} mode={view} artifacts={has("artifacts")} browse={has("explorer")}
                  artifactId={artifactTarget?.key === selected.key ? artifactTarget.id : undefined}
                  onOpenArtifact={id => { setArtifactTarget({ key: selected.key, id }); setView("artifacts"); }} />
                  : <p className="rd-panel-empty">Select a session to see its {view === "code" ? "code" : "artifacts"}.</p>}
              </div>
            )}
            {view === "flows" && (
              <div className="rd-messages-wrap">
                {selected ? <FlowsView key={selected.key} project={agentsMdDir} sessionKey={selected.key} context={selected.key} workspace={selected.group} /> : <p className="rd-panel-empty">Select a session to see its flows.</p>}
              </div>
            )}
            {view === "prs" && (
              <div className="rd-messages-wrap rd-prs-wrap">
                {selected && review && <ReviewWorkspace key={`${review.repo}:${review.ref}`} repo={review.repo} target={review.ref} from={review.from} onBack={() => setReview(null)} />}
                {selected && !review && <PrList key={selected.key} scope={{ kind: "session", key: selected.key, name: selected.label }} active={!towerOpen && selectedFolder === null} onReview={openReview} />}
                {!selected && <p className="rd-panel-empty">Select a session to see its pull requests.</p>}
              </div>
            )}
            {/* Keep recent views warm. Older browser views reconnect on demand;
              their server-owned terminals continue running while evicted. */}
            {mountedTerminals.map((s) => (
              <div
                key={s.key}
                data-key={s.key}
                className="rd-terminal-slot"
                style={{
                  display:
                    selectedFolder === null && view === "terminal" && s.key === selectedKey
                      ? "flex"
                      : "none",
                }}
              >
                <Terminal sessionKey={s.key} folder={s.group} active={selectedFolder === null && view === "terminal" && s.key === selectedKey} focusRequest={terminalFocus.key === s.key ? terminalFocus.revision : 0} theme={themeFor(s)} />
                {!towerOpen && selectedFolder === null && view === "terminal" && s.key === selectedKey && <FloatingSessionShortcuts sessions={sessions} selected={s}
                  onOpen={key => { setSelectedKey(key); setTerminalFocus(previous => ({ key, revision: previous.revision + 1 })); }}
                  onToggle={toggleSessionPin} />}
              </div>
            ))}
            {view === "terminal" && selected && !selected.ptyOwned && !selected.worktreePath && (
              <div className="rd-panel-empty">
                This agent isn’t running in a terminal this app owns.
              </div>
            )}
            {selected && <SessionShell key={selected.key} session={selected} active={selectedFolder === null && view === "terminal" && !towerOpen} theme={themeFor(selected)} />}
            {view === "terminal" && !selected && (
              <div className="rd-panel-empty">
                Select an agent to see its terminal.
              </div>
            )}
          </section>

          <section className={`rd-context-pane${sidePanels.collapsed.right ? " rd-side-collapsed" : ""}`} style={selectedFolder !== null ? { display: "none" } : undefined}>
            <div className="rd-panel-head">
              <span>{appearanceFolder ? `${appearanceFolder} · Workspace` : selected ? selected.label : "Context"}</span>
              <PanelToggle side="right" collapsed={sidePanels.collapsed.right} onToggle={() => sidePanels.toggle("right")} />
            </div>
            {appearanceFolder ? <>
              <h2 className="rd-folder-colors-heading">{appearanceFolder.split("/").pop()}</h2>
              <TerminalAppearance key={`folder-${appearanceFolder}`} scope="folders" target={appearanceFolder} mode={mode} theme={themeOverrides.folders[appearanceFolder]} effectiveTheme={resolveTermTheme(themeOverrides, termTheme, mode, "", appearanceFolder)} onTheme={pick => setFolderTheme(appearanceFolder, pick)} overrideCount={sessions.filter(s => (s.group === appearanceFolder || s.group?.startsWith(appearanceFolder + "/")) && themeOverrides.sessions[s.key]).length} />
              <button className="rd-btn rd-btn-ghost" style={{ margin: "0 18px 18px" }} onClick={() => setAppearanceFolder(null)}>View session override →</button>
            </> : <ContextViews session={<>
              {selected && <LiveContextPanel key={`context-${selected.key}`} session={selected} onMemory={revision => { setMemoryTarget(revision ? { key: selected.key, revision } : null); setView("memory"); }} onCheckpointMemory={checkpoint => { setMemoryTarget({ key: selected.key, revision: "", checkpoint }); setView("memory"); }} onCheckpointTimeline={() => { setCheckpointTarget(n => ({ key: selected.key, request: (n?.request ?? 0) + 1 })); setView("history"); }} active={!towerOpen && selectedFolder === null && !sidePanels.collapsed.right} />}
              {selected && selected.ptyOwned && <SessionPanelSection key={`appearance-${selected.key}`} title="Terminal appearance" status={themeOverrides.sessions[selected.key] || "Workspace default"}>
                <TerminalAppearance scope="sessions" target={selected.key} mode={mode} theme={themeOverrides.sessions[selected.key]} effectiveTheme={themeFor(selected)} onTheme={pick => setSessionTheme(selected.key, pick)} />
              </SessionPanelSection>}
              {selected && <LiveSessionCard key={selected.key} session={selected} active={!towerOpen && selectedFolder === null && !sidePanels.collapsed.right}
                notesOpen={notesKey === selected.key} onCloseNotes={() => setNotesKey(null)} />}
            </>} connectors={has("connectors") ? <Connectors key={selected?.host ?? "local"} sessionKey={selected?.key} /> : null} />}

          </section>
          </div>
        </div>
      )}
      </div>
      </div>

      {has("checkpoints") && <CheckpointDialogHost />}
      {messageFolder !== null && has("inbox") && <MessageFolderModal key={messageFolder} folder={messageFolder} onClose={() => setMessageFolder(null)} />}
      {inboxFolder !== null && messageFolder === null && has("inbox") && (
        <Modal title={`${inboxFolder} · Interactions${desktop() ? " · This Mac" : ""}`} onClose={() => setInboxFolder(null)}>
          <InboxView key={inboxFolder} folder={inboxFolder} onMessageFolder={() => setMessageFolder(inboxFolder)} />
        </Modal>
      )}
      {modal === "launch" && (
        <LaunchModal
          group={launchGroup}
          folders={folders}
          onCreated={(key, group) => {
            setSelectedKey(key);
            window.dispatchEvent(new CustomEvent("reveal-sidebar-folder", { detail: group }));
            patchSession(key, { group: group || undefined });
            refreshFolders();
          }}
          onClose={() => {
            clearLaunchDraft();
            setModal(null);
            setLaunchGroup(undefined);
          }}
        />
      )}
      {modal === "agentsmd" && agentsMdDir && (
        <AgentsMdModal sessionKey={selected?.key} dir={agentsMdDir} onClose={() => setModal(null)} />
      )}
      {modal === "bugreport" && <BugReport session={bugSession} onClose={() => setModal(null)} />}
      {modal === "collaboration" && has("cross_computer_collaboration") && <CollaborationPanel onClose={() => setModal(null)} />}
      {modal === "backup" && has("backup") && <BackupModal onClose={() => setModal(null)} />}
      {modal === "appearance" && <AppearanceSettings {...appearance} onClose={() => setModal(null)} />}
      {modal === "checkpointing" && has("checkpoints") && <CheckpointSettingsModal onClose={() => setModal(null)}
        onOpenAgent={key => { setModal(null); setSelectedKey(key); setView("history"); }} />}
      {modal === "agentsetup" && has("harness_management") && <RuntimeSetupWizard onClose={() => setModal(null)} />}
      {modal === "featureflags" && <FeatureFlagsModal onClose={() => setModal(null)} />}
      {modal === "aimodels" && <AiModelsModal onClose={() => setModal(null)} />}
      {modal === "harnesses" && has("skill_kits") && (
        <SkillKitsPage
          sessionKey={selected?.key}
          onClose={() => setModal(null)}
          fallback={<HarnessesModal sessionKey={selected?.key} onClose={() => setModal(null)} />}
          onTeamCreated={teamCreated}
        />
      )}
      {actionAnchor && actionSession && <SessionActions key={actionSession.key + ":" + actionAnchor.x + ":" + actionAnchor.y} anchor={actionAnchor} session={actionSession}
        onClose={closeActions} onFork={setForkKey} onDelete={deleteSession}
        onRename={(key, name) => patchSession(key, { label: name })}
        onNotes={key => { setSelectedKey(key); setSelectedFolder(null); setNotesKey(key); if (sidePanels.collapsed.right) sidePanels.toggle("right"); window.dispatchEvent(new Event("show-session-notes")); }}
        folders={sidebarFolders(folders, sessions)}
        onMoveFolder={!actionSession.parentKey ? async group => {
          await api.setGroup(actionSession.key, group);
          patchSession(actionSession.key, { group: group || undefined });
          refreshFolders();
          if (group) window.dispatchEvent(new CustomEvent("reveal-sidebar-folder", { detail: group }));
          requestAnimationFrame(() => {
            if (actionAnchorRef.current && actionAnchorRef.current !== actionAnchor) return;
            document.querySelector<HTMLElement>(`.rd-row[data-session-key="${CSS.escape(actionSession.key)}"]`)?.focus({ preventScroll: true });
          });
        } : undefined}
        onUngroup={actionSession.group && !actionSession.parentKey ? async () => { await api.setGroup(actionSession.key, ""); patchSession(actionSession.key, { group: undefined }); refreshFolders(); } : undefined} />}
      {moveSession && <MoveRemoteModal session={moveSession} onClose={() => setMoveKey(null)} />}
      {forkSession && (
        <ForkModal session={forkSession} onClose={() => setForkKey(null)} />
      )}
      {modal === "team" && has("skill_kits") && (
        <NewTeamModal
          sessionKey={selected?.key}
          existing={folders}
          onClose={() => setModal(null)}
          onOpenKits={() => setModal("harnesses")}
          onCreated={teamCreated}
        />
      )}
      {modal === "folder" && (
        <NewFolderModal
          existing={folders}
          onClose={() => setModal(null)}
          onCreated={() => {
            refreshFolders();
            setModal(null);
          }}
        />
      )}
    </div>
  );
}

function EditionDashboard() {
  const toast = useToast();
  const unavailable = useCallback((message: string) =>
    toast(`Feature list unavailable (${message}). Showing core features until it loads.`, "err"), [toast]);
  return <EditionProvider onError={unavailable}>{desktop()?.floatingSession ? <FloatingAgentApp sessionKey={desktop()!.floatingSession!} /> : <Dashboard />}</EditionProvider>;
}

export function App() {
  return (
    <ToastProvider>
      <EditionDashboard />
    </ToastProvider>
  );
}
