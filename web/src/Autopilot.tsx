import { Fragment, ReactNode, useCallback, useEffect, useState } from "react";
import {
  AutopilotAttempt, AutopilotChanges, AutopilotDraft, AutopilotEntry, AutopilotFlow, AutopilotOverview, AutopilotRun,
  AutopilotRunDetail, AutopilotSummary, AutopilotTranscript, autopilotApi, Classification, HandRun, ModelCall, TriggerSettings, TriggerType,
  WorkspaceFlowsData,
} from "./autopilotApi";
import { modelHtml } from "./render";
import { api } from "./api";
import { approvalSigner } from "./desktop";
import { Button, inputStyle, Modal } from "./ui";
import "./autopilot.css";

const POLL_MS = 5000;
const SUMMARY_POLL_MS = 15000;

// The sidebar row's counts. Off (null) when the flag is off.
export function useAutopilotSummary(enabled: boolean): AutopilotSummary | null {
  const [summary, setSummary] = useState<AutopilotSummary | null>(null);
  useEffect(() => {
    if (!enabled) { setSummary(null); return; }
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await autopilotApi.summary();
        if (!stopped) setSummary(next);
      } catch {
        if (!stopped) setSummary(null);
      }
      if (!stopped) timer = setTimeout(tick, SUMMARY_POLL_MS);
    };
    void tick();
    return () => { stopped = true; clearTimeout(timer); };
  }, [enabled]);
  return summary;
}

const TRIGGERS: Record<TriggerType, { name: string; glyph: string; hint: string }> = {
  "github-issue": { name: "GitHub issues", glyph: "GH", hint: "From people with write access to the issue repository." },
  "github-pr": { name: "GitHub pull requests", glyph: "GH", hint: "Opened or updated. Drafts are skipped." },
  "github-ci": { name: "Failed CI runs", glyph: "GH", hint: "GitHub Actions on the branch you pick." },
  "jira-issue": { name: "Jira issues", glyph: "J", hint: "When an issue reaches the status you pick." },
  "slack-message": { name: "Slack messages", glyph: "#", hint: "When someone you allow reacts with the emoji." },
  schedule: { name: "Schedule", glyph: "⏱", hint: "" },
};

const STATE_LABEL: Record<AutopilotRun["state"], string> = {
  starting: "Starting", running: "Running", waiting_gate: "Needs you", succeeded: "Done",
  merged: "Merged", ended: "Ended", rejected: "Rejected", needs_info: "Needs info", declined: "Declined", failed: "Failed",
  cancelled: "Cancelled", interrupted: "Interrupted",
};


const flowTitle = (name: string) => (name.charAt(0).toUpperCase() + name.slice(1).replace(/-/g, " ")).replace(/\bci\b/g, "CI");

function ago(ms: number): string {
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return `${s} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 48 * 3600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

function triggerLine(kind: TriggerType, settings: TriggerSettings | undefined): string {
  if (kind === "github-ci") return `Failed CI on ${settings?.branch ?? "main"}`;
  if (kind === "github-issue") {
    const labels = settings?.labels ?? [];
    return labels.length ? `GitHub issues labelled ${labels.join(", ")}` : "Every new GitHub issue";
  }
  return TRIGGERS[kind].name;
}

function TriggerChips({ entry }: { entry: AutopilotEntry }) {
  return <div className="ap-chips">
    {(Object.keys(entry.triggers) as TriggerType[]).map(kind => <span key={kind} className="ap-chip">
      {triggerLine(kind, entry.triggers[kind])}
    </span>)}
  </div>;
}

export function AutopilotPage({ onOpenTerminal }: { onOpenTerminal?: (key: string) => void } = {}) {
  const [data, setData] = useState<AutopilotOverview | null>(null);
  const [error, setError] = useState("");
  const [setup, setSetup] = useState<{ flow: AutopilotFlow; editing: AutopilotEntry | null } | null>(null);
  const [runOnce, setRunOnce] = useState<AutopilotEntry | null>(null);
  const [openRun, setOpenRun] = useState<OpenRun | null>(null);
  const [filter, setFilter] = useState<RunFilter>("all");

  const load = useCallback(async () => {
    try {
      setData(await autopilotApi.overview());
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      await load();
      if (!stopped) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => { stopped = true; clearTimeout(timer); };
  }, [load]);

  async function toggle(entry: AutopilotEntry) {
    try {
      await autopilotApi.update(entry.id, { on: !entry.on });
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  if (!data) return <div className="ap-page"><div className="ap-col"><h1>Autopilot</h1><p className="ap-muted">{error || "Loading…"}</p></div></div>;
  if (openRun) return <div className="ap-page"><div className="ap-col">
    <RunDetail id={openRun.id} tab={openRun.tab} back="Autopilot" onBack={() => setOpenRun(null)} onOpenTerminal={onOpenTerminal} />
  </div></div>;
  const on = data.autopilots.filter(a => a.on).length;
  const paused = data.autopilots.length - on;
  const flowsById = new Map(data.flows.map(f => [f.id, f]));
  const inUse = data.autopilots.length > 0 || data.runs.length > 0;

  return <div className="ap-page"><div className="ap-col">
    <h1>Autopilot</h1>
    {error && <p className="ap-error" role="alert">{error}</p>}
    {data.problems.length > 0 && <p className="ap-warn">Runs can't start yet: {data.problems.join("; ")}.</p>}

    {data.autopilots.length > 0 && <section className="ap-sec">
      <h2>On autopilot <small>{on} on{paused ? ` · ${paused} paused` : ""}</small></h2>
      <div className="ap-list">{data.autopilots.map(entry => <AutopilotRow key={entry.id} entry={entry} flowsById={flowsById}>
        <button type="button" className="ap-link" onClick={() => setRunOnce(entry)}>Run once…</button>
        <button type="button" className="ap-link" onClick={() => void toggle(entry)}>{entry.on ? "Pause" : "Resume"}</button>
        <Button size="sm" variant="ghost" disabled={!flowsById.has(entry.flow)}
          onClick={() => setSetup({ flow: flowsById.get(entry.flow)!, editing: entry })}>Edit</Button>
      </AutopilotRow>)}</div>
    </section>}

    {inUse && <StatCards summary={data.summary} filter={filter} onFilter={setFilter} />}
    {inUse && <Waiting runs={data.runs} onAnswered={load} onOpen={setOpenRun} showEmpty />}

    {inUse && <section className="ap-sec">
      <h2>Runs</h2>
      {data.runs.length === 0
        ? <p className="ap-muted">No runs yet. A run starts when an issue gets the autopilot's label, or from Run once.</p>
        : <RunList runs={data.runs} filter={filter} onFilter={setFilter} onOpen={id => setOpenRun({ id })} />}
    </section>}

    <section className="ap-sec">
      <h2>Flows</h2>
      {data.flows.length === 0
        ? <p className="ap-muted">No flows declare triggers yet.</p>
        : <div className="ap-list">{data.flows.map(flow => <div key={flow.id} className="ap-item">
          <div className="ap-item-main">
            <h3>{flowTitle(flow.name)} <span className="ap-src">{flowTitle(flow.kit)} kit</span></h3>
            {flow.description && <div className="ap-meta">{flow.description}</div>}
            <div className="ap-chips">{flow.triggers.map(k => <span key={k} className={`ap-chip${data.triggers[k]?.available ? "" : " ap-chip-off"}`}>
              {TRIGGERS[k].name}{data.triggers[k]?.available ? "" : " · soon"}
            </span>)}</div>
          </div>
          <div className="ap-acts"><Button size="sm" variant="ghost"
            onClick={() => setSetup({ flow, editing: null })}>Set up</Button></div>
        </div>)}</div>}
    </section>

    {setup && <SetupDialog overview={data} flow={setup.flow} editing={setup.editing} onClose={() => setSetup(null)}
      onSaved={() => { setSetup(null); void load(); }} />}
    {runOnce && <RunOnceDialog entry={runOnce} onClose={() => setRunOnce(null)}
      onStarted={() => { setRunOnce(null); void load(); }} />}
  </div></div>;
}

function AutopilotRow({ entry, flowsById, workspace, children }: {
  entry: AutopilotEntry; flowsById: Map<string, AutopilotFlow>; workspace?: string; children?: ReactNode;
}) {
  const where = entry.workspace && entry.workspace !== workspace ? <> · in {entry.workspace}</> : null;
  const status = entry.watch.error ? <span className="ap-error-text">{entry.watch.error}</span>
    : entry.active ? `${entry.active} running` : entry.watch.checked_at ? `checked ${ago(entry.watch.checked_at)}` : "not checked yet";
  // a flow without gates (fixing CI) never merges alone: every merge is the owner's
  const merges = flowsById.get(entry.flow)?.gated === false ? "you merge every fix"
    : entry.merge_by === "owner" ? "you merge on GitHub"
    : entry.merge_by === "agent" ? `hands pull requests to ${entry.merge_agent?.name || "an agent"}`
    : entry.auto_merge === "on" ? "merges low-risk changes alone" : "asks before every merge";
  return <div className="ap-item">
    <div className="ap-item-main">
      <h3>{entry.name} <span className={entry.on ? "ap-on" : "ap-paused"}>{entry.on ? "On" : "Paused"}</span></h3>
      <div className="ap-meta">{flowTitle(flowsById.get(entry.flow)?.name ?? entry.flow)} · <b>{entry.repo}</b>{issueRepo(entry) !== entry.repo && <> · issues from <b>{issueRepo(entry)}</b></>}{where} · {status} · {merges}</div>
      <TriggerChips entry={entry} />
    </div>
    {children && <div className="ap-acts">{children}</div>}
  </div>;
}

type RunFilter = "all" | "needs" | "running" | "done" | "failed";

const FILTER_LABEL: Record<RunFilter, string> = { all: "All", needs: "Needs you", running: "Running", done: "Done", failed: "Failed" };
const FILTER_STATES: Record<Exclude<RunFilter, "all">, AutopilotRun["state"][]> = {
  needs: ["waiting_gate"],
  running: ["starting", "running"],
  done: ["succeeded", "merged", "ended", "rejected", "needs_info", "declined", "cancelled"],
  failed: ["failed", "interrupted"],
};

// The counts double as filters for the runs list below them.
function StatCards({ summary, filter, onFilter }: {
  summary: AutopilotSummary; filter: RunFilter; onFilter: (f: RunFilter) => void;
}) {
  const card = (f: RunFilter, n: ReactNode, label: string, tone = "") =>
    <button type="button" className={`ap-stat${tone}${filter === f ? " ap-stat-on" : ""}`} aria-pressed={filter === f}
      onClick={() => onFilter(filter === f ? "all" : f)}><strong>{n}</strong>{label}</button>;
  // tokens count every run, so its card shows all of them; it is never the one picked out
  const all = <button type="button" className="ap-stat" onClick={() => onFilter("all")}><strong>{tokens(summary.tokens_today)}</strong>Tokens today</button>;
  return <section className="ap-stats" aria-label="Filter runs">
    {card("needs", summary.waiting_gate, "Needs you", summary.waiting_gate ? " ap-stat-wait" : "")}
    {card("running", summary.active, "Running")}
    {card("done", summary.merged_today ?? 0, "Merged today")}
    {card("failed", summary.failed_today, "Failed today", summary.failed_today ? " ap-stat-bad" : "")}
    {all}
  </section>;
}

function RunList({ runs, filter, onFilter, onOpen }: {
  runs: AutopilotRun[]; filter: RunFilter; onFilter: (f: RunFilter) => void; onOpen: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const rows = runs.filter(r => (filter === "all" || FILTER_STATES[filter].includes(r.state))
    && (!q || `#${r.item.number ?? ""} ${r.item.title ?? ""} ${r.id} ${r.autopilot_name}`.toLowerCase().includes(q)));
  return <>
    <div className="ap-toolbar">
      <input type="search" className="ap-search" placeholder="Search by issue, title or run id" aria-label="Search runs"
        value={query} onChange={e => setQuery(e.target.value)} />
      <div className="ap-seg" role="group" aria-label="Show">{(Object.keys(FILTER_LABEL) as RunFilter[]).map(f =>
        <button key={f} type="button" className={filter === f ? "ap-seg-on" : ""} aria-pressed={filter === f} onClick={() => onFilter(f)}>{FILTER_LABEL[f]}</button>)}</div>
      <span className="ap-muted ap-small">{rows.length} of {runs.length}</span>
    </div>
    <RunTable runs={rows} onOpen={onOpen} />
    <p className="ap-legend">Bars: one per step, green done, blue running, amber waiting for you, red failed, dashed skipped.
      Gates: <b>S</b> spec · <b>M</b> merge · <b>D</b> deploy. Amber outline: a person will be needed. Filled amber: waiting for you now. Green: approved. Dashed: not required.</p>
  </>;
}

function RunTable({ runs, onOpen }: { runs: AutopilotRun[]; onOpen: (id: string) => void }) {
  return <div className="ap-table-wrap"><table className="ap-table ap-runs">
    <thead><tr><th>Issue</th><th>Progress</th><th>State</th><th title="Spec · Merge · Deploy">Gates</th><th className="ap-num-col">Tokens</th><th>Started</th></tr></thead>
    <tbody>{runs.length
      ? runs.map(run => <RunRow key={run.id} run={run} onOpen={() => onOpen(run.id)} />)
      : <tr><td colSpan={6} className="ap-muted">No runs match.</td></tr>}</tbody>
  </table></div>;
}

