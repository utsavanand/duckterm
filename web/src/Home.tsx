import { IdleStopResume } from "./IdleStopControls";
import { createContext, PointerEvent as ReactPointerEvent, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnalyticsTab, fillDays, groupTokens, loadAnalytics, sumValues, TokenAnalytics, windowStart } from "./analyticsData";
import { api, DiffFile, PrRow, PulseEvent, RelayNote, ReviewDiff } from "./api";
import { AutopilotSummary } from "./autopilotApi";
import { useEdition } from "./edition";
import { adjust, appended, Box, boxOf, COLUMNS, homeDefaults, inReadingOrder, MIN_ROW, ROWS } from "./homeGrid";
import { HomeChat } from "./HomeChat";
import { dollars, money } from "./pricing";
import { oracleWidgets } from "./OracleWidgets";
import { PrHistory } from "./PrHistory";
import { NoteCard } from "./RelayNotes";
import { ApproveDialog } from "./review/ApproveDialog";
import { ReviewWorkspace } from "./review/ReviewWorkspace";
import { useRelay } from "./relay";
import { ago, compact, TowerAgent, teams } from "./tower";
import { SessionState } from "./types";
import { Layout, requestLayout, WidgetContent, WidgetInstance, WidgetType } from "./Widgets";
import { WidgetStreams } from "./widgetStreams";
import "./oracleWidgets.css";
import "./home.css";

type Relay = ReturnType<typeof useRelay>;
// Autopilot is null where the edition has no Autopilot page to open, and then
// Home leaves its tile out.
type Autopilot = { summary: AutopilotSummary | null; open: () => void } | null;
type Actions = { active: boolean; agents: TowerAgent[]; relay: Relay | null; now: number; autopilot: Autopilot; onTeams: () => void; onOpenTerminal: (key: string) => void; onAnalytics: (tab: AnalyticsTab) => void; onReview: (row: PrRow) => void; onHistory: () => void };
const HomeActions = createContext<Actions>({ active: true, agents: [], relay: null, now: 0, autopilot: null, onTeams: () => undefined, onOpenTerminal: () => undefined, onAnalytics: () => undefined, onReview: () => undefined, onHistory: () => undefined });
const CATALOG_GROUPS = ["Navigate", "Core", "Pulse", "Teams", "Create"];
const CATALOG: Record<string, { group: string; description: string }> = {
  teams: { group: "Navigate", description: "Your sessions and folders. Opens the current dashboard." },
  autopilot: { group: "Navigate", description: "Your software factory. Opens the factory view." },
  chat: { group: "Core", description: "Ask about anything your teams or factory are doing." },
  prs: { group: "Pulse", description: "Open pull requests with a risk level, GitHub and app review links, and Merge for safe ones." },
  spend: { group: "Pulse", description: "Today, the last 7 days, and the split between Teams and Autopilot." },
  "needs-you": { group: "Pulse", description: "Approvals and questions waiting on you." },
  pulse: { group: "Pulse", description: "What your teams merged, released and made in the last 7 days." },
  usage: { group: "Pulse", description: "Tokens over the last 7 days, by harness." },
  agents: { group: "Teams", description: "Every session by state, across teams." },
  mail: { group: "Teams", description: "Messages agents sent each other in the last day." },
  backup: { group: "Teams", description: "When the last backup finished." },
  remote: { group: "Teams", description: "Sessions running on the remote workspace." },
  shortcuts: { group: "Create", description: "Buttons that do one thing: checkpoint everything, run the gate, ship a release. Examples for now." },
};
// Shown so the owner can see where it is going; nothing here works yet.
const CREATE_SOON = [
  ["New view", "Describe a page; the app builds it and adds it next to Teams and Autopilot."],
  ["New widget", "Describe what to watch; the app builds the widget for this page."],
  ["New shortcut", "A button that runs something: a release, a checkpoint, a prompt to a session."],
];
// Widgets whose header carries no title: the tile itself names the destination.
const NAV = new Set(["teams", "autopilot"]);
// One request per top-level folder, each running git across its sessions: poll gently.
const PR_POLL_MS = 5 * 60_000;

// The page DuckTerm opens on (docs/feature-flags.md, `home`): one chat over
// everything, the ways into Teams and Autopilot, and fleet widgets on a
// 12-column grid. Oracle's chat and Needs you fold in here.
export function Home({ active = true, agents, now, autopilot = null, onTeams, onOpenTerminal, onAnalytics }: {
  active?: boolean; agents: TowerAgent[]; now: number; autopilot?: Autopilot; onTeams: () => void; onOpenTerminal: (key: string) => void; onAnalytics: (tab: AnalyticsTab) => void;
}) {
  const { has } = useEdition();
  const oracle = has("oracle"), remote = oracle && has("remote_workspaces"), prs = has("pr_review");
  const relay = useRelay(oracle);
  const [source] = useState(() => new WidgetStreams());
  const analytics = useRef(onAnalytics); analytics.current = onAnalytics;
  const factory = autopilot !== null;
  const registry = useMemo(() => homeWidgets({ oracle, remote, prs, autopilot: factory, onAnalytics: tab => analytics.current(tab) }), [oracle, remote, prs, factory]);
  useEffect(() => { source.emit("sessions", { status: "ready", value: agents }); }, [source, agents]);
  useEffect(() => {
    source.emit("needs-you", relay.loaded ? { status: "ready", value: { notes: relay.notes.filter(n => n.status === "open" && n.urgency !== "offer").sort((a, b) => a.created_at - b.created_at), now } } : { status: "loading" });
  }, [source, relay.notes, relay.loaded, now]);
  const [review, setReview] = useState<{ repo: string; ref: string; from?: string } | null>(null);
  const [history, setHistory] = useState(false);
  const onHistory = useCallback(() => setHistory(true), []);
  const onReview = useCallback((row: PrRow) => setReview({ repo: row.repo, ref: row.pr ? String(row.pr.number) : row.branch, from: row.session?.name }), []);
  const actions = useMemo(() => ({ active: active && !review && !history, agents, relay: oracle ? relay : null, now, autopilot, onTeams, onOpenTerminal, onAnalytics: (tab: AnalyticsTab) => analytics.current(tab), onReview, onHistory }), [active, review, history, agents, oracle, relay, now, autopilot, onTeams, onOpenTerminal, onReview, onHistory]);
  // The grid stays mounted under a review so its data is there on the way back.
  return <HomeActions.Provider value={actions}>
    {review && <div className="rd-home-review"><ReviewWorkspace key={`${review.repo}:${review.ref}`} repo={review.repo} target={review.ref} from={review.from} onBack={() => setReview(null)} /></div>}
    {history && !review && <div className="rd-home-review"><PrHistory onBack={() => setHistory(false)} /></div>}
    <div className="rd-home" hidden={!!review || history}><HomeGrid registry={registry} source={source} /></div>
  </HomeActions.Provider>;
}

