import { useCallback, useEffect, useState } from "react";
import { api, Delegation as Item, DelegationDecision, DelegationHoldup, DelegationPermission, DelegationState } from "./api";
import { ago, TowerAgent } from "./tower";
import "./delegation.css";

const DAYS = [1, 3, 7, 14];
const clock = (ms: number) => new Date(ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const list = (names: string[]) => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
const STATUS = { messaged: "Messaged", decided: "Decided", asked_owner: "Asked you", left: "Left alone" } as const;
// Delegating gives Oracle these decisions; the owner unticks what they keep.
const PERMISSIONS: [DelegationPermission, string, string][] = [
  ["choices", "Everyday choices about how to do the work", "What to fix first, how to split the work, whether a fix belongs in the same PR. Questions about pushing or branches still come to you."],
  ["disputes", "Disagreements and deadlocks between agents", "Two agents disagree, or each is waiting on the other."],
  ["commands", "Permission to run read-only commands", "git log, gh pr view, gh pr checks. Nothing that writes, and only where the repository's git settings are ordinary, so git runs none of its programs."],
  ["checks", "Permission to run tests and checks", "pytest, npm test, linters, git status and diff. This lets the agent run its own code. Off unless you tick it."],
  ["pushes", "Pushing its own branch and opening a pull request", "Only the push command itself, for the branch the agent is on, to the origin its repository has when you give this. Off unless you tick it."],
];
const GIVEN: DelegationPermission[] = ["choices", "disputes", "commands"];

function did(h: DelegationHoldup) {
  if (h.did === "messaged") return <>Messaged {h.agent}<q className="rd-deleg-quote">{h.text}</q></>;
  if (h.did === "decided") return <>Decided it and told {h.agent}<q className="rd-deleg-quote">{h.text}</q></>;
  if (h.did === "asked_owner") return <>Put in Needs you, below.</>;
  return <>{h.why || "Nothing to do."}</>;
}

// One line per review: who was messaged, what came to the owner, who was left alone.
function reviewLine(r: Item["reviews"][number]) {
  if (r.error) return r.error;
  const messaged = r.holdups.filter(h => h.did === "messaged" || h.did === "decided").map(h => h.agent);
  const asked = r.holdups.filter(h => h.did === "asked_owner").length;
  const parts = [`Reviewed ${r.agents} ${r.agents === 1 ? "agent" : "agents"}.`];
  if (messaged.length) parts.push(`Messaged ${list(messaged)}.`);
  if (asked) parts.push(`Put ${asked} in Needs you.`);
  if (!messaged.length && !asked) parts.push(r.holdups.length ? "Sent nothing: every holdup is moving or needs no message." : "Found nothing held up.");
  return parts.join(" ");
}

function Decided({ decisions, onOpen }: { decisions: DelegationDecision[]; onOpen?: (key: string) => void }) {
  return (
    <table className="rd-deleg-table rd-deleg-decided">
      <thead><tr><th>Agent asked</th><th>Oracle answered</th><th>Why</th>{onOpen && <th><span className="rd-sr-only">Open</span></th>}</tr></thead>
      <tbody>
        {decisions.slice(0, 20).map((c, i) => (
          <tr key={i}>
            <td><b>{c.agent}</b> · {clock(c.at)}<br />{c.asked}</td><td>{c.answer}</td><td>{c.why}</td>
            {onOpen && <td className="rd-deleg-open"><button className="rd-btn rd-btn-sm" onClick={() => onOpen(c.session_key)}>Open {c.agent}</button></td>}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function Delegation({ agents, active, now, onOpenTerminal }: { agents: TowerAgent[]; active: boolean; now: number; onOpenTerminal: (key: string) => void }) {
  const [state, setState] = useState<DelegationState | null>(null);
  const [error, setError] = useState("");
  const [giving, setGiving] = useState(false);
  const [folder, setFolder] = useState("");
  const [goal, setGoal] = useState("");
  const [days, setDays] = useState(3);
  const [allow, setAllow] = useState<DelegationPermission[]>(GIVEN);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => api.delegations().then(setState, (e: Error) => setError(e.message)), []);
  useEffect(() => {
    if (!active) return;
    void load();
    const timer = setInterval(load, 15_000);
    return () => clearInterval(timer);
  }, [active, load]);
  const act = async (run: () => Promise<unknown>) => {
    setBusy(true); setError("");
    try { await run(); await load(); return true; }
    catch (e) { setError((e as Error).message); return false; }
    finally { setBusy(false); }
  };
  if (!state) return <div className="rd-deleg">{error ? <p className="rd-deleg-error" role="alert">{error}</p> : <p className="rd-deleg-meta">Loading…</p>}</div>;
  const live = state.delegations.filter(d => d.status === "active" && d.expires_at > now);
  const past = state.delegations.filter(d => !live.includes(d));
  const open = (name: string) => { const agent = agents.find(a => a.label === name); if (agent) onOpenTerminal(agent.key); };
  return (
    <div className="rd-deleg">
      <div className="rd-deleg-bar">
        <h2>Delegation</h2>
        {!giving && <button className="rd-btn rd-btn-primary rd-btn-sm" onClick={() => setGiving(true)}>Give Oracle a delegation</button>}
      </div>
      {error && <p className="rd-deleg-error" role="alert">{error}</p>}
      {giving && (
        <form className="rd-deleg-form" onSubmit={(e) => { e.preventDefault(); void act(() => api.giveDelegation(folder, goal, days * 24, allow)).then(ok => { if (ok) { setGiving(false); setGoal(""); } }); }}>
          <label>Workspace
            <select value={folder} onChange={(e) => setFolder(e.target.value)} required>
              <option value="">Choose a workspace</option>
              {state.folders.map(f => <option key={f} value={f}>{f}</option>)}
            </select>
          </label>
          <label>What should Oracle drive?
            <textarea value={goal} onChange={(e) => setGoal(e.target.value)} rows={3} maxLength={1000} required placeholder="Keep feature PRs moving to merge. Ask me only for decisions that are mine." />
          </label>
          <label>For
            <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
              {DAYS.map(d => <option key={d} value={d}>{d} {d === 1 ? "day" : "days"}</option>)}
            </select>
          </label>
          <fieldset className="rd-deleg-allow">
            <legend>Oracle decides these for you</legend>
            {PERMISSIONS.map(([id, label, example]) => (
              <label key={id}>
                <input type="checkbox" checked={allow.includes(id)} onChange={(e) => setAllow(a => e.target.checked ? [...a, id] : a.filter(p => p !== id))} />
                <span>{label}<small>{example}</small></span>
              </label>
            ))}
          </fieldset>
          <p className="rd-deleg-meta">Merges, releases, deleting data, security and spending always come to you. Oracle reviews this workspace every {state.review_minutes} minutes, answers what agents ask you when it is one of the kinds ticked above, and shows each answer here with its reason.</p>
          <div className="rd-deleg-actions">
            <button className="rd-btn rd-btn-primary rd-btn-sm" disabled={busy || !folder || !goal.trim()}>Give delegation</button>
            <button type="button" className="rd-btn rd-btn-sm" onClick={() => setGiving(false)}>Cancel</button>
          </div>
        </form>
      )}
      {!live.length && !giving && <p className="rd-deleg-empty">Oracle isn't managing any workspace. Give it one and it keeps work there moving, makes the low-risk decisions agents would otherwise ask you, and lists here what it decided and why.</p>}
      {live.map(d => {
        const reviews = [...d.reviews].reverse();
        const latest = reviews.find(r => !r.error);
        const needs = latest?.holdups.filter(h => h.did === "asked_owner") ?? [];
        const left = (state.left ?? []).filter(l => l.delegation === d.id);
        const decided = [...(d.decisions ?? [])].reverse();
        const sent = d.reviews.flatMap(r => r.holdups).filter(h => h.did === "messaged" || h.did === "decided").length;
        return (
          <section key={d.id} aria-label={`Delegation for ${d.folder}`}>
            <div className="rd-deleg-head">
              <div>
                <h3>{d.folder}</h3>
                <p>{d.goal}</p>
                <p className="rd-deleg-meta">
                  Given {ago(now - d.created_at)} ago · ends in {ago(d.expires_at - now)} · {state.reviewing.includes(d.id) ? "Oracle is reviewing now" : reviews[0] ? `last review ${clock(reviews[0].at)}` : "first review starting"} · reviews every {state.review_minutes} min · {sent} {sent === 1 ? "message" : "messages"} sent · {decided.length} decided for you
                </p>
                {d.allow?.includes("pushes") && <p className="rd-deleg-meta">{d.origins?.length ? `Pushes Oracle approves go only to ${list(d.origins)}` : "Oracle found no repository to push to in this workspace, so pushes come to you."}</p>}
              </div>
              <button className="rd-btn rd-btn-sm" disabled={busy} onClick={() => void act(() => api.takeDelegation(d.id))}>Take away</button>
            </div>
            {latest && (
              <>
                <h4>Where things stand · Oracle's {clock(latest.at)} review</h4>
                {latest.summary && <p className="rd-deleg-summary">{latest.summary}</p>}
                {latest.holdups.length > 0 && (
                  <table className="rd-deleg-table">
                    <thead><tr><th>Work</th><th>What's holding it</th><th>What Oracle did</th><th><span className="rd-sr-only">Status</span></th></tr></thead>
                    <tbody>
                      {latest.holdups.map((h, i) => (
                        <tr key={i}><td>{h.work}</td><td>{h.holding}</td><td>{did(h)}</td><td className={`rd-deleg-status ${h.did}`}>{STATUS[h.did]}</td></tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </>
            )}
            {needs.length + left.length > 0 && (
              <>
                <h4>Needs you · {needs.length + left.length}</h4>
                <ul className="rd-deleg-needs">
                  {left.map((l, i) => (
                    <li key={`q${i}`}>
                      <span><b>{l.agent}</b> {l.asked}<span className="rd-deleg-quote">Oracle left it for you: {l.why}</span></span>
                      <button className="rd-btn rd-btn-sm" onClick={() => onOpenTerminal(l.session_key)}>Open {l.agent}</button>
                    </li>
                  ))}
                  {needs.map((h, i) => (
                    <li key={i}>
                      <span><b>{h.work}</b> {h.text}</span>
                      {agents.some(a => a.label === h.agent) && <button className="rd-btn rd-btn-sm" onClick={() => open(h.agent)}>Open {h.agent}</button>}
                    </li>
                  ))}
                </ul>
              </>
            )}
            {decided.length > 0 && (
              <>
                <h4>Decided for you · {decided.length}</h4>
                <Decided decisions={decided} onOpen={onOpenTerminal} />
                <p className="rd-deleg-meta">Disagree with one? Open the agent and tell it. Your word overrides Oracle's.</p>
              </>
            )}
            <h4>What Oracle did</h4>
            <ol className="rd-deleg-log">
              {reviews.map(r => <li key={r.at}><time>{clock(r.at)}</time><span>{reviewLine(r)}</span></li>)}
              <li><time>{clock(d.created_at)}</time><span>You gave Oracle this delegation.</span></li>
            </ol>
          </section>
        );
      })}
      {past.length > 0 && (
        <>
          <h4>Past delegations</h4>
          <div className="rd-deleg-past">
            {past.map(d => {
              const decided = [...(d.decisions ?? [])].reverse();
              const line = <><time>{new Date(d.created_at).toLocaleDateString([], { month: "short", day: "numeric" })}</time><span><b>{d.folder}</b> {d.goal} {d.status === "taken" ? "You took it away." : "It ended."}{decided.length > 0 && ` Oracle decided ${decided.length} ${decided.length === 1 ? "thing" : "things"} for you.`}</span></>;
              // What Oracle decided stays readable after the delegation is gone.
              return decided.length ? <details key={d.id}><summary>{line}</summary><Decided decisions={decided} /></details> : <div key={d.id} className="rd-deleg-past-row">{line}</div>;
            })}
          </div>
        </>
      )}
    </div>
  );
}