type OpenRun = { id: string; tab?: RunTab };

// Runs stopped at a gate, each with why the policy asked and what it asks
// about. The spec itself is read on the run's Spec tab.
function Waiting({ runs, onAnswered, onOpen, showEmpty }: {
  runs: AutopilotRun[]; onAnswered: () => void | Promise<void>; onOpen: (open: OpenRun) => void; showEmpty?: boolean;
}) {
  const waiting = runs.filter(r => r.state === "waiting_gate" && r.gate);
  if (waiting.length === 0 && !showEmpty) return null;
  return <section className="ap-sec">
    <h2>Needs you {waiting.length > 0 && <small>{waiting.length}</small>}</h2>
    {waiting.length
      ? <div className="ap-gates">{waiting.map(run => <GateCard key={run.id} run={run} onAnswered={onAnswered} onOpen={onOpen} />)}</div>
      : <p className="ap-empty">Nothing is waiting for you. Runs that need an approval appear here.</p>}
  </section>;
}

function GateCard({ run, onAnswered, onOpen }: {
  run: AutopilotRun; onAnswered: () => void | Promise<void>; onOpen: (open: OpenRun) => void;
}) {
  const gate = run.gate!;
  const spec = gate.step === "spec-gate";
  const merge = gate.step === "merge-gate";
  return <article className="ap-gate">
    <div className="ap-gate-kind">{spec ? "Spec approval" : merge ? <>Merge approval{run.pr ? ` · PR #${run.pr.number}` : ""}</> : gate.question || gate.step}</div>
    <h3><button type="button" className="ap-gate-title" onClick={() => onOpen({ id: run.id })}>
      {run.item.number ? <span className="ap-num">#{run.item.number}</span> : null} {run.item.title ?? run.id}
    </button></h3>
    <RiskChips c={run.classification} />
    <Why run={run} />
    {merge
      ? <MergeActions run={run} onAnswered={onAnswered} onChanges={() => onOpen({ id: run.id, tab: "changes" })} />
      : <GateActions run={run} onAnswered={onAnswered} onRead={spec ? () => onOpen({ id: run.id, tab: "spec" }) : undefined} />}
  </article>;
}

function Why({ run }: { run: AutopilotRun }) {
  const gate = run.gate!;
  const ci = run.ci === "none" ? "This repository has no CI." : gate.head ? <>CI green on <code>{gate.head.slice(0, 7)}</code>.</> : null;
  // runs from before 2026-11-30 waited in "shadow mode" with no reason given
  if (gate.step === "merge-gate" && (gate.shadow || gate.why === "auto-approve is off")) return <p className="ap-why">
    No rule needs a person here; it waits because auto-approve is off. {ci}
  </p>;
  return <p className="ap-why">
    {gate.why ? <>Required because: <b>{gate.why}</b>. </> : null}
    {gate.step === "spec-gate" ? "No code written yet; the sandbox is stopped." : null}
    {gate.step === "merge-gate" ? ci : null}
  </p>;
}

// A merge is approved only with Touch ID, signed by the Mac app; a browser
// has no signer, so it can reject but not approve.
function MergeActions({ run, onAnswered, onChanges }: {
  run: AutopilotRun; onAnswered: () => void | Promise<void>; onChanges?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const signer = approvalSigner();
  const gate = run.gate!;
  async function act(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await work();
      await onAnswered();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  const approve = () => act(async () => {
    const { payload } = await autopilotApi.mergeChallenge(run.id);
    await autopilotApi.mergeApprove(run.id, payload, await signer!.sign(payload));
  });
  const minutes = gate.asked_at ? Math.max(0, Math.round((Date.now() - gate.asked_at) / 60000)) : null;
  return <>
    {error && <p className="ap-error-text">{error}</p>}
    <div className="ap-gate-foot">
      {run.pr && <a className="ap-btn-link" href={run.pr.url} target="_blank" rel="noreferrer">Open PR</a>}
      {onChanges && <Button size="sm" variant="ghost" onClick={onChanges}>View changes</Button>}
      <Button size="sm" variant="ghost" disabled={busy} onClick={() => void act(() => autopilotApi.answer(run.id, gate.step, "reject"))}>Reject</Button>
      {signer
        ? <Button size="sm" disabled={busy} onClick={() => void approve()}>Approve with Touch ID</Button>
        : <span className="ap-muted ap-small">Approve with Touch ID in the Mac app</span>}
      {minutes != null && <span className="ap-age">waiting {minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h`}</span>}
    </div>
  </>;
}

// The answers a waiting gate takes. A spec sent back carries a note.
function GateActions({ run, onAnswered, onRead }: {
  run: AutopilotRun; onAnswered: () => void | Promise<void>; onRead?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const gate = run.gate!;
  async function answer(choice: string, note?: string) {
    setBusy(true);
    setError("");
    try {
      await autopilotApi.answer(run.id, gate.step, choice, note, gate.shown_sha256);
      setRejecting(false);
      await onAnswered();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  const minutes = gate.asked_at ? Math.max(0, Math.round((Date.now() - gate.asked_at) / 60000)) : null;
  return <>
    {error && <p className="ap-error-text">{error}</p>}
    <div className="ap-gate-foot">
      {onRead && <Button size="sm" variant="ghost" onClick={onRead}>Read spec</Button>}
      {gate.choices.includes("revise")
        ? <Button size="sm" variant="ghost" disabled={busy} onClick={() => setRejecting(true)}>Reject with note</Button>
        : gate.choices.includes("reject") && <Button size="sm" variant="ghost" disabled={busy} onClick={() => void answer("reject")}>Reject</Button>}
      {gate.choices.includes("approve") && <Button size="sm" disabled={busy} onClick={() => void answer("approve")}>Approve</Button>}
      {minutes != null && <span className="ap-age">waiting {minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h`}</span>}
    </div>
    {rejecting && <RejectDialog busy={busy} error={error} canEnd={gate.choices.includes("reject")} onClose={() => setRejecting(false)}
      onRevise={note => void answer("revise", note)} onEnd={() => void answer("reject")} />}
  </>;
}

function RejectDialog({ busy, error, canEnd, onClose, onRevise, onEnd }: {
  busy: boolean; error: string; canEnd: boolean; onClose: () => void; onRevise: (note: string) => void; onEnd: () => void;
}) {
  const [note, setNote] = useState("");
  return <Modal title="Reject the spec" onClose={onClose}>
    <p className="ap-muted ap-lead">The spec step runs again with your note, at most 2 more times.</p>
    <label className="ap-field"><span>Note for the spec step</span>
      <textarea style={{ ...inputStyle, fontFamily: "inherit", minHeight: 96, resize: "vertical" }} value={note} onChange={e => setNote(e.target.value)}
        placeholder="What the spec should change" /></label>
    {error && <p className="ap-error-text">{error}</p>}
    <div className="ap-foot">
      {canEnd && <span className="ap-foot-left"><Button variant="danger" size="sm" disabled={busy} onClick={onEnd}>End the run instead</Button></span>}
      <Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button disabled={busy || !note.trim()} onClick={() => onRevise(note.trim())}>Send back</Button>
    </div>
  </Modal>;
}

const FRONT = ["web", "mac", "ios", "android", "ui", "frontend", "desktop", "app"];

// The triage matrix (owner, 2026-11-30), read from the classification the
// run's spec and review wrote: overall risk, size, which side of the app,
// and whether the database changes.
function matrix(c: Classification): { risk: "high" | "medium" | "low"; size: string; area: string; migration: boolean } {
  const high = c.security?.level === "touches" || (c.ai != null && c.ai !== "deterministic")
    || c.regression?.level === "broad" || (c.data != null && c.data !== "none");
  const medium = c.regression?.level === "contained" || !!c.user_visible || c.size === "medium" || c.size === "large";
  const surfaces = c.surfaces ?? [];
  const front = surfaces.some(x => FRONT.includes(x)), back = surfaces.some(x => !FRONT.includes(x));
  return {
    risk: high ? "high" : medium ? "medium" : "low",
    size: c.size ?? "—",
    area: front && back ? "front and back end" : front ? "front end" : back ? "back end" : "—",
    migration: c.data === "schema" || c.data === "migration",
  };
}

function Matrix({ c }: { c: Classification }) {
  const m = matrix(c);
  return <dl className="ap-matrix">
    <div><dt>Risk</dt><dd className={`ap-risk-${m.risk}`}>{m.risk}</dd></div>
    <div><dt>Complexity</dt><dd>{m.size}</dd></div>
    <div><dt>Area</dt><dd>{m.area}</dd></div>
    <div><dt>DB migration</dt><dd className={m.migration ? "ap-risk-high" : ""}>{m.migration ? "yes" : "no"}</dd></div>
  </dl>;
}

// The classification as chips: what the fix touches, with risk in colour.
function RiskChips({ c }: { c?: AutopilotRun["classification"] }) {
  if (!c) return null;
  const m = matrix(c);
  const chips: [string, string][] = [[`${m.risk} risk`, `ap-risk-chip-${m.risk}`], ...(c.size ? [[c.size, ""] as [string, string]] : []),
    ...(c.surfaces ?? []).map(s => [s, ""] as [string, string])];
  if (m.migration) chips.push(["DB migration", "ap-risk-amber"]);
  if (c.user_visible) chips.push(["user visible", ""]);
  if (c.security?.level && c.security.level !== "none") chips.push(["security", "ap-risk-sec"]);
  if (c.ai && c.ai !== "deterministic") chips.push(["AI behaviour", "ap-risk-ai"]);
  if (c.data && c.data !== "none" && !m.migration) chips.push([`data: ${c.data}`, "ap-risk-amber"]);
  if (c.regression?.level && c.regression.level !== "none") chips.push([`regression: ${c.regression.level}`, "ap-risk-amber"]);
  if (m.risk === "low" && !c.user_visible) chips.push(["routine", ""]);
  return <div className="ap-chips">{chips.map(([label, cls]) => <span key={label} className={`ap-chip ${cls}`}>{label}</span>)}</div>;
}

function RunRow({ run, onOpen }: { run: AutopilotRun; onOpen: () => void }) {
  const started = new Date(run.started_at);
  const today = started.toDateString() === new Date().toDateString();
  return <tr className="ap-row" onClick={onOpen} tabIndex={0}
    onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(); } }}>
    <td className="ap-issue-cell">
      <div className="ap-issue">{run.item.number ? <span className="ap-num">#{run.item.number}</span> : null} {run.item.title ?? run.id}</div>
      <div className="ap-sub">{run.autopilot_name}{run.workspace ? ` · ${run.workspace}` : ""}</div>
      <RiskChips c={run.classification} />
    </td>
    <td><Bars run={run} /><div className="ap-sub">{runNote(run)}</div></td>
    <td><RunState run={run} /></td>
    <td><GateMarks run={run} /></td>
    <td className="ap-mono ap-num-col">{tokens(run.tokens)}</td>
    <td className="ap-sub ap-nowrap">{today
      ? started.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
      : started.toLocaleDateString([], { month: "short", day: "numeric" })}</td>
  </tr>;
}

type Bar = "done" | "now" | "gate" | "fail" | "skip" | "todo";

// What the server does after the flow, so a flow step of the same name is never mistaken for one.
const DELIVERY_STEPS = ["pr", "ci", "merge-gate", "merging", "handoff"];
const LIVE: AutopilotRun["state"][] = ["starting", "running", "waiting_gate"];

// One bar per step attempt in the order they ran (a loop shows its repeats),
// a dashed bar for a planned step the flow went past, then the delivery
// stages, then grey bars for what is still to come. Finished runs drop the
// steps they never reached.
function progress(run: AutopilotRun): Bar[] {
  const plan = run.plan ?? [];
  const flow = plan.filter(s => !DELIVERY_STEPS.includes(s));
  const live = LIVE.includes(run.state);
  const out: Bar[] = [];
  let reached = -1;
  const steps = (run.steps ?? []).filter(s => !flow.length || flow.includes(s.step));
  steps.forEach((s, i) => {
    const at = flow.indexOf(s.step);
    for (let k = reached + 1; k < at; k++) out.push("skip");
    reached = Math.max(reached, at);
    const last = i === steps.length - 1;
    out.push(s.exit ? "fail"
      : run.state === "waiting_gate" && last && run.gate?.step === s.step ? "gate"
      : live && last && s.step === run.current && s.exit == null ? "now"
      : s.choice === "skipped" ? "skip" : "done");
  });
  const gateStep = run.state === "waiting_gate" ? run.gate?.step : undefined;
  if (gateStep && flow.includes(gateStep) && out.at(-1) !== "gate") {
    for (let k = reached + 1; k < flow.indexOf(gateStep); k++) out.push("skip");
    reached = flow.indexOf(gateStep);
    out.push("gate");
  }
  const delivery = plan.filter(s => DELIVERY_STEPS.includes(s)).map(s => deliveryBar(run, s));
  const flowDone = delivery.some(b => b !== "todo") || run.state === "succeeded" || run.state === "merged";
  for (let k = reached + 1; k < flow.length; k++) out.push(flowDone ? "skip" : "todo");
  out.push(...delivery);
  if (!live) while (out.at(-1) === "todo") out.pop();
  // a run that failed outside any step (installing the kit, cloning) still ends in red
  if ((run.state === "failed" || run.state === "interrupted") && !out.includes("fail")) out.push("fail");
  return out;
}

function deliveryBar(run: AutopilotRun, step: string): Bar {
  const stage = run.stage;
  const merged = run.state === "merged";
  switch (step) {
    case "pr": return run.pr ? "done" : run.pr_error ? "fail" : "todo";
    case "ci":
      if (stage === "ci" || stage === "fixing-ci") return "now";
      return run.ci === "pass" || run.ci === "none" ? "done" : run.ci ? "fail" : "todo";
    case "merge-gate": {
      if (run.gate?.step === "merge-gate") return "gate";
      const answer = (run.answers ?? []).filter(a => a.step === "merge-gate").at(-1)?.answer;
      if (answer) return answer === "approve" ? "done" : "fail";
      return merged ? "skip" : stage === "merging" ? "done" : "todo";
    }
    case "merging": return merged ? "done" : stage === "merging" ? "now" : "todo";
    case "handoff":
      return stage === "handoff" ? "now" : (run.stages ?? []).some(e => e.stage === "handoff") ? "done" : "todo";
  }
  return "todo";
}

const BAR_TITLE: Record<Bar, string> = { done: "done", now: "running", gate: "waiting for you", fail: "failed", skip: "skipped", todo: "to come" };

function Bars({ run }: { run: AutopilotRun }) {
  const bars = progress(run);
  if (!bars.length) return null;
  const done = bars.filter(b => b === "done" || b === "skip").length;
  return <div className="ap-bars" role="img" aria-label={`${done} of ${bars.length} steps done`}>
    {bars.map((b, i) => <i key={i} className={`ap-bar-${b}`} title={BAR_TITLE[b]} />)}
  </div>;
}

const stepName = (step: string) => step.replace(/-/g, " ");

// The line under the bars: what the run is doing now, or how it ended.
function runNote(run: AutopilotRun): string {
  if (run.state === "waiting_gate") {
    const step = run.gate?.step;
    return step === "merge-gate" ? `merge approval${run.pr ? ` · PR #${run.pr.number}` : ""}`
      : step === "spec-gate" ? "spec approval" : run.gate?.question || stepName(step ?? "approval");
  }
  if (run.state === "running" || run.state === "starting") {
    if (run.stage && STAGE_LABEL[run.stage]) return STAGE_LABEL[run.stage] + (run.stage === "ci" && run.pr ? ` · PR #${run.pr.number}` : "");
    if (!run.current) return "starting";
    const tries = (run.steps ?? []).filter(s => s.step === run.current).length;
    return stepName(run.current) + (tries > 1 ? ` · attempt ${tries}` : "");
  }
  if (run.state === "merged") return run.pr ? `PR #${run.pr.number} merged` : "merged";
  if (run.state === "succeeded" && run.pr) return run.outcome ? `PR #${run.pr.number} ${run.outcome}` : `PR #${run.pr.number} open`;
  const why = run.error || run.outcome || run.cancel_reason || "";
  const line = why.replace(/\s+/g, " ").trim();
  return line.length > 120 ? `${line.slice(0, 119)}…` : line;
}

const STAGE_LABEL: Record<string, string> = { ci: "Waiting for CI", "fixing-ci": "Fixing CI", merging: "Merging", handoff: "Handing over" };

function RunState({ run }: { run: AutopilotRun }) {
  const label = run.state === "running" && run.stage && STAGE_LABEL[run.stage] ? STAGE_LABEL[run.stage]
    : run.pr && run.state === "succeeded" ? "PR open" : STATE_LABEL[run.state] ?? run.state;
  return <span className={`ap-state ap-state-${run.state}`}>{label}</span>;
}

type GateMark = "skip" | "req" | "wait" | "ok" | "rej" | "none";

// Where a person approves a run: the spec (S) and the merge (M).
function gateMarks(run: AutopilotRun): { S: GateMark; M: GateMark } {
  const steps = run.steps ?? [];
  const spec = steps.filter(s => s.step === "spec-gate").at(-1);
  const policy = steps.filter(s => s.step === "spec-policy").at(-1);
  const S: GateMark = run.gate?.step === "spec-gate" ? "wait"
    : spec?.choice === "approve" ? "ok" : spec ? "rej"
    : policy?.choice === "skip" ? "skip" : "none";
  const merge = (run.answers ?? []).filter(a => a.step === "merge-gate").at(-1);
  const M: GateMark = run.gate?.step === "merge-gate" ? "wait"
    : merge?.answer === "approve" ? "ok" : merge ? "rej"
    : run.state === "merged" ? "skip" : run.merge_reasons?.length ? "req" : "none";
  return { S, M };
}

const MARK_TITLE: Record<GateMark, string> = {
  skip: "not required", req: "required", wait: "waiting for you", ok: "approved", rej: "rejected", none: "not decided yet",
};

function GateMarks({ run }: { run: AutopilotRun }) {
  const marks = gateMarks(run);
  // a CI fix has no spec, so only its merge approval shows, kept in the M column
  const ci = run.trigger === "github-ci";
  return <span className="ap-gate-marks">{(["S", "M"] as const).map(k => ci && k === "S"
    ? <span key={k} className="ap-g-gap" />
    : <span key={k} className={`ap-g ap-g-${marks[k]}`} title={`${k === "S" ? "spec" : "merge"}: ${MARK_TITLE[marks[k]]}`}>{k}</span>)}
    {/* no flow deploys yet; the column is kept so a deploy gate has a place */}
    <span className="ap-g ap-g-skip" title="deploy: this flow has no deploy step">D</span></span>;
}

const tokens = (n: number | undefined) => n == null ? "—" : n === 0 ? "0" : n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : `${Math.round(n / 1000)}k`;

function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

const HARNESS_LABEL: Record<string, string> = { "claude-code": "Claude Code", codex: "Codex" };

// What ran a step: the harness for model steps, a script, or the owner.
function kindLabel(a: AutopilotAttempt): string {
  if (a.kind === "gate") return "your approval";
  if (a.kind === "exec") return "script";
  if (a.kind === "parallel") return "runs the reviews together";
  const who = HARNESS_LABEL[a.harness ?? ""] ?? a.harness ?? "Claude Code";
  return a.kind === "decide" ? `${who} · decides` : who;
}

function attemptStatus(a: AutopilotAttempt): "done" | "now" | "fail" | "skipped" {
  if (a.status === "started") return "now";
  if (a.exit) return "fail";
  // a step that ran nothing (tests with no test command) is not a pass
  return a.choice === "skipped" ? "skipped" : "done";
}

type RunTab = "steps" | "spec" | "changes" | "gates" | "calls" | "sandbox" | "issue";

const CI_LABEL: Record<string, string> = { pass: "Passed", fail: "Failed", timeout: "Timed out", none: "No CI here" };

// A run opened from the runs list: a header of plain chips, four tiles (what
// it touches, its approvals, tokens against the budget, the sandbox), then
// tabs. Laid out after mock X231mN3b.
function RunDetail({ id, tab: firstTab, back, onBack, onOpenTerminal }: {
  id: string; tab?: RunTab; back: string; onBack: () => void; onOpenTerminal?: (key: string) => void;
}) {
  const [run, setRun] = useState<AutopilotRunDetail | null>(null);
  const [error, setError] = useState("");
  const [picked, setTab] = useState<RunTab | null>(firstTab ?? null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const next = await autopilotApi.run(id);
        if (stopped) return;
        setRun(next);
        setError("");
        if (LIVE.includes(next.state)) timer = setTimeout(tick, POLL_MS);
      } catch (e) {
        if (!stopped) setError((e as Error).message);
      }
    };
    void tick();
    return () => { stopped = true; clearTimeout(timer); };
  }, [id, reload]);

  const crumb = <div className="ap-crumb"><button type="button" className="ap-link ap-back" onClick={onBack}>← {back}</button>
    <span>/ run <code>{id}</code></span></div>;
  if (!run) return <div className="ap-run">{crumb}<p className={error ? "ap-error" : "ap-muted"}>{error || "Loading…"}</p></div>;

  const files = run.changes?.files ?? [];
  const isCi = run.trigger === "github-ci";
  const rows = stepRows(run);
  const activity = run.activity ?? [];
  // A tab shows once it has something. A run that ended at triage built
  // nothing, so it opens on what triage said.
  const atTriage = ["declined", "needs_info"].includes(run.state);
  const shown: Record<RunTab, boolean> = {
    steps: true, spec: !!run.spec, changes: files.length > 0,
    gates: !atTriage && (isCi || !!run.spec_class), calls: true, sandbox: !atTriage, issue: true,
  };
  const tab: RunTab = picked && shown[picked] ? picked : atTriage && run.spec ? "spec" : "steps";

  return <div className="ap-run">
    {crumb}
    <header className="ap-run-head">
      <div className="ap-run-title">
        <h1>{run.item.number ? <span className="ap-num">#{run.item.number}</span> : null} {run.item.title ?? run.id}</h1>
        <RunControls run={run} onChanged={() => setReload(n => n + 1)} onOpenTerminal={onOpenTerminal} />
      </div>
      <RunMeta run={run} />
    </header>

    {run.error && <p className="ap-error" role="alert">{run.error}</p>}
    {run.state === "cancelled" && <p className="ap-warn">Cancelled{run.cancel_reason ? `: ${run.cancel_reason}` : ""}. The branch{run.pr ? " and the pull request" : ""} stay.</p>}
    {run.outcome && ["needs_info", "declined"].includes(run.state) && <p className="ap-warn">{run.state === "declined" ? (isCi ? "No fix" : "Declined at triage") : "The issue needs more information"}: {run.outcome}</p>}
    {run.pr_error && <p className="ap-error">Could not open the pull request: {run.pr_error}</p>}
    {run.pr_skipped && <p className="ap-warn">No pull request: {run.pr_skipped}.</p>}
    {run.gate && <section className="ap-gate">
      <div className="ap-gate-kind">{run.gate.step === "spec-gate" ? "Spec approval" : run.gate.step === "merge-gate" ? "Merge approval" : "Waiting for you"}</div>
      <h3>{run.gate.question || run.gate.step}</h3>
      <Why run={run} />
      {run.gate.step === "merge-gate"
        ? <MergeActions run={run} onAnswered={() => setReload(n => n + 1)} onChanges={tab !== "changes" ? () => setTab("changes") : undefined} />
        : <GateActions run={run} onAnswered={() => setReload(n => n + 1)}
          onRead={run.gate.step === "spec-gate" && tab !== "spec" ? () => setTab("spec") : undefined} />}
    </section>}

    <RunTiles run={run} />

    <div className="ap-tabs" role="tablist">
      {([["steps", "Steps", rows.filter(r => r.status !== "todo").length], ["spec", isCi ? "Cause" : "Spec", null],
        ["changes", "Changes", files.length ? `${files.length} files` : null], ["gates", "Why these gates", null],
        ["calls", "Model calls", run.calls_total || null], ["sandbox", "Sandbox", null],
        ["issue", isCi ? "Failure" : "Issue activity", isCi ? null : activity.length || null]] as const)
        .filter(([key]) => shown[key]).map(([key, label, count]) => <button key={key} type="button" role="tab" aria-selected={tab === key}
          className={tab === key ? "ap-tab-on" : ""} onClick={() => setTab(key)}>
          {label}{count ? <span className="ap-tab-count">{count}</span> : null}
        </button>)}
    </div>

    {tab === "steps" && <StepsTab run={run} rows={rows} />}
    {tab === "spec" && <SpecTab run={run} />}
    {tab === "changes" && <Changes changes={run.changes} />}
    {tab === "gates" && <GatesTab run={run} />}
    {tab === "calls" && <CallsTab run={run} />}
    {tab === "sandbox" && <SandboxTab run={run} />}
    {tab === "issue" && isCi && <div className="ap-doc-box">
      <h3>{run.item.title ?? "CI failed"}</h3>
      {run.ci_log
        ? <pre className="ap-log">{run.ci_log}</pre>
        : <p className="ap-muted">GitHub gave no log for the failed checks.</p>}
      {run.item.url && <p className="ap-small"><a href={run.item.url} target="_blank" rel="noreferrer">Open the commit on GitHub</a></p>}
    </div>}
    {tab === "issue" && !isCi && <IssueActivity run={run} />}
  </div>;
}