function homeWidgets({ oracle, remote, prs, autopilot, onAnalytics }: { oracle: boolean; remote: boolean; prs: boolean; autopilot: boolean; onAnalytics: (tab: AnalyticsTab) => void }): WidgetType[] {
  // Home's own Needs you and Usage replace the tower's tiles of the same name.
  const fleet = oracleWidgets(onAnalytics, { oracle, remote })
    .filter(widget => !["tokens", "folder-tasks", ...(oracle ? ["needs-you"] : [])].includes(widget.type))
    .map(widget => ({ ...widget, slots: ["home" as const] }));
  return [
    { type: "teams", title: "Teams", slots: ["home"], streams: ["sessions"], render: ({ streams }) => <TeamsTile agents={streams.sessions.status === "ready" ? streams.sessions.value as TowerAgent[] : []} /> },
    ...(autopilot ? [{ type: "autopilot", title: "Autopilot", slots: ["home" as const], streams: [], render: AutopilotTile }] : []),
    ...(oracle ? [
      { type: "chat", title: "Ask about your work", slots: ["home" as const], streams: [], render: ChatWidget },
      { type: "needs-you", title: "Needs you", slots: ["home" as const], streams: [], render: NeedsYouList },
      { type: "pulse", title: "Pulse · 7 days", slots: ["home" as const], streams: [], render: PulseWidget },
    ] : []),
    ...(prs ? [{ type: "prs", title: "Pull requests", slots: ["home" as const], streams: [], render: PrsWidget }] : []),
    { type: "spend", title: "Spend", slots: ["home"], streams: [], render: SpendWidget },
    { type: "usage", title: "Usage · 7 days", slots: ["home"], streams: [], render: UsageWidget },
    { type: "shortcuts", title: "Shortcuts", slots: ["home"], streams: [], render: ShortcutsWidget },
    ...fleet,
  ];
}

function TeamsTile({ agents }: { agents: TowerAgent[] }) {
  const { onTeams } = useContext(HomeActions);
  const count = (state: string) => agents.filter(a => a.shownState === state).length;
  const folders = teams(agents).filter(team => team.name !== "No folder").length;
  return <button className="rd-home-nav" onClick={onTeams}>
    <span className="rd-home-nav-title">Teams</span>
    <span className="rd-home-nav-sub">{folders} {folders === 1 ? "folder" : "folders"} · {agents.length} {agents.length === 1 ? "session" : "sessions"}</span>
    <span className="rd-home-chips">
      <span className={`rd-home-chip${count("waiting") ? " wait" : ""}`}>{count("waiting")} need you</span>
      <span className="rd-home-chip busy">{count("busy")} working</span>
      <span className="rd-home-chip">{count("idle")} idle</span>
    </span>
  </button>;
}

// The fleet in one line, counted like the Teams tile.
function Summary() {
  const { agents } = useContext(HomeActions);
  const folders = teams(agents).filter(team => team.name !== "No folder").length;
  const waiting = agents.filter(a => a.shownState === "waiting").length, busy = agents.filter(a => a.shownState === "busy").length;
  return <p className="rd-home-summary">
    {agents.length} {agents.length === 1 ? "session" : "sessions"} in {folders} {folders === 1 ? "folder" : "folders"}
    {" · "}<span className={waiting ? "wait" : undefined}>{waiting} need you</span>{" · "}{busy} working
  </p>;
}

function AutopilotTile() {
  const autopilot = useContext(HomeActions).autopilot!;
  // Waiting at a gate is the only count that asks the owner to act, so it leads.
  // A failed summary shows no counts rather than zeros.
  const s = autopilot.summary;
  return <button className="rd-home-nav" onClick={autopilot.open}>
    <span className="rd-home-nav-title">Autopilot</span>
    {/* One line, so four chips fit the tile's default two rows. */}
    <span className="rd-home-nav-sub">Skill-kit flows running unattended</span>
    {s && <span className="rd-home-chips">
      <span className={`rd-home-chip${s.waiting_gate ? " wait" : ""}`}>{s.waiting_gate} need you</span>
      <span className="rd-home-chip busy">{s.active} running</span>
      <span className="rd-home-chip">{s.done_today} done today</span>
      <span className={`rd-home-chip${s.failed_today ? " bad" : ""}`}>{s.failed_today} failed</span>
    </span>}
  </button>;
}