const github = (repo: string, path: string) => `https://github.com/${repo}/${path}`;
const clock = (ms: number) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

// One line of plain chips: state and what it is doing, then where to find
// the issue, branch and pull request, the flow, when it started and who
// labelled the issue.
function RunMeta({ run }: { run: AutopilotRunDetail }) {
  const isCi = run.trigger === "github-ci";
  const live = LIVE.includes(run.state);
  const startedDay = new Date(run.started_at).toDateString() === new Date().toDateString();
  const took = (run.ended_at ?? Date.now()) - run.started_at;
  return <div className="ap-run-meta">
    {/* an error has its own banner below */}
    <span><RunState run={run} />{!run.error && runNote(run) && <span className="ap-muted"> · {runNote(run)}</span>}</span>
    {run.item.url && <a href={run.item.url} target="_blank" rel="noreferrer">
      {isCi ? `commit ${run.item.sha?.slice(0, 7) ?? ""}` : `issue #${run.item.number ?? ""}`}</a>}
    {run.pushed
      ? <a href={github(run.repo, `tree/${run.branch}`)} target="_blank" rel="noreferrer">branch {run.branch}</a>
      : <span title="not pushed to GitHub">branch <code>{run.branch}</code> on this Mac</span>}
    {run.pr && <a href={run.pr.url} target="_blank" rel="noreferrer">PR #{run.pr.number}</a>}
    <span>flow <b>{flowTitle(run.flow.split("/").pop() ?? run.flow)}</b></span>
    <span>started {startedDay ? clock(run.started_at) : new Date(run.started_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}
      {live ? ` · ${ago(run.started_at)}` : ` · took ${duration(took / 1000)}`}</span>
    {run.item.started_by && <span>{isCi ? "pushed by" : "labelled by"} {run.item.started_by}</span>}
  </div>;
}

const MARK_LONG: Record<GateMark, string> = {
  skip: "not required", req: "will be required", wait: "waiting for you", ok: "approved", rej: "rejected", none: "not decided yet",
};

function RunTiles({ run }: { run: AutopilotRunDetail }) {
  const c = run.classification;
  const marks = gateMarks(run);
  const budget = (run.budget_m ?? 0) * 1e6;
  const live = LIVE.includes(run.state);
  const merger = run.handoff ? run.handoff.name : null;
  return <section className="ap-tiles">
    <div className="ap-tile"><div className="ap-tile-lbl">Classification</div>
      {c ? <>
        <Matrix c={c} />
        <div className="ap-sub">{[...(c.surfaces ?? []), ...(c.ai && c.ai !== "deterministic" ? ["AI behaviour"] : [])].join(" · ")} · regression: {c.regression?.level ?? "—"} · security: {c.security?.level ?? "—"}</div>
      </> : <div className="ap-tile-val ap-muted">{run.state === "needs_info" ? "triage asked questions" : "not classified yet"}</div>}
    </div>
    <div className="ap-tile"><div className="ap-tile-lbl">Approvals</div>
      <div className="ap-gaterow">
        {run.trigger !== "github-ci" && <div><span className={`ap-g ap-g-${marks.S}`}>S</span>Spec: {MARK_LONG[marks.S]}</div>}
        <div><span className={`ap-g ap-g-${marks.M}`}>M</span>Merge: {merger ? `handed to ${merger}` : MARK_LONG[marks.M]}</div>
        <div><span className="ap-g ap-g-skip">D</span>Deploy: not in this flow</div>
      </div>
    </div>
    <div className="ap-tile"><div className="ap-tile-lbl">Tokens</div>
      <div className="ap-tile-val">{tokens(run.tokens)}{budget ? <span className="ap-sub"> of {run.budget_m}M</span> : null}</div>
      {budget > 0 && <div className="ap-meter"><i style={{ width: `${Math.min(100, ((run.tokens ?? 0) / budget) * 100)}%` }} /></div>}
      <div className="ap-sub">counted by the model proxy, cache reads at a tenth</div>
    </div>
    <div className="ap-tile"><div className="ap-tile-lbl">Sandbox</div>
      <div className="ap-tile-val ap-mono">{run.sandbox ?? "—"}</div>
      <div className="ap-sub">Docker on this Mac{run.sandboxes?.length ? ` (${run.sandboxes.at(-1)!.runtime})` : ""} · {!live ? "removed" : run.state === "waiting_gate" || run.stage ? "stopped while it waits" : "running"}</div>
    </div>
  </section>;
}

type StepRow =
  | { kind: "attempt"; status: "done" | "now" | "fail" | "skipped" | "gate"; attempt: AutopilotAttempt; index: number }
  | { kind: "stage"; status: Bar; step: string }
  | { kind: "todo"; status: "todo"; step: string };

const STEP_TITLE: Record<string, string> = {
  pr: "open pull request", ci: "wait for CI", "merge-gate": "merge approval", merging: "merge", handoff: "hand to an agent",
};

// Every step the run took, then the server's delivery stages, then what is
// still to come, greyed.
function stepRows(run: AutopilotRunDetail): StepRow[] {
  const live = LIVE.includes(run.state);
  const rows: StepRow[] = run.attempts.map((attempt, index) => ({ kind: "attempt", attempt, index,
    status: run.state === "waiting_gate" && attempt.status === "started" && attempt.kind === "gate" ? "gate" : attemptStatus(attempt) }));
  const plan = run.plan ?? [];
  const flow = plan.filter(s => !DELIVERY_STEPS.includes(s));
  const seen = new Set(run.attempts.map(a => a.step));
  const delivery = plan.filter(s => DELIVERY_STEPS.includes(s)).map(step => ({ step, status: deliveryBar(run, step) }));
  const flowDone = delivery.some(d => d.status !== "todo");
  if (live && !flowDone) {
    const last = Math.max(-1, ...run.attempts.map(a => flow.indexOf(a.step)));
    for (const step of flow.slice(last + 1)) if (!seen.has(step)) rows.push({ kind: "todo", status: "todo", step });
  }
  for (const d of delivery) {
    if (d.status !== "todo") rows.push({ kind: "stage", status: d.status, step: d.step });
    else if (live) rows.push({ kind: "todo", status: "todo", step: d.step });
  }
  return rows;
}

const ROW_ICON: Record<string, string> = { done: "", now: "now", fail: "fail", skipped: "skipped", skip: "skipped", gate: "gate", todo: "todo" };

function StepsTab({ run, rows }: { run: AutopilotRunDetail; rows: StepRow[] }) {
  const [picked, setPicked] = useState<number | null>(null);
  const [reading, setReading] = useState<AutopilotAttempt | null>(null);
  if (rows.length === 0) return <p className="ap-muted">{LIVE.includes(run.state)
    ? "No step has started yet. The sandbox is being created and the repository cloned."
    : "The run ended before its first step started."}</p>;
  const latest = rows.reduce((at, r, i) => r.status === "todo" ? at : i, 0);
  const shown = picked != null && rows[picked]?.status !== "todo" ? picked : latest;
  const row = rows[shown];
  const times = stageTimes(run);
  return <div className="ap-split">
    <ol className="ap-attempts">{rows.map((r, i) => {
      const name = r.kind === "attempt" ? r.attempt.step : STEP_TITLE[r.step] ?? stepName(r.step);
      const next = rows[i + 1];
      // a failed step followed by more work: the flow looped back to fix it
      const loop = r.status === "fail" && next && next.status !== "todo"
        ? <li className="ap-loopnote">↺ {r.kind === "stage" && r.step === "ci" ? "CI failed → fix CI" : `${name} failed → back to ${next.kind === "attempt" ? next.attempt.step : stepName(next.step)}`}</li> : null;
      return <Fragment key={i}><li className={r.status === "todo" ? "ap-todo" : ""}>
        <button type="button" className={i === shown ? "ap-sel" : ""} disabled={r.status === "todo"} onClick={() => setPicked(i)}>
          <i className={`ap-ic ap-ic-${ROW_ICON[r.status] || "done"}`} />
          <span className="ap-att-main">
            <span className="ap-att-name">{name}
              {r.kind === "attempt" && r.attempt.attempt > 1 ? <span className="ap-att-n">attempt {r.attempt.attempt}</span> : null}
              <span className="ap-att-kind">{r.kind === "attempt" ? kindLabel(r.attempt) : r.step === "merge-gate" ? "your approval" : r.kind === "stage" ? "App" : ""}</span></span>
            {r.kind === "attempt" && <span className={`ap-att-out${r.attempt.exit ? " ap-att-bad" : ""}`}>{firstLine(r.attempt)}</span>}
            {r.kind === "stage" && <span className={`ap-att-out${r.status === "fail" ? " ap-att-bad" : ""}`}>{stageLine(run, r.step)}</span>}
          </span>
          <span className="ap-att-time">{r.kind === "attempt" && r.attempt.started_at
            ? duration((r.attempt.finished_at ?? Date.now() / 1000) - r.attempt.started_at)
            : r.kind === "stage" && times[r.step] ? clock(times[r.step]) : ""}</span>
        </button>
      </li>{loop}</Fragment>;
    })}</ol>
    {row.kind === "attempt" && <section className="ap-panel">
      <h3>{row.attempt.step}{row.attempt.attempt > 1 ? ` · attempt ${row.attempt.attempt}` : ""}</h3>
      <div className="ap-meta">
        {kindLabel(row.attempt)}
        {row.attempt.started_at ? ` · ${new Date(row.attempt.started_at * 1000).toLocaleTimeString()}` : ""}
        {row.attempt.started_at ? ` · ${duration((row.attempt.finished_at ?? Date.now() / 1000) - row.attempt.started_at)}` : ""}
        {row.attempt.choice ? ` · chose ${row.attempt.choice}` : ""}
        {row.attempt.exit ? ` · exit ${row.attempt.exit}` : ""}
        {run.loops[row.attempt.step] ? ` · looped back ${run.loops[row.attempt.step]}×` : ""}
      </div>
      {row.attempt.reason
        ? <div className="ap-doc" dangerouslySetInnerHTML={{ __html: modelHtml(row.attempt.reason) }} />
        : <p className="ap-muted">{row.attempt.status === "started" ? "Still running." : "This step left no summary."}</p>}
      {(row.attempt.kind === "run" || row.attempt.kind === "decide") && row.attempt.status !== "started" &&
        <div><Button size="sm" variant="ghost" onClick={() => setReading(row.attempt)}>Full transcript</Button></div>}
    </section>}
    {row.kind === "stage" && <StagePanel run={run} step={row.step} at={times[row.step]} />}
    {reading && <TranscriptDialog runId={run.id} attempt={reading} onClose={() => setReading(null)} />}
  </div>;
}

// When each delivery stage began, from the run's stage log (#610). The merge
// gate's time is when the server asked.
function stageTimes(run: AutopilotRun): Record<string, number> {
  const out: Record<string, number> = {};
  for (const e of run.stages ?? []) out[e.stage === "merged" ? "merging-done" : e.stage] ??= e.at;
  if (run.handoff) out.handoff ??= run.handoff.asked_at;
  return out;
}

function stageLine(run: AutopilotRunDetail, step: string): string {
  switch (step) {
    case "pr": return run.pr ? `#${run.pr.number} into ${run.pr.base}` : run.pr_error ?? "";
    case "ci": return run.stage === "fixing-ci" ? "fixing CI" : run.stage === "ci" ? "waiting for checks"
      : `${CI_LABEL[run.ci ?? ""] ?? "not checked"}${run.ci_fixes ? ` · fixed ${run.ci_fixes}×` : ""}`;
    case "merge-gate": {
      if (run.gate?.step === "merge-gate") return "waiting for you";
      const a = (run.answers ?? []).filter(x => x.step === "merge-gate").at(-1);
      return a ? `${a.answer === "approve" ? "approved" : "rejected"} by ${a.by === "owner" ? "you" : a.by}` : "not required";
    }
    case "merging": return run.state === "merged" ? `merged${run.merged_sha ? ` at ${run.merged_sha.slice(0, 7)}` : ""}` : "merging";
    case "handoff": return run.handoff?.sent_at ? `sent to ${run.handoff.name}` : `sending to ${run.handoff?.name ?? "the agent"}`;
  }
  return "";
}

function StagePanel({ run, step, at }: { run: AutopilotRunDetail; step: string; at?: number }) {
  const kv = (pairs: [string, ReactNode][]) => <dl className="ap-kv">{pairs.map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>)}</dl>;
  let body: ReactNode = null;
  if (step === "pr") body = kv([
    ["Pull request", run.pr ? <a href={run.pr.url} target="_blank" rel="noreferrer">#{run.pr.number}</a> : run.pr_error ?? "not opened"],
    ["Into", run.pr?.base ?? "—"],
    ["Body", "built from the run: the spec, classification, approvals and review findings"],
    ["Opened by", "The app, outside the sandbox; the sandbox never held a GitHub token"]]);
  if (step === "ci") body = <>
    {kv([
      ["Result", stageLine(run, "ci")],
      ["Commit", run.ci_head ? <code>{run.ci_head.slice(0, 7)}</code> : "—"],
      ["While waiting", "the sandbox is stopped; the app reads the checks on the pull request's head"]])}
    {(run.ci_checks ?? []).length > 0 && <div className="ap-table-wrap ap-checks"><table className="ap-table">
      <thead><tr><th>Check</th><th>Result</th></tr></thead>
      <tbody>{run.ci_checks!.map((c, i) => <tr key={i}>
        <td>{c.url?.startsWith("https://") ? <a href={c.url} target="_blank" rel="noreferrer">{c.name}</a> : c.name}</td>
        <td className={`ap-check-${checkTone(c.state)}`}>{c.state.replace("_", " ")}</td>
      </tr>)}</tbody>
    </table></div>}
  </>;
  if (step === "merge-gate") {
    const a = (run.answers ?? []).filter(x => x.step === "merge-gate").at(-1);
    body = kv([
      ["Answer", stageLine(run, "merge-gate")],
      ...(a ? [["At", new Date(a.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })] as [string, ReactNode]] : []),
      ["Required because", run.merge_reasons?.length ? run.merge_reasons.join("; ") : "no rule; merges are not approved automatically"],
      ["Approval", "Touch ID on this Mac, for this pull request and commit only"]]);
  }
  if (step === "merging") body = kv([
    ["Result", stageLine(run, "merging")],
    ["Rule", "merges only the commit CI passed on; branch protection still applies"]]);
  if (step === "handoff") body = kv([
    ["Agent", run.handoff?.name ?? "—"],
    ["Asked", run.handoff ? new Date(run.handoff.asked_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "—"],
    ["Result", run.handoff?.sent_at ? "in the agent's inbox; it reviews and merges the pull request" : "being sent"]]);
  return <section className="ap-panel">
    <h3>{STEP_TITLE[step] ?? stepName(step)}</h3>
    <div className="ap-meta">{step === "merge-gate" ? "your approval" : "App"}{at ? ` · ${new Date(at).toLocaleTimeString()}` : ""}</div>
    {body}
  </section>;
}

// The spec is kept on this Mac in the run's clone (git ignores it) and goes
// into the pull request's body; this tab links there. Until a pull request
// exists the text is the only copy, so it shows open.
function SpecTab({ run }: { run: AutopilotRunDetail }) {
  const isCi = run.trigger === "github-ci";
  if (!run.spec) return <p className="ap-muted">{isCi ? "Triage has not written the cause yet." : run.state === "needs_info" ? "No spec: triage asked questions instead." : "This run wrote no spec."}</p>;
  return <div className="ap-changes">
    <div className="ap-panel">
      <h3>{isCi ? "Cause" : "Spec"}</h3>
      <ul className="ap-links">
        {run.pr
          ? <li><a href={run.pr.url} target="_blank" rel="noreferrer">In the body of pull request #{run.pr.number}</a></li>
          : <li>Goes into the pull request's body when the run opens it.</li>}
        {run.spec_path && <li>On this Mac: <code>{run.spec_path}</code> in the run's clone</li>}
      </ul>
    </div>
    <details className="ap-spec-text" open={!run.pr}>
      <summary>{run.pr ? "Show the text here" : "The text"}</summary>
      <div className="ap-doc ap-doc-box" dangerouslySetInnerHTML={{ __html: modelHtml(run.spec) }} />
    </details>
  </div>;
}

// What the run posted on the issue, with times. Runs from before the log
// was kept list only which comments they posted.
function IssueActivity({ run }: { run: AutopilotRunDetail }) {
  const activity = run.activity ?? [];
  const posted = Object.entries(run.comments ?? {});
  return <div className="ap-panel ap-narrow">
    {activity.length > 0
      ? <ul className="ap-events">{activity.map((e, i) => <li key={i}>
        <span>{clock(e.at)}</span>
        <span>{run.item.url && run.comments?.[e.kind]
          ? <a href={`${run.item.url}#issuecomment-${run.comments[e.kind]}`} target="_blank" rel="noreferrer"><b>Autopilot</b> commented</a>
          : <b>Autopilot</b>}: {e.text}</span>
      </li>)}</ul>
      : posted.length > 0
        ? <ul className="ap-posted">{posted.map(([kind, cid]) => <li key={kind}>
          {run.item.url && cid ? <a href={`${run.item.url}#issuecomment-${cid}`} target="_blank" rel="noreferrer">{COMMENT_LABEL[kind] ?? kind}</a> : COMMENT_LABEL[kind] ?? kind}
        </li>)}</ul>
        : <p className="ap-muted">Nothing posted yet. The run comments when it starts, waits for you, opens or merges its pull request, and ends.</p>}
    <p className="ap-muted ap-small">Status goes to the issue as comments. Approvals are never read from issue or pull request comments.
      {run.item.url && <> <a href={run.item.url} target="_blank" rel="noreferrer">Open the issue</a></>}</p>
    {run.issue_body && <details className="ap-spec-text"><summary>The issue as the run read it</summary>
      <div className="ap-doc ap-doc-box" dangerouslySetInnerHTML={{ __html: modelHtml(run.issue_body) }} /></details>}
  </div>;
}

const CLASS_ROWS: [string, (c: Classification) => string][] = [
  ["surfaces", c => (c.surfaces ?? []).join(", ") || "—"],
  ["user visible", c => c.user_visible == null ? "—" : c.user_visible ? "yes" : "no"],
  ["regression", c => [c.regression?.level, (c.regression?.features ?? []).join(", ")].filter(Boolean).join(": ") || "—"],
  ["security", c => [c.security?.level, (c.security?.areas ?? []).join(", ")].filter(Boolean).join(": ") || "—"],
  ["AI", c => (c.ai ?? "—").replace("_", " ")],
  ["data", c => c.data ?? "—"],
  ["size", c => c.size ?? "—"],
];
const RULE_FIELD: Record<string, string> = { security: "security", data: "data", AI: "ai" };

const ORDER_OF: Record<string, string[]> = {
  regression: ["none", "contained", "broad"], security: ["none", "touches"], ai: ["deterministic", "model_dependent"],
  size: ["small", "medium", "large"],
};
const higher = (field: string, a?: string, b?: string) => {
  const order = ORDER_OF[field] ?? [];
  return order.indexOf(b ?? "") > order.indexOf(a ?? "") ? b : a ?? b;
};

// The reading the policy used: the higher of the spec's and the review's in
// each field, raised by any path rule that matched (as policy.py combines them).
function used(spec: Classification, diff: Classification | null | undefined, hits: { field: string; path: string }[]): Classification {
  const d = diff ?? {};
  const c: Classification = {
    surfaces: [...new Set([...(spec.surfaces ?? []), ...(d.surfaces ?? [])])],
    user_visible: !!(spec.user_visible || d.user_visible),
    regression: higher("regression", spec.regression?.level, d.regression?.level) === d.regression?.level && d.regression ? d.regression : spec.regression,
    security: higher("security", spec.security?.level, d.security?.level) === d.security?.level && d.security ? d.security : spec.security,
    ai: higher("ai", spec.ai, d.ai),
    data: spec.data && spec.data !== "none" ? spec.data : d.data ?? spec.data,
    size: higher("size", spec.size, d.size),
  };
  for (const h of hits) {
    if (h.field === "security") c.security = { level: "touches", areas: [...new Set([...(c.security?.areas ?? []), "path rule"])] };
    if (h.field === "ai") c.ai = "model_dependent";
    if (h.field === "data" && (!c.data || c.data === "none")) c.data = "schema";
  }
  return c;
}

// What the policy read and what it decided: the spec's classification, the
// security review's reading of the diff, the path rules that matched, and
// the highest of the three, which is what the policy used.
function GatesTab({ run }: { run: AutopilotRunDetail }) {
  if (run.trigger === "github-ci") return <p className="ap-muted">A CI fix has no spec gate, and always asks you before it merges.</p>;
  if (!run.spec_class) return <p className="ap-muted">No classification yet: the run has not written its spec.</p>;
  const specGate = run.attempts.filter(a => a.step === "spec-policy").at(-1);
  const hits = run.path_hits ?? [];
  const top = used(run.spec_class, run.diff_class, hits);
  return <div className="ap-changes">
    <div className="ap-table-wrap"><table className="ap-table">
      <thead><tr><th>Field</th><th>Spec</th><th>Security review (diff)</th><th>Path rules</th><th>Used (highest)</th></tr></thead>
      <tbody>{CLASS_ROWS.map(([name, show]) => {
        const field = RULE_FIELD[name];
        const matched = field ? hits.filter(h => h.field === field).map(h => h.path) : [];
        const spec = show(run.spec_class!);
        const diff = run.diff_class ? show(run.diff_class) : "not reviewed yet";
        const best = show(top);
        return <tr key={name}><td>{name}</td><td>{spec}</td>
          <td>{diff}</td>
          <td>{matched.length ? matched.map(p => <code key={p}>{p}</code>) : field ? "none" : "—"}</td>
          <td className={best !== spec ? "ap-higher" : ""}>{best}</td></tr>;
      })}</tbody>
    </table></div>
    <div className="ap-row2">
      <div className="ap-panel"><h3>Spec approval</h3><p className="ap-muted">{specGate ? specGate.reason : "Not decided yet."}</p></div>
      <div className="ap-panel"><h3>Merge approval</h3><p className="ap-muted">{run.merge_reasons == null ? "Decided after CI passes."
        : run.merge_reasons.length ? `Required: ${run.merge_reasons.join("; ")}.` : "No rule requires it."}</p></div>
    </div>
    <p className="ap-muted ap-small">A script, not a model, decides these from the highest value in each field. It can add an approval, never remove one. The issue text never reaches the path rules.</p>
  </div>;
}

const COMMENT_LABEL: Record<string, string> = {
  started: "Started", "spec-gate": "Waiting for the spec approval", "merge-gate": "Waiting for the merge approval",
  pr: "Opened the pull request", merged: "Merged", failed: "Ended without a fix", needs_info: "Asked for more information",
  declined: "Declined the issue", rejected: "Spec rejected", ended: "Merge not approved", cancelled: "Cancelled",
};

const CHECK_TONE: Record<string, string> = {
  success: "ok", failure: "bad", error: "bad", timed_out: "bad", cancelled: "bad", action_required: "bad",
};
const checkTone = (state: string) => CHECK_TONE[state] ?? "soft";

// Which step made a call: the harness step running at its time (a step a
// script runs, or one that only groups others, calls no model). The two
// review steps run side by side, so a call then names both.
function callStep(run: AutopilotRunDetail, call: ModelCall): string {
  const at = run.attempts.filter(a => a.harness && a.started_at != null && a.started_at <= call.ts && (a.finished_at == null || call.ts <= a.finished_at + 1));
  return at.map(a => `${stepName(a.step)}${a.attempt > 1 ? ` #${a.attempt}` : ""}`).join(" ‖ ") || "—";
}

const count = (n?: number) => (n ?? 0).toLocaleString();

function CallsTab({ run }: { run: AutopilotRunDetail }) {
  const calls = run.calls ?? [];
  const total = run.calls_total ?? calls.length;
  const live = LIVE.includes(run.state) && run.state !== "waiting_gate";
  if (!calls.length) return <p className="ap-muted">{live
    ? "No model calls saved yet. A sandbox's calls are saved when it stops: at a gate, or when the flow's steps end."
    : "No model calls were saved for this run. Older runs did not keep them."}</p>;
  return <div className="ap-changes">
    <div className="ap-table-wrap"><table className="ap-table ap-calls">
      <thead><tr><th>Time</th><th>Step</th><th>Model</th><th className="ap-num-col">Input</th><th className="ap-num-col">Cache read</th>
        <th className="ap-num-col">Output</th><th className="ap-num-col">Charged</th><th>Status</th></tr></thead>
      <tbody>{calls.map((c, i) => <tr key={i}>
        <td>{new Date(c.ts * 1000).toLocaleTimeString()}</td>
        <td>{callStep(run, c)}</td>
        <td className="ap-mono">{c.model ?? "—"}</td>
        <td className="ap-num-col">{c.allowed ? count(c.input) : ""}</td>
        <td className="ap-num-col">{c.allowed ? count(c.cache_read) : ""}</td>
        <td className="ap-num-col">{c.allowed ? count(c.output) : ""}</td>
        <td className="ap-num-col">{c.allowed ? count(c.charged) : ""}</td>
        <td className={c.allowed && c.status === 200 ? "" : "ap-check-bad"}>{c.allowed ? c.status ?? "cut off" : `refused: ${(c.why ?? "").replace(/_/g, " ")}`}</td>
      </tr>)}</tbody>
    </table></div>
    <p className="ap-muted ap-small">{total > calls.length ? `The latest ${calls.length} of ${total.toLocaleString()} calls. ` : ""}
      Every call went through the model proxy with this run's token; the sandbox never held a key. Cache reads count at a tenth.
      {live ? " Calls in the running sandbox appear when it stops." : ""}</p>
  </div>;
}

const RUNTIME_LABEL: Record<string, string> = {
  runsc: "gVisor (runsc)",
  runc: "runc: Docker Desktop has no gVisor, so the kernel is shared with other containers",
};

function SandboxTab({ run }: { run: AutopilotRunDetail }) {
  const boxes = run.sandboxes ?? [];
  const spec = run.sandbox_spec;
  const runtime = boxes.at(-1)?.runtime;
  const when = (ms: number) => new Date(ms).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  return <div className="ap-row2">
    <div className="ap-panel"><h3>Settings</h3>
      <dl className="ap-kv">
        <dt>Run host</dt><dd>this Mac, Docker</dd>
        <dt>Runtime</dt><dd>{runtime ? RUNTIME_LABEL[runtime] ?? runtime : "—"}</dd>
        <dt>User</dt><dd>non-root (uid 1000) · every capability dropped · no new privileges</dd>
        {spec && <><dt>Image</dt><dd><code>{spec.image}</code></dd>
          <dt>Limits</dt><dd>{spec.cpus} CPU · {spec.memory.replace(/g$/, " GB")} memory · {spec.pids.toLocaleString()} processes</dd></>}
        <dt>Network</dt><dd>its own internal network, shared only with the model proxy: no internet, no GitHub</dd>
        <dt>Files</dt><dd>the run's clone{run.clone_path ? <> at <code>{run.clone_path}</code></> : null}</dd>
      </dl>
    </div>
    <div className="ap-panel"><h3>Sandboxes</h3>
      {boxes.length
        ? <ul className="ap-events">{boxes.map((b, i) => <li key={i}>
          <span>{clock(b.started_at)}</span>
          <span><code>{b.name}</code> started{b.ended_at ? `, removed after ${duration((b.ended_at - b.started_at) / 1000)}` : ", running"}
            <span className="ap-muted"> · {when(b.started_at)}</span></span>
        </li>)}</ul>
        : <p className="ap-muted">No record. Older runs kept only the last sandbox's name{run.sandbox ? <>: <code>{run.sandbox}</code></> : null}.</p>}
      <p className="ap-muted ap-small">A run gets a new sandbox when it starts and after each approval. It is removed while the run waits for you or for CI.</p>
    </div>
  </div>;
}

// Cancel stops a run that is going or waiting; Rerun starts an ended one again
// from a step it reached.
function RunControls({ run, onChanged, onOpenTerminal }: {
  run: AutopilotRunDetail; onChanged: () => void; onOpenTerminal?: (key: string) => void;
}) {
  const [asking, setAsking] = useState<"cancel" | "rerun" | "open" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const live = ["starting", "running", "waiting_gate"].includes(run.state);
  const reached = run.rerun_steps ?? [];
  const [step, setStep] = useState(reached[reached.length - 1] ?? "");
  async function act(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await work();
      setAsking(null);
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const canRerun = (!live || run.state === "waiting_gate") && run.state !== "merged" && reached.length > 0;
  const canCancel = live && run.stage !== "merging";
  // only once the run has ended: a step reads the clone while it runs, and the
  // next one after a gate
  const canOpen = !live && !!run.clone_path && !!onOpenTerminal;
  if (!canRerun && !canCancel && !canOpen) return null;
  return <div className="ap-run-actions">
    {!asking && error && <p className="ap-error-text">{error}</p>}
    {canOpen && <Button size="sm" variant="ghost" onClick={() => setAsking("open")}>Open in a terminal</Button>}
    {canRerun && <Button size="sm" variant="ghost" onClick={() => setAsking("rerun")}>Rerun from step…</Button>}
    {canCancel && <Button size="sm" variant="danger" onClick={() => setAsking("cancel")}>Cancel run</Button>}
    {asking === "open" && <Modal title="Open a shell in this run's code?" onClose={() => setAsking(null)}>
      <p className="ap-muted ap-lead">An agent wrote this code, and the shell runs outside the sandbox. Files such as <code>.envrc</code>, tool configs or a nested <code>.git/config</code> can run commands when you use git or other tools there.</p>
      {error && <p className="ap-error-text">{error}</p>}
      <div className="ap-foot">
        <Button variant="ghost" onClick={() => setAsking(null)}>Cancel</Button>
        <Button disabled={busy} onClick={() => void act(async () => {
          const { session_key } = await api.launch({ command: "zsh", runtime: "generic", cwd: run.clone_path!, name: `run ${run.id}`, in_terminal: false });
          onOpenTerminal!(session_key);
        })}>Open shell</Button>
      </div>
    </Modal>}
    {asking === "cancel" && <Modal title="Cancel this run?" onClose={() => setAsking(null)}>
      <p className="ap-muted ap-lead">The current step stops and the sandbox is removed. The branch <code>{run.branch}</code>{run.pr ? ` and pull request #${run.pr.number}` : ""} stay.</p>
      {error && <p className="ap-error-text">{error}</p>}
      <div className="ap-foot">
        <Button variant="ghost" onClick={() => setAsking(null)}>Keep running</Button>
        <Button variant="danger" disabled={busy} onClick={() => void act(() => autopilotApi.cancel(run.id))}>Cancel run</Button>
      </div>
    </Modal>}
    {asking === "rerun" && <Modal title="Rerun from a step" onClose={() => setAsking(null)}>
      <p className="ap-muted ap-lead">Steps before it keep their outputs. A new sandbox starts from the branch as it is.</p>
      <label className="ap-field"><span>Start again at</span>
        <select style={inputStyle} value={step} onChange={e => setStep(e.target.value)}>
          {reached.map(s => <option key={s} value={s}>{s}</option>)}
        </select></label>
      {error && <p className="ap-error-text">{error}</p>}
      <div className="ap-foot">
        <Button variant="ghost" onClick={() => setAsking(null)}>Cancel</Button>
        <Button disabled={busy || !step} onClick={() => void act(() => autopilotApi.rerun(run.id, step))}>Rerun</Button>
      </div>
    </Modal>}
  </div>;
}

// A step's tool calls and messages, as plain text: they are the model's and
// the tools' words.
function TranscriptDialog({ runId, attempt, onClose }: { runId: string; attempt: AutopilotAttempt; onClose: () => void }) {
  const [seen, setSeen] = useState<AutopilotTranscript | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    autopilotApi.transcript(runId, attempt.step, attempt.attempt).then(setSeen).catch(e => setError((e as Error).message));
  }, [runId, attempt.step, attempt.attempt]);
  return <Modal title={`Transcript · ${attempt.step}${attempt.attempt > 1 ? ` · attempt ${attempt.attempt}` : ""}`} onClose={onClose} width={820}>
    <p className="ap-muted ap-lead">Collected from the sandbox. Each step is a fresh {kindLabel(attempt).split(" ·")[0]} process with no memory of earlier steps.</p>
    {error ? <p className="ap-error-text">{error}</p> : !seen ? <p className="ap-muted">Loading…</p>
      : !seen.kept ? <p className="ap-muted">No transcript was kept for this step; runs from before transcripts were kept have none.</p>
      : <ol className="ap-transcript">
        {seen.cut && <li className="ap-tr-note">Earlier lines are not shown.</li>}
        {seen.events.map((e, i) => <li key={i} className={`ap-tr-${e.kind}${e.error ? " ap-tr-bad" : ""}`}>
          {e.kind === "tool" ? <><b>{e.name}</b> {e.text}</> : e.text}
        </li>)}
      </ol>}
    <div className="ap-foot"><Button variant="ghost" onClick={onClose}>Close</Button></div>
  </Modal>;
}

function firstLine(a: AutopilotAttempt): string {
  if (a.status === "started") return "running…";
  const line = (a.reason ?? "").split("\n").find(l => l.trim()) ?? "";
  // markdown marks only: underscores inside names (CLOSE_TIMEOUT) are text
  return line.replace(/[*`#]|(^|\s)_+|_+(?=\s|$)/g, "$1").trim() || (a.choice ? `chose ${a.choice}` : "");
}

function Changes({ changes }: { changes: AutopilotChanges | null }) {
  if (!changes) return <p className="ap-muted">The run's clone is gone, so its change can't be shown.</p>;
  if (changes.files.length === 0) return <p className="ap-muted">The run changed no files.</p>;
  const added = changes.files.reduce((n, f) => n + f.added, 0);
  const removed = changes.files.reduce((n, f) => n + f.removed, 0);
  const patches = changes.patch.split(/^(?=diff --git )/m).filter(Boolean);
  return <div className="ap-changes">
    <div className="ap-table-wrap"><table className="ap-table">
      <thead><tr><th>{changes.files.length} files</th><th className="ap-num-col"><span className="ap-add">+{added}</span> <span className="ap-del">−{removed}</span></th></tr></thead>
      <tbody>{changes.files.map(f => <tr key={f.path}>
        <td className="ap-mono">{f.path}</td>
        <td className="ap-mono ap-num-col">{f.binary ? "binary" : <><span className="ap-add">+{f.added}</span> <span className="ap-del">−{f.removed}</span></>}</td>
      </tr>)}</tbody>
    </table></div>
    {patches.map(p => {
      const lines = p.replace(/\n$/, "").split("\n");
      const path = /^diff --git a\/(.*) b\//.exec(lines[0])?.[1] ?? lines[0];
      return <div key={path} className="ap-diff">
        <header className="ap-mono">{path}</header>
        <pre>{lines.slice(1).filter(l => !/^(index |--- |\+\+\+ |new file|deleted file)/.test(l)).map((l, i) =>
          <span key={i} className={l.startsWith("@@") ? "ap-dh" : l.startsWith("+") ? "ap-da" : l.startsWith("-") ? "ap-dd" : undefined}>{l || " "}</span>)}</pre>
      </div>;
    })}
    {changes.cut && <p className="ap-muted">The diff is cut at 400 KB. The branch has the rest.</p>}
  </div>;
}

function RunOnceDialog({ entry, onClose, onStarted }: { entry: AutopilotEntry; onClose: () => void; onStarted: () => void }) {
  const [issue, setIssue] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const ci = entry.triggers["github-ci"];
  async function start() {
    setBusy(true);
    try {
      await autopilotApi.runOnce(entry.id, ci ? undefined : Number(issue.replace(/^#/, "")));
      onStarted();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  if (ci) return <Modal title={`Run ${entry.name} once`} onClose={onClose}>
    <p className="ap-muted">Fixes CI on <code>{ci.branch}</code> if it failed on the newest commit there.</p>
    {error && <p className="ap-error-text">{error}</p>}
    <div className="ap-foot">
      <Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void start()} disabled={busy}>Start</Button>
    </div>
  </Modal>;
  return <Modal title={`Run ${entry.name} once`} onClose={onClose}>
    <label className="ap-field"><span>Issue number in {issueRepo(entry)}</span>
      <input style={inputStyle} value={issue} onChange={e => setIssue(e.target.value)} placeholder="#42" autoFocus
        onKeyDown={e => { if (e.key === "Enter" && issue.trim()) void start(); }} /></label>
    {error && <p className="ap-error-text">{error}</p>}
    <div className="ap-foot">
      <Button variant="ghost" onClick={onClose}>Cancel</Button>
      <Button onClick={() => void start()} disabled={busy || !issue.trim()}>Start</Button>
    </div>
  </Modal>;
}

const issueRepo = (entry: AutopilotEntry) => entry.issue_repo || entry.repo;

// Another autopilot that would pick up the same issue: same issue repository
// and a shared label (no labels means every issue).
function labelClash(others: AutopilotEntry[], self: string | undefined, repo: string, labels: string[]) {
  for (const other of others) {
    const theirs = other.triggers["github-issue"]?.labels;
    if (other.id === self || !theirs || issueRepo(other) !== repo) continue;
    const shared = !labels.length || !theirs.length ? labels[0] ?? theirs[0] ?? "every issue" : labels.find(l => theirs.includes(l));
    if (shared) return { name: other.name, repo, label: shared };
  }
  return null;
}

const defaultSettings = (kind: TriggerType): TriggerSettings =>
  kind === "github-issue" ? { labels: ["autopilot"] } : kind === "github-ci" ? { branch: "main" } : {};

const emptyDraft = (flow: AutopilotFlow, overview: AutopilotOverview): AutopilotDraft => {
  const first = flow.triggers.find(k => overview.triggers[k]?.available);
  return {
    flow: flow.id, name: "", workspace: "", repo: "", issue_repo: "",
    triggers: first ? { [first]: defaultSettings(first) } : {},
    approvals: { spec_on_visible: true }, budget_m: 5, max_runs: 2, test_command: "",
    auto_merge: "off", paths: overview.defaults?.path_rules ?? [], merge_by: "autopilot",
  };
};

// An autopilot saved before the one path box: its three boxes together, or
// the defaults when all three were empty.
function legacyPaths(entry: AutopilotEntry, overview: AutopilotOverview): string[] {
  const old = [...new Set(Object.values(entry.rules ?? {}).flat())];
  return old.length ? old : overview.defaults?.path_rules ?? [];
}

// From a workspace's Flows tab, `workspace` fixes the workspace and
// `repoChoices` (its repositories) is the whole repo list.
function SetupDialog({ overview, flow, editing, workspace, repoChoices, onClose, onSaved }: {
  overview: AutopilotOverview; flow: AutopilotFlow; editing: AutopilotEntry | null;
  workspace?: string; repoChoices?: string[]; onClose: () => void; onSaved: () => void;
}) {
  const [step, setStep] = useState<"triggers" | "confirm">("triggers");
  const [draft, setDraft] = useState<AutopilotDraft>(editing ? {
    flow: editing.flow, name: editing.name, workspace: editing.workspace ?? "", repo: editing.repo,
    issue_repo: issueRepo(editing) === editing.repo ? "" : issueRepo(editing), triggers: editing.triggers,
    approvals: { spec_on_visible: editing.approvals.spec_on_visible }, budget_m: editing.budget_m, max_runs: editing.max_runs,
    test_command: editing.test_command ?? "",
    auto_merge: editing.auto_merge === "on" ? "on" : "off", paths: editing.paths ?? legacyPaths(editing, overview),
    merge_by: editing.merge_by ?? "autopilot", merge_agent: editing.merge_agent,
  } : { ...emptyDraft(flow, overview), workspace: workspace ?? "" });
  const [pathsText, setPathsText] = useState(draft.paths.join("\n"));
  const [found, setFound] = useState<{ candidates: { command: string; source: string }[]; note: string } | null>(null);
  const [checking, setChecking] = useState(false);
  const [agents, setAgents] = useState<{ session_id: string; name: string }[]>([]);
  const [repos, setRepos] = useState<string[] | null>(null);
  const [workspaces, setWorkspaces] = useState<string[]>([]);
  const [labelsText, setLabelsText] = useState((editing?.triggers["github-issue"]?.labels ?? ["autopilot"]).join(", "));
  const [error, setError] = useState("");
  // A save refused because the code repository is empty; shown under that field until the repository changes.
  const [repoError, setRepoError] = useState("");
  const [busy, setBusy] = useState(false);
  // Open issues that the edited labels or issue repository newly match.
  const [backlog, setBacklog] = useState<number[]>([]);
  const signer = approvalSigner();
  const [runBacklog, setRunBacklog] = useState(false);

  useEffect(() => {
    let stopped = false;
    if (repoChoices) {
      setRepos(repoChoices);
      setDraft(d => d.repo || !repoChoices.length ? d : { ...d, repo: repoChoices[0] });
      return;
    }
    autopilotApi.repositories().then(list => {
      if (stopped) return;
      setRepos(list);
      setDraft(d => d.repo || !list.length ? d : { ...d, repo: list[0] });
    }).catch(() => { if (!stopped) setRepos([]); });
    api.folders().then(r => { if (!stopped) setWorkspaces(r.folders); }).catch(() => undefined);
    return () => { stopped = true; };
  }, [repoChoices]);

  const anyOn = Object.keys(draft.triggers).length > 0;
  const labels = () => labelsText.split(",").map(s => s.trim()).filter(Boolean);
  const clash = draft.triggers["github-issue"] ? labelClash(overview.autopilots, editing?.id, draft.issue_repo || draft.repo, labels()) : null;
  const finished = (): AutopilotDraft => {
    const triggers = { ...draft.triggers };
    if (triggers["github-issue"]) triggers["github-issue"] = { labels: labels() };
    if (triggers["github-ci"]) triggers["github-ci"] = { branch: (triggers["github-ci"].branch ?? "").trim() };
    const paths = pathsText.split("\n").map(x => x.trim()).filter(Boolean);
    return { ...draft, triggers, paths, name: draft.name.trim() || `${draft.repo.split("/")[1] ?? draft.repo} ${flowTitle(flow.name).replace(/^./, c => c.toLowerCase())}` };
  };

  function toggleTrigger(kind: TriggerType, checked: boolean) {
    const triggers = { ...draft.triggers };
    if (checked) triggers[kind] = kind === "github-issue" ? { labels: [] } : defaultSettings(kind);
    else delete triggers[kind];
    setDraft({ ...draft, triggers });
  }

  async function next() {
    const watched = finished().triggers["github-issue"];
    const before = editing?.triggers["github-issue"];
    const moved = editing && watched && (!before || issueRepo(editing) !== (draft.issue_repo || draft.repo)
      || (before.labels ?? []).join("\n") !== (watched.labels ?? []).join("\n"));
    setError("");
    if (moved) {
      setBusy(true);
      try {
        setBacklog((await autopilotApi.backlog(editing.id, finished())).issues);
      } catch (e) {
        setError((e as Error).message);
        setBusy(false);
        return;
      }
      setBusy(false);
    } else setBacklog([]);
    setRunBacklog(false);
    setStep("confirm");
  }

  async function save() {
    // without a key the request leaves merge_agent out, and the saved agent would stay
    if (draft.merge_by === "agent" && !draft.merge_agent) {
      setError("Choose the agent that merges the pull requests.");
      return;
    }
    setBusy(true);
    setError("");
    setRepoError("");
    try {
      if (editing) {
        // "on" is set only by a Touch ID approval of the saved setup, never by the edit itself
        const turningOn = draft.auto_merge === "on" && editing.auto_merge !== "on";
        const edit = { ...finished(), backlog: runBacklog ? "run" as const : "new" as const };
        await autopilotApi.update(editing.id, turningOn ? { ...edit, auto_merge: "off" } : edit);
        if (turningOn) await approveAutoMerge(editing.id);
      } else {
        const made = await autopilotApi.create({ ...finished(), auto_merge: "off" });
        if (draft.auto_merge === "on") await approveAutoMerge(made.id);
      }
      onSaved();
    } catch (e) {
      const message = (e as Error).message;
      if (message.startsWith(`${draft.repo} has no commits`)) {
        setRepoError(message);
        setStep("triggers");
      } else setError(message);
      setBusy(false);
    }
  }

  async function approveAutoMerge(id: string) {
    const { payload } = await autopilotApi.autoMergeChallenge(id);
    await autopilotApi.autoMergeApprove(id, payload, await signer!.sign(payload));
  }

  async function checkRepo() {
    setChecking(true);
    setFound(null);
    try {
      const result = await autopilotApi.checkRepo(draft.repo);
      setFound(result);
      if (result.candidates.length && !draft.test_command.trim()) setDraft(d => ({ ...d, test_command: result.candidates[0].command }));
    } catch (e) {
      setFound({ candidates: [], note: (e as Error).message });
    }
    setChecking(false);
  }

  useEffect(() => {
    if (draft.merge_by !== "agent" || !draft.workspace) { setAgents([]); return; }
    let stopped = false;
    api.broadcastTargets(draft.workspace).then(r => { if (!stopped) setAgents(r.targets.filter(t => t.eligible)); }).catch(() => { if (!stopped) setAgents([]); });
    return () => { stopped = true; };
  }, [draft.merge_by, draft.workspace]);

  async function remove() {
    if (!editing) return;
    setBusy(true);
    try {
      await autopilotApi.remove(editing.id);
      onSaved();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  const title = editing ? `Edit ${editing.name}` : `Set up ${flowTitle(flow.name)}`;

  return <Modal title={title} onClose={onClose} width={workspace ? 560 : 640} side={!!workspace}>
    {step === "triggers" && <>
      <div className={workspace ? "ap-row1" : "ap-row2"}>
      {!workspace && <label className="ap-field"><span>Workspace</span>
        <select style={inputStyle} value={draft.workspace} onChange={e => setDraft({ ...draft, workspace: e.target.value })}>
          <option value="">None</option>
          {!workspaces.includes(draft.workspace) && draft.workspace && <option value={draft.workspace}>{draft.workspace}</option>}
          {workspaces.map(w => <option key={w} value={w}>{w}</option>)}
        </select>
      </label>}
      <label className="ap-field"><span>{workspace ? "Repository" : "Code repository"}</span>
        {repos && repos.length > 0
          ? <select style={inputStyle} value={draft.repo} onChange={e => { setDraft({ ...draft, repo: e.target.value }); setRepoError(""); }}>
            {!repos.includes(draft.repo) && <option value={draft.repo}>{draft.repo || "Choose a repository"}</option>}
            {repos.map(r => <option key={r} value={r}>{r}</option>)}
          </select>
          : <input style={inputStyle} value={draft.repo} placeholder={repos ? "owner/name" : "Loading repositories…"}
            onChange={e => { setDraft({ ...draft, repo: e.target.value.trim() }); setRepoError(""); }} />}
        {workspace && <small className="ap-muted">This workspace's repos.</small>}
        {repoError && <p className="ap-error-text" role="alert">{repoError}</p>}
      </label>
      </div>
      <div className="ap-label">Start a run on</div>
      <div className="ap-trigs">
        {flow.triggers.map(kind => {
          const available = overview.triggers[kind]?.available;
          const checked = !!draft.triggers[kind];
          return <div key={kind} className={`ap-trig${checked ? " ap-trig-on" : ""}${available ? "" : " ap-trig-off"}`}>
            <label>
              <input type="checkbox" checked={checked} disabled={!available} onChange={e => toggleTrigger(kind, e.target.checked)} />
              <span className="ap-glyph">{TRIGGERS[kind].glyph}</span>
              <span className="ap-trig-name">{TRIGGERS[kind].name}<small>{available ? TRIGGERS[kind].hint : "Coming soon"}</small></span>
            </label>
            {checked && kind === "github-issue" && <div className="ap-trig-fields">
              <label className="ap-field"><span>Issues from</span>
                {repos && repos.length > 0
                  ? <select style={inputStyle} value={draft.issue_repo} onChange={e => setDraft({ ...draft, issue_repo: e.target.value })}>
                    <option value="">The code repository</option>
                    {draft.issue_repo && !repos.includes(draft.issue_repo) && <option value={draft.issue_repo}>{draft.issue_repo}</option>}
                    {repos.filter(r => r !== draft.repo).map(r => <option key={r} value={r}>{r}</option>)}
                  </select>
                  : <input style={inputStyle} value={draft.issue_repo} placeholder="Leave empty for the code repository"
                    onChange={e => setDraft({ ...draft, issue_repo: e.target.value.trim() })} />}
              </label>
              <label className="ap-field"><span>Labels</span>
                <input style={inputStyle} value={labelsText} onChange={e => setLabelsText(e.target.value)} placeholder="Leave empty for every new issue" /></label>
              <p className="ap-muted ap-small">Issues in {draft.issue_repo || draft.repo} with any of these labels, labelled from now on.</p>
              {clash && <p className="ap-warn">{clash.name} also watches {clash.repo} for “{clash.label}”, so both would start a run for the same issue.</p>}
            </div>}
            {checked && kind === "github-ci" && <div className="ap-trig-fields">
              <label className="ap-field"><span>Branch</span>
                <input style={inputStyle} value={draft.triggers["github-ci"]?.branch ?? ""} placeholder="main"
                  onChange={e => setDraft({ ...draft, triggers: { ...draft.triggers, "github-ci": { branch: e.target.value } } })} /></label>
              <p className="ap-muted ap-small">When CI fails on a new commit to this branch. One fix at a time.</p>
            </div>}
          </div>;
        })}
      </div>
    </>}

    {step === "confirm" && <>
      <label className="ap-field"><span>Name</span>
        <input style={inputStyle} value={draft.name} placeholder={finished().name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
      <div className="ap-recap">
        {draft.repo}{draft.issue_repo && draft.issue_repo !== draft.repo ? <span className="ap-muted"> · issues from {draft.issue_repo}</span> : null}{draft.workspace ? <span className="ap-muted"> · in {draft.workspace}</span> : null}
        <ul>{(Object.keys(finished().triggers) as TriggerType[]).map(k => <li key={k}>{triggerLine(k, finished().triggers[k])}</li>)}</ul>
        <div className="ap-small ap-muted">{flow.gated
          ? "Each run opens a pull request and merges it after CI passes, when the approvals below allow."
          : "Each run opens a pull request and asks you to merge it after CI passes."}</div>
        <div className="ap-small ap-muted">Runs in Docker on this Mac, on your Claude subscription. Keep the Mac awake.</div>
        <div className="ap-small ap-muted ap-secrets">{flow.gated ? "Issue text" : "A CI log"} can steer what a run pushes, so keep secrets and write permissions out of {draft.repo || "repository"} workflows that run on <code>autopilot/**</code> branches.</div>
      </div>
      <label className="ap-field"><span>Test command</span>
        <span className="ap-inline">
          <input style={inputStyle} value={draft.test_command} placeholder="Check repo finds the one your CI runs"
            onChange={e => setDraft({ ...draft, test_command: e.target.value })} />
          <Button size="sm" variant="ghost" disabled={!draft.repo || checking} onClick={() => void checkRepo()}>{checking ? "Checking…" : "Check repo"}</Button>
        </span></label>
      {found && (found.candidates.length > 1
        ? <div className="ap-found" role="group" aria-label="Test commands found">{found.candidates.map(c =>
          <label key={c.command} className="ap-opt"><input type="radio" name="ap-test" checked={draft.test_command === c.command}
            onChange={() => setDraft({ ...draft, test_command: c.command })} /><code>{c.command}</code><span className="ap-muted ap-small">{c.source}</span></label>)}</div>
        : <p className="ap-muted ap-small">{found.candidates.length ? `Found in ${found.candidates[0].source}.` : found.note}</p>)}
      <p className="ap-muted ap-small ap-lead">Run after each build; its exit code decides whether tests passed. Leave empty to let QA run the tests.</p>

      {!flow.gated && <p className="ap-muted ap-small ap-lead">You approve every merge.</p>}
      {flow.gated && <>
      <div className="ap-label">Approvals</div>
      <label className="ap-opt"><input type="checkbox" checked={draft.approvals.spec_on_visible}
        onChange={e => setDraft({ ...draft, approvals: { spec_on_visible: e.target.checked } })} />Approve the spec for any visible change</label>
      <p className="ap-muted ap-small ap-lead">Risky specs always ask: security, data, AI behaviour, broad or large changes.</p>

      <div className="ap-label">When CI passes</div>
      <div className="ap-choices" role="radiogroup" aria-label="Who merges">
        {([["autopilot", "Autopilot merges", "It asks you first unless auto-approve is on and the change is low risk."],
          ["owner", "I merge it myself", "The run ends with the pull request open for you on GitHub."],
          ["agent", "Hand it to an agent", "An agent session gets the pull request in its inbox and merges it."]] as const).map(([value, label, hint]) =>
          <label key={value} className="ap-choice"><input type="radio" name="ap-merge-by" checked={draft.merge_by === value}
            onChange={() => setDraft({ ...draft, merge_by: value })} /><span><b>{label}</b><small>{hint}</small></span></label>)}
      </div>
      {draft.merge_by === "agent" && <label className="ap-field"><span>Agent</span>
        {agents.length > 0
          ? <select style={inputStyle} value={draft.merge_agent?.key ?? ""}
            onChange={e => { const a = agents.find(x => x.session_id === e.target.value); setDraft({ ...draft, merge_agent: a ? { key: a.session_id, name: a.name } : undefined }); }}>
            <option value="">Choose an agent</option>
            {draft.merge_agent && !agents.some(a => a.session_id === draft.merge_agent!.key) && <option value={draft.merge_agent.key}>{draft.merge_agent.name}</option>}
            {agents.map(a => <option key={a.session_id} value={a.session_id}>{a.name}</option>)}
          </select>
          : <span className="ap-muted ap-small">{draft.merge_agent ? draft.merge_agent.name
            : draft.workspace ? "No agent sessions in this workspace." : "Choose a workspace on the first page to pick one of its agents."}</span>}
      </label>}
      {draft.merge_by === "autopilot" && <>
        <label className="ap-opt"><input type="checkbox" checked={draft.auto_merge === "on"} disabled={!signer && draft.auto_merge !== "on"}
          onChange={e => setDraft({ ...draft, auto_merge: e.target.checked ? "on" : "off" })} />Auto-approve low-risk merges</label>
        <p className="ap-muted ap-small ap-lead">Low risk: small, routine, every CI check green, no CI fix, and nothing in auth, schema, release, dependencies, CI config or your path rules. Anything else still asks.
          {editing?.auto_merge !== "on" && (signer ? " Turning it on asks for Touch ID." : " Turn it on in the Mac app, with Touch ID.")}
          {" "}It turns off when you reject a merge or change the repository or path rules.</p>
      </>}

      <label className="ap-field"><span>Path rules</span>
        <textarea style={{ ...inputStyle, minHeight: 96, resize: "vertical", fontFamily: "ui-monospace, SF Mono, Menlo, monospace", fontSize: 12 }}
          value={pathsText} onChange={e => setPathsText(e.target.value)} placeholder={"src/auth/*\nmigrations/*"} /></label>
      <p className="ap-muted ap-small ap-lead">A change to a file matching one of these patterns, one per line, always asks before merging. * also crosses folders.</p>
      </>}
      {backlog.length > 0 && <fieldset className="ap-backlog">
        <legend>{backlog.length === 1 ? "1 open issue" : `${backlog.length} open issues`} in {draft.issue_repo || draft.repo} {backlog.length === 1 ? "matches" : "match"} the new settings</legend>
        <label><input type="radio" name="ap-backlog" checked={!runBacklog} onChange={() => setRunBacklog(false)} /> Only new ones<small>Run issues labelled from now on</small></label>
        <label><input type="radio" name="ap-backlog" checked={runBacklog} onChange={() => setRunBacklog(true)} /> Run them<small>{backlog.map(n => `#${n}`).join(", ")}, {draft.max_runs} at a time, if a person with write access labelled them</small></label>
      </fieldset>}
      <details className="ap-limits">
        <summary>Limits <span>{draft.budget_m}M tokens a run · {draft.max_runs} at once</span></summary>
        <div className="ap-row2">
          <label className="ap-field"><span>Tokens per run (millions)</span>
            <input style={inputStyle} type="number" min={1} max={50} value={draft.budget_m}
              onChange={e => setDraft({ ...draft, budget_m: Math.max(1, Math.min(50, Number(e.target.value) || 1)) })} /></label>
          <label className="ap-field"><span>Runs at once</span>
            <select style={inputStyle} value={draft.max_runs} onChange={e => setDraft({ ...draft, max_runs: Number(e.target.value) })}>
              {[1, 2, 3, 4].map(n => <option key={n} value={n}>{n}</option>)}</select></label>
        </div>
      </details>
    </>}

    {error && <p className="ap-error-text" role="alert">{error}</p>}
    <div className="ap-foot">
      {editing && <span className="ap-foot-left"><Button variant="danger" size="sm" onClick={() => void remove()} disabled={busy}>Remove</Button></span>}
      {step === "triggers" && (!anyOn || !draft.repo) && <span className="ap-hint">{!draft.repo ? "Choose a repository" : "Turn on at least one trigger"}</span>}
      {step === "confirm"
        ? <Button variant="ghost" onClick={() => setStep("triggers")}>Back</Button>
        : <Button variant="ghost" onClick={onClose}>Cancel</Button>}
      {step === "triggers" && <Button onClick={() => void next()} disabled={!anyOn || !draft.repo || busy}>Next</Button>}
      {step === "confirm" && <Button onClick={() => void save()} disabled={busy}>{editing ? "Save" : "Turn on"}</Button>}
    </div>
  </Modal>;
}

// A workspace's Flows tab (owner, 2026-12-21, mock Bjfh9FeD boards 4, 4b, 5):
// its automations, set up and edited here and limited to its repositories and
// to the MetaHarnesses enabled for it; and the flows its agents started by hand.
export function WorkspaceFlows({ workspace }: { workspace: string }) {
  const [data, setData] = useState<AutopilotOverview | null>(null);
  const [mine, setMine] = useState<WorkspaceFlowsData | null>(null);
  const [error, setError] = useState("");
  const [openRun, setOpenRun] = useState<OpenRun | null>(null);
  const [picking, setPicking] = useState(false);
  const [setup, setSetup] = useState<{ flow: AutopilotFlow; editing: AutopilotEntry | null } | null>(null);
  const [runOnce, setRunOnce] = useState<AutopilotEntry | null>(null);

  const load = useCallback(async () => {
    try {
      const [next, own] = await Promise.all([autopilotApi.overview(workspace), autopilotApi.workspace(workspace)]);
      setData(next);
      setMine(own);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
  }, [workspace]);

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      await load();
      if (!stopped) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => { stopped = true; clearTimeout(timer); };
  }, [load]);

  async function toggle(entry: AutopilotEntry) {
    try {
      await autopilotApi.update(entry.id, { on: !entry.on });
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  if (!data || !mine) return <div className="ap-page ap-embedded"><div className="ap-col"><p className="ap-muted">{error || "Loading…"}</p></div></div>;
  if (openRun) return <div className="ap-page ap-embedded"><div className="ap-col">
    <RunDetail id={openRun.id} tab={openRun.tab} back="Flows" onBack={() => setOpenRun(null)} />
  </div></div>;
  // an automation set up before its MetaHarness was enabled here still shows and edits
  const flowsById = new Map([...data.flows, ...mine.automations].map(f => [f.id, f]));
  const lastRun = (entry: AutopilotEntry) => data.runs.find(r => r.autopilot === entry.id);

  return <div className="ap-page ap-embedded"><div className="ap-col ap-ws">
    <div className="ap-ws-main">
      {error && <p className="ap-error" role="alert">{error}</p>}
      <Waiting runs={data.runs} onAnswered={load} onOpen={setOpenRun} />

      <section className="ap-sec">
        <div className="ap-sec-head">
          <h2>Automations <small>run on their own when something happens</small></h2>
          {mine.automations.length === 0
            ? <span className="ap-muted ap-small">No MetaHarness enabled here has automations</span>
            : <Button size="sm" variant="ghost" disabled={mine.repos.length === 0}
              onClick={() => setPicking(true)}>New automation</Button>}
        </div>
        {data.autopilots.length === 0
          ? <p className="ap-muted">None yet.</p>
          : <div className="ap-table-wrap"><table className="ap-table">
            <thead><tr><th>Automation</th><th>Repo</th><th>When</th><th>Last run</th><th></th><th></th></tr></thead>
            <tbody>{data.autopilots.map(entry => {
              const run = lastRun(entry);
              return <tr key={entry.id}>
                <td><b className="ap-strong">{entry.name}</b></td>
                <td className="ap-mono">{entry.repo.split("/")[1] ?? entry.repo}</td>
                <td className="ap-meta">{(Object.keys(entry.triggers) as TriggerType[]).map(k => triggerLine(k, entry.triggers[k])).join("; ")}</td>
                <td className="ap-nowrap">{run
                  ? <button type="button" className="ap-link ap-link-flush" onClick={() => setOpenRun({ id: run.id })}>
                    <RunState run={run} /> <span className="ap-muted">· {ago(run.started_at)}</span></button>
                  : <span className="ap-muted">Not yet</span>}</td>
                <td className="ap-nowrap"><button type="button" className="ap-link ap-link-flush" aria-pressed={entry.on} onClick={() => void toggle(entry)}>
                  <span className={entry.on ? "ap-on" : "ap-paused"}>{entry.on ? "On" : "Off"}</span></button></td>
                <td><div className="ap-acts">
                  <button type="button" className="ap-link" onClick={() => setRunOnce(entry)}>Run once…</button>
                  <button type="button" className="ap-link" disabled={!flowsById.has(entry.flow)}
                    onClick={() => setSetup({ flow: flowsById.get(entry.flow)!, editing: entry })}>Edit</button>
                </div></td>
              </tr>;
            })}</tbody>
          </table></div>}
      </section>

      <section className="ap-sec">
        <h2>Started by hand <small>by agents in this workspace, with a /command</small></h2>
        {mine.hand_runs.length === 0
          ? <p className="ap-muted">None yet.</p>
          : <div className="ap-table-wrap"><table className="ap-table">
            <tbody>{mine.hand_runs.map(run => <tr key={run.run_id}>
              <td className="ap-muted ap-nowrap">{ago(run.started_at * 1000)}</td>
              <td className="ap-mono ap-nowrap">/{run.flow.split("/").pop()}</td>
              <td className="ap-nowrap">{run.agent}</td>
              <td className="ap-meta">{handInput(run)}</td>
              <td className="ap-nowrap"><HandState run={run} /></td>
            </tr>)}</tbody>
          </table></div>}
        {mine.commands.length > 0 && <p className="ap-muted ap-small">Agents here can start <span className="ap-mono">{mine.commands.join(" ")}</span></p>}
      </section>
    </div>

    <aside className="ap-ws-side">
      <h2>Git repos</h2>
      <p className="ap-muted ap-small">Automations here can only work on these.</p>
      {mine.repos.length === 0
        ? <p className="ap-muted ap-small">None yet: this workspace's sessions haven't run in a GitHub repository.</p>
        : <ul className="ap-ws-repos">{mine.repos.map(r => <li key={r} className="ap-mono">{r}</li>)}</ul>}
      <p className="ap-muted ap-small">From the folders this workspace's sessions run in.</p>
    </aside>

    {picking && <NewAutomationDialog flows={mine.automations} triggers={data.triggers} onClose={() => setPicking(false)}
      onChoose={flow => { setPicking(false); setSetup({ flow, editing: null }); }} />}
    {setup && <SetupDialog overview={data} flow={setup.flow} editing={setup.editing} workspace={workspace} repoChoices={mine.repos}
      onClose={() => setSetup(null)} onSaved={() => { setSetup(null); void load(); }} />}
    {runOnce && <RunOnceDialog entry={runOnce} onClose={() => setRunOnce(null)}
      onStarted={() => { setRunOnce(null); void load(); }} />}
  </div></div>;
}

// A hand-started run's first input, which for /ship or /pr-review names what it's about.
function handInput(run: HandRun): string {
  const first = Object.values(run.inputs ?? {}).find(v => typeof v === "string" && v.trim());
  return typeof first === "string" ? first.split("\n")[0].slice(0, 80) : "";
}

function HandState({ run }: { run: HandRun }) {
  const label = run.state === "running" ? `Running${run.current?.step ? ` · ${run.current.step}` : ""}`
    : run.state === "waiting_gate" ? "Needs you" : run.state === "succeeded" ? "Done" : run.state === "failed" ? "Failed" : run.state;
  return <span className={`ap-state ap-state-${run.state}`}>{label}</span>;
}

function NewAutomationDialog({ flows, triggers, onClose, onChoose }: {
  flows: AutopilotFlow[]; triggers: AutopilotOverview["triggers"]; onClose: () => void; onChoose: (flow: AutopilotFlow) => void;
}) {
  return <Modal title="New automation" onClose={onClose} width={640}>
    <p className="ap-muted">Pick what should happen, then choose the repo and when.</p>
    <div className="ap-list ap-pick">{flows.map(flow => {
      const ready = flow.triggers.some(k => triggers[k]?.available) && flow.reviewed !== false;
      return <div key={flow.id} className="ap-item">
        <div className="ap-item-main">
          <h3 className={ready ? "" : "ap-muted"}>{flowTitle(flow.name)}</h3>
          {flow.description && <div className="ap-meta">{flow.description}</div>}
          <div className="ap-chips">{flow.triggers.map(k => <span key={k} className={`ap-chip${triggers[k]?.available ? "" : " ap-chip-off"}`}>
            {TRIGGERS[k].name}{triggers[k]?.available ? "" : " · soon"}
          </span>)}</div>
        </div>
        <div className="ap-acts">{ready
          ? <Button size="sm" variant="ghost" onClick={() => onChoose(flow)}>Choose</Button>
          : <span className="ap-muted ap-small">{flow.reviewed === false ? "Needs review" : "Soon"}</span>}</div>
      </div>;
    })}</div>
    <p className="ap-muted ap-small">From MetaHarnesses enabled in this workspace: {[...new Set(flows.map(f => f.kit))].join(", ")}.</p>
  </Modal>;
}