const LIVE = new Set<SessionState>(["idle", "busy", "waiting", "unknown"]);

function ChatWidget() {
  const { active, agents, onOpenTerminal } = useContext(HomeActions);
  // Only sessions that can still answer: a message to an ended session would
  // wait under the question forever.
  const sessions = useMemo(() => agents.filter(a => LIVE.has(a.shownState))
    .map(a => ({ key: a.key, name: a.label, folder: a.group, state: a.shownState })), [agents]);
  return <HomeChat active={active} sessions={sessions} onOpenTerminal={onOpenTerminal} />;
}

// One-click Approve only for a short, printable ASCII command with no
// chaining, redirection or substitution: no control, zero-width or bidi
// characters can reorder how it reads. The row shows it unclamped.
const PLAIN_COMMAND = /^[\x20-\x7e]{1,60}$/;
const plainCommand = (detail: string) => PLAIN_COMMAND.test(detail) && !/[;&|$`<>\\]/.test(detail);

// What one click on a row can answer. Menus (choice notes) are only answered
// in the agent's terminal, so they get no answer buttons here.
function quickAnswers(note: RelayNote): { label: string; value: string }[] {
  if (note.kind === "approval") return plainCommand(note.detail ?? "") ? [{ label: "Approve", value: "approve" }, { label: "Deny", value: "deny" }] : [];
  if (note.kind === "question") return (note.options ?? []).map(option => ({ label: option, value: option }));
  return [];
}

function needText(note: RelayNote): string {
  if (note.kind === "approval") return `Wants to run ${note.detail || note.tool || "a tool"}`;
  return note.questions?.[0]?.question ?? note.question ?? note.kind;
}

// Agents' questions to the owner, oldest first. The agent's first two answers
// are buttons on the row; the row itself opens the question with every option.
function NeedsYouList() {
  const { relay, now, onOpenTerminal } = useContext(HomeActions);
  const [opened, setOpened] = useState<string | null>(null), [busy, setBusy] = useState(""), [error, setError] = useState("");
  if (!relay?.loaded) return <div className="rd-widget-unavailable" role="status">Loading…</div>;
  const notes = relay.notes.filter(n => n.status === "open" && n.urgency !== "offer").sort((a, b) => a.created_at - b.created_at);
  const dialogNote = relay.notes.find(n => n.id === opened);
  async function answer(note: RelayNote, value: string) {
    setBusy(note.id); setError("");
    try { await api.relayAnswer(note.id, value); }
    catch (e) { setError(`${note.name}: ${(e as Error).message}`); }
    finally { setBusy(""); relay?.refresh(); }
  }
  return <>
    {error && <p className="rd-oracle-error" role="alert">{error}</p>}
    {!notes.length ? <p className="rd-home-empty">Nothing needs you.</p> : <ul className="rd-home-rows rd-home-needs">{notes.map(note => {
      const quick = quickAnswers(note);
      return <li key={note.id}>
        <span className="rd-home-dot wait" aria-hidden="true" />
        <button className="rd-home-need-text" onClick={() => setOpened(note.id)}>
          <span><b>{note.name}</b> <small>{note.folder ? `${note.folder.split("/")[0]} · ` : ""}{ago(now - note.created_at)} ago</small></span>
          <span className={`rd-home-need-q${note.kind === "approval" ? " cmd" : ""}`} title={needText(note)}>{needText(note)}</span>
        </button>
        <span className="rd-home-need-acts">
          {quick.slice(0, 2).map((q, i) => <button key={q.value} className={`rd-home-mini${i === 0 ? " go" : ""}`} title={q.label} disabled={busy === note.id} onClick={() => void answer(note, q.value)}>{q.label.length > 40 ? `${q.label.slice(0, 39)}…` : q.label}</button>)}
          {quick.length > 2 && <button className="rd-home-mini" onClick={() => setOpened(note.id)}>+{quick.length - 2} more</button>}
          {note.kind === "approval" && !quick.length && <button className="rd-home-mini" onClick={() => setOpened(note.id)}>Review</button>}
          <button className="rd-home-mini" onClick={() => onOpenTerminal(note.session_key)}>Terminal</button>
        </span>
      </li>;
    })}</ul>}
    {dialogNote && <NeedDialog note={dialogNote} rules={relay.rules} onChange={relay.refresh} onClose={() => setOpened(null)}
      onOpenTerminal={key => { setOpened(null); onOpenTerminal(key); }} />}
  </>;
}

// The full question with every option and a reply box. It stays open after an
// answer so the owner sees what was sent; NoteCard shows the closed state.
function NeedDialog({ note, rules, onChange, onClose, onOpenTerminal }: {
  note: RelayNote; rules: Relay["rules"]; onChange: () => void; onClose: () => void; onOpenTerminal: (key: string) => void;
}) {
  useEffect(() => {
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [onClose]);
  return createPortal(<div className="rd-home-backdrop" onClick={onClose}>
    <div className="rd-home-dialog" role="dialog" aria-modal="true" aria-label={`${note.name} needs you`} onClick={event => event.stopPropagation()}>
      <NoteCard note={note} rules={rules} onChange={onChange} onOpenTerminal={onOpenTerminal} />
      <div className="rd-home-dialog-foot"><button className="rd-btn rd-btn-ghost rd-btn-sm" onClick={onClose}>Close</button></div>
    </div>
  </div>, document.body);
}

const AGENT_NAMES: Record<string, string> = { "claude-code": "Claude Code", codex: "Codex" };
const AGENT_COLORS = ["var(--brand-green)", "var(--busy)", "var(--wait)"];

// Spend and Usage read the same slow week of tokens. They share one request,
// so they can't disagree (one loaded, the other "Load failed"). Usage mounts
// only after the saved layout loads, so a result is kept for a minute; a
// failure is not kept, so the next mount tries again.
const WEEK_KEPT_MS = 60_000;
let week: { load: Promise<TokenAnalytics>; at: number } | null = null;
function loadWeekOfTokens() {
  if (!week || Date.now() - week.at > WEEK_KEPT_MS) {
    const load = loadAnalytics<TokenAnalytics>("tokens", new URLSearchParams({ days: "7" }), new AbortController().signal);
    const entry = { load, at: Date.now() };
    load.catch(() => { if (week === entry) week = null; });
    week = entry;
  }
  return week.load;
}

function useWeekOfTokens() {
  const [data, setData] = useState<TokenAnalytics | null>(null), [error, setError] = useState("");
  useEffect(() => {
    let stale = false;
    loadWeekOfTokens().then(d => { if (!stale) setData(d); }, (e: Error) => { if (!stale) setError(e.message); });
    return () => { stale = true; };
  }, []);
  return { data, error };
}

function weekDays(data: TokenAnalytics): string[] {
  return fillDays([], windowStart("7", data.today, data.earliest_day ?? data.today), data.today, 0).map(row => row.label);
}

function Sparkline({ values }: { values: number[] }) {
  const peak = Math.max(1e-9, ...values);
  const points = values.map((v, i) => `${values.length > 1 ? (i / (values.length - 1)) * 140 : 70},${44 - (v / peak) * 40}`).join(" ");
  return <svg className="rd-home-spark" viewBox="0 0 140 46" preserveAspectRatio="none" aria-hidden="true"><polyline points={points} /></svg>;
}

function Split({ parts, format }: { parts: { name: string; value: number }[]; format: (n: number) => string }) {
  const total = parts.reduce((n, p) => n + p.value, 0);
  return <>
    <span className="rd-home-split" aria-hidden="true">{parts.map((p, i) => <i key={p.name} style={{ width: `${(p.value / Math.max(1e-9, total)) * 100}%`, background: AGENT_COLORS[i % AGENT_COLORS.length] }} />)}</span>
    <span className="rd-home-legend">{parts.map((p, i) => <span key={p.name}><i style={{ background: AGENT_COLORS[i % AGENT_COLORS.length] }} />{p.name} <b>{format(p.value)}</b></span>)}</span>
  </>;
}

function UsageWidget() {
  const { onAnalytics } = useContext(HomeActions);
  const { data, error } = useWeekOfTokens();
  if (error) return <div className="rd-widget-unavailable"><strong>Unavailable</strong><p>{error}</p></div>;
  if (!data) return <div className="rd-widget-unavailable" role="status">Loading…</div>;
  const byDay = new Map(groupTokens(data.rows, "day").map(row => [row.label, sumValues(row)]));
  const days = weekDays(data).map(day => byDay.get(day) ?? 0);
  const agents = groupTokens(data.rows, "agent").map(row => ({ name: AGENT_NAMES[row.label] ?? row.label, value: sumValues(row) }));
  return <button className="rd-home-usage" onClick={() => onAnalytics("tokens")} aria-label="Open token analytics">
    <span className="rd-home-kpi">{compact(days.reduce((n, v) => n + v, 0))}<small>tokens</small></span>
    <Sparkline values={days} />
    <Split parts={agents} format={compact} />
    <span className="rd-home-legend">Today <b>{compact(days.at(-1) ?? 0)}</b></span>
  </button>;
}

// Dollars at API list prices (pricing.ts), split the way the work is run:
// Teams today, Autopilot once the factory reports its own usage.
function SpendWidget() {
  const { onAnalytics } = useContext(HomeActions);
  const { data, error } = useWeekOfTokens();
  if (error) return <div className="rd-widget-unavailable"><strong>Unavailable</strong><p>{error}</p></div>;
  if (!data) return <div className="rd-widget-unavailable" role="status">Loading…</div>;
  const byDay = new Map<string, number>(), byAgent = new Map<string, number>();
  for (const row of data.rows) {
    const cost = dollars(row);
    byDay.set(row.day, (byDay.get(row.day) ?? 0) + cost);
    const agent = AGENT_NAMES[row.agent] ?? row.agent;
    byAgent.set(agent, (byAgent.get(agent) ?? 0) + cost);
  }
  const days = weekDays(data).map(day => byDay.get(day) ?? 0), week = days.reduce((n, v) => n + v, 0);
  return <button className="rd-home-usage" onClick={() => onAnalytics("tokens")} aria-label="Open spend analytics"
    title={`${[...byAgent].map(([name, value]) => `${name} ${money(value)}`).join(" · ")} over 7 days. Estimated at API list prices per token, including for subscription use; Codex models use GPT-5 rates.`}>
    <span className="rd-home-kpi">{money(days.at(-1) ?? 0)}<small>today</small></span>
    <Sparkline values={days} />
    <Split parts={[{ name: "Teams", value: week }, { name: "Autopilot", value: 0 }]} format={money} />
    <span className="rd-home-legend">7 days <b>{money(week)}</b></span>
    <ul className="rd-home-days">{weekDays(data).map((day, i) => <li key={day}>
      <span>{new Date(`${day}T12:00:00`).toLocaleDateString("en-US", { weekday: "short" })}</span>
      <i style={{ width: `${(days[i] / Math.max(1e-9, ...days)) * 100}%` }} />
      <b>{money(days[i])}</b>
    </li>)}</ul>
  </button>;
}

function ShortcutsWidget() {
  return <div className="rd-home-shortcuts">
    {["Checkpoint all sessions", "Run the gate on main", "Ship the next release"].map(name => <button key={name} disabled>{name}</button>)}
    <p className="rd-home-empty">Examples. Coming soon: ask the app to make a shortcut and it appears here.</p>
  </div>;
}

type Risk = { level: "safe" | "medium" | "high"; why: string };
type Counts = ReviewDiff["counts"] & { reason: string; unsure: number; head: string };
// Diff buckets per PR head, kept across remounts: a review diff runs git and
// the buckets only change when the head does.
const riskCache = new Map<string, Counts>();
const riskKey = (row: PrRow) => `${row.repo}\n${row.pr?.number}\n${row.pr?.head_sha}`;

// Skim was built for review triage, and an author can steer files into it:
// lockfiles, requirements.txt, strings-only source, any agent's instructions
// (AGENTS.override.md, CLAUDE.local.md, kit agents/*.md). Safe trusts only
// root README/RETRO/TODO/CHANGELOG, docs/ (not terminology, which agents
// follow), images and version bumps.
const SAFE_DOC = /^((README|RETRO|TODO|CHANGELOG)\.md|docs\/[^.][^/]*(\/[^.][^/]*)*\.(md|rst))$/i;
export function safeFile(file: Pick<DiffFile, "path" | "bucket" | "rules">): boolean {
  if (file.bucket !== "skim") return false;
  return file.rules.some(rule => rule.id === "version-bump"
    || (rule.id === "docs" && SAFE_DOC.test(file.path) && !/terminology/i.test(file.path))
    || (rule.id === "binary" && /\.(png|jpe?g|gif|webp|ico|icns)$/i.test(file.path)));
}

/** Safe means nothing for a human to read: CI green, no conflict, and every
 *  changed file a doc, image or version bump (see safeFile). */
export function prRisk(row: PrRow, counts: Counts | undefined): Risk | null {
  if (row.conflict) return { level: "high", why: "merge conflict" };
  if (row.checks?.failed) return { level: "high", why: `CI failed (${row.checks.failed})` };
  if (!counts) return null;
  if (counts.high) return { level: "high", why: counts.reason || `${counts.high} high-risk ${counts.high === 1 ? "file" : "files"}` };
  if (!row.checks?.total) return { level: "medium", why: "no CI results" };
  if (row.checks.pending) return { level: "medium", why: "CI running" };
  if (counts.read) return { level: "medium", why: `${counts.read} ${counts.read === 1 ? "file" : "files"} to read` };
  if (counts.unsure) return { level: "medium", why: `${counts.unsure} ${counts.unsure === 1 ? "file" : "files"} to check` };
  return { level: "safe", why: "CI passing · only docs, images or version bumps" };
}
const RISK_LABEL = { safe: "Safe", medium: "Medium", high: "High" };

// Needs attention is what the author must fix before anyone reviews: the
// server's needs_you is true for every open PR, so it can't tell these apart.
const BLOCKED = ["conflict", "ci_failing", "changes_requested"];
// Commits the PR doesn't have yet, said only when nothing worse is wrong.
const unpushed = (r: PrRow) => !BLOCKED.includes(r.status) && r.unpushed_commits > 0
  ? `${r.unpushed_commits} ${r.unpushed_commits === 1 ? "commit" : "commits"} not pushed` : null;

// Merged pull requests stay listed for a day, so the owner sees what landed
// and, once a release contains it, which one. Pulse also lists merges, but
// the owner asked for them here too (2026-11-28).
const MERGED_SHOWN_MS = 24 * 3600_000;

export function prGroups(rows: PrRow[], now: number): [string, PrRow[]][] {
  const attention = (r: PrRow) => BLOCKED.includes(r.status) || r.unpushed_commits > 0;
  const open = rows.filter(r => r.pr?.state === "open");
  const merged = rows.filter(r => r.pr?.state === "merged" && now - Date.parse(r.pr.merged_at ?? "") < MERGED_SHOWN_MS)
    .sort((a, b) => Date.parse(b.pr?.merged_at ?? "") - Date.parse(a.pr?.merged_at ?? ""));
  const groups: [string, PrRow[]][] = [["Needs attention", open.filter(attention)], ["Open", open.filter(r => !attention(r))], ["Merged", merged]];
  return groups.filter(([, list]) => list.length > 0);
}

// Pull requests across every top-level folder, in prGroups' groups.
function PrsWidget() {
  const { agents, now, onReview, onHistory } = useContext(HomeActions);
  const folders = useMemo(() => [...new Set(agents.map(a => a.group?.split("/")[0]).filter((f): f is string => !!f))].sort(), [agents]);
  const key = folders.join("\n");
  const [rows, setRows] = useState<PrRow[] | null>(null), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [, setRisks] = useState(0), [approving, setApproving] = useState<PrRow | null>(null), [reload, setReload] = useState(0);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      const results = await Promise.allSettled(key.split("\n").filter(Boolean).map(folder => api.folderPrs(folder)));
      if (stopped) return;
      const seen = new Set<string>(), merged: PrRow[] = [], problems: string[] = [];
      for (const result of results) if (result.status === "fulfilled") {
        for (const row of result.value.rows) {
          const id = `${row.repo}\n${row.branch}`;
          if (!seen.has(id)) { seen.add(id); merged.push(row); }
        }
        for (const repo of result.value.repos) if (repo.error) problems.push(`${repo.name}: ${repo.error}`);
      }
      // Without GitHub there are branches but no PRs; say why rather than "none".
      setNotice(problems[0] ?? "");
      const failed = results.find((r): r is PromiseRejectedResult => r.status === "rejected");
      setError(failed && !merged.length ? (failed.reason as Error).message : "");
      const listed = merged.filter(r => r.pr && r.pr.state !== "closed").sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
      setRows(listed);
      // One diff at a time: each runs git on the owner's machine.
      for (const row of listed.filter(r => r.pr?.state === "open")) {
        if (stopped || !row.pr || riskCache.has(riskKey(row))) continue;
        try {
          const diff = await api.reviewDiff(row.repo, String(row.pr.number), { whitespace: false });
          const high = diff.files.find(f => f.bucket === "high");
          riskCache.set(riskKey(row), { ...diff.counts, unsure: diff.files.filter(f => f.bucket === "skim" && !safeFile(f)).length, head: diff.head_sha, reason: high ? `${high.path.split("/").pop()}: ${high.rules.find(rule => rule.bucket === "high")?.reason ?? "high risk"}` : "" });
          if (!stopped) setRisks(n => n + 1);
        } catch { /* The row keeps "checking"; Review shows the error. */ }
      }
      if (!stopped) timer = setTimeout(() => void load(), PR_POLL_MS);
    };
    void load();
    return () => { stopped = true; clearTimeout(timer); };
  }, [key, reload]);
  if (error) return <div className="rd-widget-unavailable"><strong>Unavailable</strong><p>{error}</p></div>;
  if (!folders.length) return <p className="rd-home-empty">No sessions in folders yet.</p>;
  if (!rows) return <div className="rd-widget-unavailable" role="status">Loading…</div>;
  const groups = prGroups(rows, now);
  // This list starts from what sessions pushed; the history page has every PR.
  const all = <button className="rd-home-link rd-home-pr-history" onClick={onHistory}>All pull requests and releases →</button>;
  if (!groups.length) return <><p className="rd-home-empty">{notice || "No open pull requests."}</p>{all}</>;
  return <>
    {all}
    {groups.map(([name, list]) => <section key={name} className="rd-home-pr-group" aria-label={name}>
    <h3>{name} <span>{list.length}</span></h3>
    <ul className="rd-home-rows rd-home-prs">{list.map(row => {
      if (row.pr?.state === "merged") return <li key={`${row.repo}\n${row.branch}`}>
        <span className="rd-home-pr">
          <span className="rd-home-pr-top"><span className="rd-home-pr-title" title={row.pr.title}>{row.pr.title}</span></span>
          <small>{[`#${row.pr.number}`, row.label, row.repo_name].join(" · ")}</small>
          <span className="rd-home-pr-acts"><a href={row.pr.url} target="_blank" rel="noreferrer">GitHub</a></span>
        </span>
      </li>;
      const risk = row.pr ? prRisk(row, riskCache.get(riskKey(row))) : null;
      return <li key={`${row.repo}\n${row.branch}`}>
        <span className="rd-home-pr">
          <span className="rd-home-pr-top">
            {risk ? <span className={`rd-home-risk ${risk.level}`} title={risk.why}>{RISK_LABEL[risk.level]}</span>
              : row.pr && <span className="rd-home-risk" title="Reading the diff">Checking</span>}
            <span className="rd-home-pr-title" title={row.pr?.title ?? row.branch}>{row.pr?.title ?? row.branch}</span>
          </span>
          <small>{[row.pr && `#${row.pr.number}`, unpushed(row) ?? (row.needs_you ? row.label : risk?.why ?? row.label), row.repo_name].filter(Boolean).join(" · ")}</small>
          <span className="rd-home-pr-acts">
            {row.pr && <a href={row.pr.url} target="_blank" rel="noreferrer">GitHub</a>}
            <button className="rd-home-mini" onClick={() => onReview(row)}>Review</button>
            {risk?.level === "safe" && row.pr && <button className="rd-home-mini go" onClick={() => setApproving(row)}>Merge</button>}
          </span>
        </span>
      </li>;
    })}</ul></section>)}
    {/* Merge is the Touch ID approval: it confirms, then hands the PR to the release session. */}
    {approving?.pr && <ApproveDialog repo={approving.repo} target={String(approving.pr.number)} prNumber={approving.pr.number}
      ratedHead={riskCache.get(riskKey(approving))?.head}
      onClose={() => setApproving(null)} onApproved={() => setReload(n => n + 1)} />}
  </>;
}

const PULSE_POLL_MS = 30_000;
const PULSE_KIND = { pr: "Merged", release: "Release", artifact: "Made", needs: "", idle_stop: "Stopped" };

// The Fleet monitor's Pulse feed (served to Home as /home/pulse), minus its
// needs-you items: Home has its own Needs you widget.
function PulseWidget() {
  const { now, onOpenTerminal } = useContext(HomeActions);
  const [events, setEvents] = useState<PulseEvent[] | null>(null), [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    const load = () => api.homePulse().then(r => r.events.filter(e => e.kind !== "needs"))
      .then(shown => { if (live) { setEvents(shown); setError(""); } }, (e: Error) => { if (live) setError(e.message); });
    void load();
    const timer = setInterval(load, PULSE_POLL_MS);
    return () => { live = false; clearInterval(timer); };
  }, []);
  if (error && !events) return <div className="rd-widget-unavailable"><strong>Unavailable</strong><p>{error}</p></div>;
  if (!events) return <div className="rd-widget-unavailable" role="status">Loading…</div>;
  if (!events.length) return <p className="rd-home-empty">Nothing merged, released or made in the last 7 days.</p>;
  return <ol className="rd-home-rows rd-home-pulse">{events.map((e, i) => {
    const who = e.session_key ? <button className="rd-home-row-link" title={`Open ${e.name}'s terminal`} onClick={() => onOpenTerminal(e.session_key!)}>{e.name}</button> : <span>{e.name ?? e.repo}</span>;
    return <li key={`${e.kind}-${e.at}-${i}`} className={e.kind}>
      <span className="rd-home-pulse-kind">{PULSE_KIND[e.kind]}</span>
      <span className="rd-home-pulse-what">
        <span className="rd-home-pulse-title" title={e.title}>{e.kind === "release" ? `${e.repo} ${e.title}` : e.kind === "artifact" && (e.count ?? 1) > 1 ? `${e.count} artifacts` : e.title}</span>
        <small>{e.kind === "release" ? e.detail || "Tagged" : <>{who}{e.kind === "pr" && e.repo && e.name ? ` · ${e.repo}` : null}</>}</small>
        {e.kind === "idle_stop" && <IdleStopResume event={e} onResumed={onOpenTerminal} />}
      </span>
      <span className="rd-home-pulse-age">{ago(now - e.at)}</span>
    </li>;
  })}</ol>;
}

// origin is the layout when the drag began, so passing over a widget and back leaves it in place.
type Drag = { id: string; mode: "move" | "resize"; x: number; y: number; start: Box; origin: WidgetInstance[]; cell: { w: number; h: number }; rowEdges: number[] };

function HomeGrid({ registry, source }: { registry: WidgetType[]; source: WidgetStreams }) {
  const defaults = useMemo(() => homeDefaults().filter(item => registry.some(type => type.type === item.type)), [registry]);
  const [layout, setLayout] = useState<Layout>({ instances: defaults, revision: "default" });
  const [loading, setLoading] = useState(true), [error, setError] = useState(""), [editing, setEditing] = useState(false), [adding, setAdding] = useState(false);
  const grid = useRef<HTMLDivElement>(null), drag = useRef<Drag | null>(null), [dragging, setDragging] = useState<string | null>(null);
  const revision = useRef("default"), pending = useRef<WidgetInstance[] | null>(null), saving = useRef(false), active = useRef(true);
  const load = useCallback(async () => {
    setLoading(true); setError("");
    try { const value = await requestLayout("home"); if (active.current) { revision.current = value.revision; setLayout(value); } }
    catch (e) { if (active.current) setError((e as Error).message); }
    finally { if (active.current) setLoading(false); }
  }, []);
  useEffect(() => { active.current = true; void load(); return () => { active.current = false; }; }, [load]);
  // The default layout is ROWS tall; size rows so it fills the visible page.
  useEffect(() => {
    const el = grid.current, page = el?.closest(".rd-home-layer");
    if (!el || !page) return;
    const fit = () => {
      // Single-column cards use intrinsic heights, not desktop grid tracks.
      if (window.matchMedia("(max-width: 760px)").matches) {
        el.style.removeProperty("grid-template-rows");
        el.style.removeProperty("--home-row");
        return;
      }
      const gap = parseFloat(getComputedStyle(el).rowGap) || 0;
      const room = page.clientHeight - (el.getBoundingClientRect().top - page.getBoundingClientRect().top) - 16;
      // Only tracks occupied by navigation cards need their content minimum.
      const minimums = Array<number>(ROWS).fill(MIN_ROW);
      el.querySelectorAll<HTMLElement>(".rd-home-nav").forEach(nav => {
        const card = nav.closest<HTMLElement>(".rd-home-widget")!;
        const start = parseInt(card.style.gridRowStart) - 1;
        const span = parseInt(card.style.gridRowEnd.replace("span", "")) || 1;
        const minimum = (nav.scrollHeight - gap * (span - 1)) / span;
        while (minimums.length < start + span) minimums.push(MIN_ROW);
        for (let row = start; row < start + span; row++) minimums[row] = Math.max(minimums[row], minimum);
      });
      const available = room - gap * (ROWS - 1);
      let low = MIN_ROW, high = Math.max(MIN_ROW, available / ROWS);
      for (let i = 0; i < 20; i++) {
        const candidate = (low + high) / 2;
        if (minimums.slice(0, ROWS).reduce((sum, minimum) => sum + Math.max(minimum, candidate), 0) > available) high = candidate;
        else low = candidate;
      }
      el.style.setProperty("--home-row", `${low}px`);
      el.style.gridTemplateRows = minimums.map(minimum => `${Math.max(minimum, low)}px`).join(" ");
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(page);
    el.querySelectorAll(".rd-home-nav").forEach(nav => observer.observe(nav));
    return () => observer.disconnect();
  }, [layout.instances]);

  // Layout changes apply at once; saves run one at a time, and the newest
  // pending layout is the one sent next.
  const flush = useCallback(async () => {
    if (saving.current || !pending.current) return;
    const instances = pending.current; pending.current = null; saving.current = true;
    try {
      const saved = await requestLayout("home", { revision: revision.current, instances: inReadingOrder(instances).map((item, position) => ({ ...item, position })) });
      revision.current = saved.revision;
    } catch (e) { if (active.current) setError((e as Error).message); }
    finally { saving.current = false; void flush(); }
  }, []);
  const commit = useCallback((instances: WidgetInstance[]) => {
    setLayout(previous => ({ ...previous, instances })); pending.current = instances; void flush();
  }, [flush]);

  const start = (event: ReactPointerEvent, id: string, mode: Drag["mode"]) => {
    if (!editing || !grid.current || event.button !== 0) return;
    const item = layout.instances.find(i => i.id === id);
    if (!item) return;
    event.preventDefault();
    const style = getComputedStyle(grid.current), gap = parseFloat(style.columnGap) || 0;
    const width = (grid.current.getBoundingClientRect().width - gap * (COLUMNS - 1)) / COLUMNS;
    const rowEdges = [0];
    style.gridTemplateRows.split(" ").forEach(value => rowEdges.push(rowEdges.at(-1)! + parseFloat(value) + gap));
    drag.current = { rowEdges, id, mode, x: event.clientX, y: event.clientY, start: boxOf(item), origin: layout.instances, cell: { w: width + gap, h: (parseFloat(style.gridAutoRows) || MIN_ROW) + gap } };
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
    setDragging(id);
  };
  const move = (event: ReactPointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const dx = Math.round((event.clientX - d.x) / d.cell.w);
    const anchor = d.mode === "resize" ? d.start.y + d.start.h : d.start.y;
    const edge = (row: number) => d.rowEdges[row] ?? d.rowEdges.at(-1)! + (row - d.rowEdges.length + 1) * d.cell.h;
    const target = edge(anchor) + event.clientY - d.y;
    let nearest = 0;
    for (let row = 1; row <= Math.max(ROWS, anchor + Math.ceil(Math.abs(event.clientY - d.y) / d.cell.h)); row++) {
      if (Math.abs(edge(row) - target) < Math.abs(edge(nearest) - target)) nearest = row;
    }
    const dy = nearest - anchor;
    setLayout(previous => ({ ...previous, instances: adjust(d.origin, d.id, d.start, d.mode, dx, dy) }));
  };
  const end = () => {
    if (!drag.current) return;
    drag.current = null; setDragging(null);
    commit(current.current);
  };
  const nudge = (event: React.KeyboardEvent, item: WidgetInstance) => {
    const step: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    const delta = step[event.key];
    if (!delta) return;
    event.preventDefault();
    commit(adjust(layout.instances, item.id, boxOf(item), event.shiftKey ? "resize" : "move", delta[0], delta[1]));
  };

  const current = useRef(layout.instances); current.current = layout.instances;
  const shown = inReadingOrder(layout.instances).filter(item => registry.some(type => type.type === item.type));
  const missing = registry.filter(type => !layout.instances.some(item => item.type === type.type));
  return <section className="rd-home-wrap" aria-label="Home">
    <header className="rd-home-bar">
      <Summary />
      {editing && <button className="rd-btn rd-btn-ghost rd-btn-sm" disabled={loading} onClick={() => commit(defaults)}>Reset layout</button>}
      <button className="rd-btn rd-btn-ghost rd-btn-sm" disabled title="Coming soon: ask the app to build a view, widget or shortcut">Create <span className="rd-home-soon">Soon</span></button>
      <>
        <span className="rd-home-add">
          <button className="rd-btn rd-btn-ghost rd-btn-sm" aria-expanded={adding} disabled={loading} onClick={() => setAdding(!adding)}>+ Add widget</button>
          {adding && <span className="rd-widget-add rd-home-catalog" role="group" aria-label="Add a widget">{CATALOG_GROUPS.map(group => {
            const types = registry.filter(type => CATALOG[type.type]?.group === group);
            return types.length > 0 && <span key={group} className="rd-home-catalog-group"><span className="rd-home-catalog-name">{group}</span>
              {types.map(type => {
                const placed = !missing.includes(type);
                return <button key={type.type} disabled={placed} onClick={() => { setAdding(false); commit(appended(layout.instances, type.type)); }}>
                  {type.title}{placed && " · on page"}<small>{CATALOG[type.type].description}</small>
                </button>;
              })}</span>;
          })}
            <span className="rd-home-catalog-group"><span className="rd-home-catalog-name">Create with AI <span className="rd-home-soon">Soon</span></span>
              {CREATE_SOON.map(([name, description]) => <button key={name} disabled>{name}<small>{description}</small></button>)}</span>
          </span>}
        </span>
      </>
      <button className={`rd-btn rd-btn-ghost rd-btn-sm${editing ? " rd-btn-active" : ""}`} aria-pressed={editing} disabled={loading} onClick={() => { setEditing(!editing); setAdding(false); }}>{editing ? "Done" : "Edit layout"}</button>
    </header>
    {error && <p className="rd-widget-error" role="alert">{error} <button className="rd-btn rd-btn-ghost rd-btn-sm" onClick={() => void load()}>Reload layout</button></p>}
    <div ref={grid} className={`rd-home-grid${editing ? " editing" : ""}`} onPointerMove={move} onPointerUp={end} onPointerCancel={end}>
      {shown.map(item => {
        const type = registry.find(t => t.type === item.type)!, b = boxOf(item);
        return <article key={item.id} aria-label={type.title} className={`rd-home-widget rd-home-w-${item.type}${dragging === item.id ? " dragging" : ""}`}
          style={{ gridColumn: `${b.x + 1} / span ${b.w}`, gridRow: `${b.y + 1} / span ${b.h}` }}>
          {(editing || !NAV.has(item.type)) && <header onPointerDown={event => start(event, item.id, "move")}>
            {!NAV.has(item.type) && <h3>{type.title}</h3>}
            {editing && <span className="rd-home-tools">
              <button aria-label={`Move ${type.title}`} title="Drag, or use the arrow keys. Shift+arrows resize." onKeyDown={event => nudge(event, item)}>⠿</button>
              <button aria-label={`Remove ${type.title}`} onPointerDown={event => event.stopPropagation()} onClick={() => commit(layout.instances.filter(i => i.id !== item.id))}>✕</button>
            </span>}
          </header>}
          <div className="rd-home-body"><WidgetContent type={type} instance={item} source={source} /></div>
          {editing && <span className="rd-home-resize" aria-hidden="true" onPointerDown={event => start(event, item.id, "resize")} />}
        </article>;
      })}
    </div>
  </section>;
}
