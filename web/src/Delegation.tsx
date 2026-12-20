import { useCallback, useEffect, useState } from "react";
import { api, Delegation as Item, DelegationHoldup, DelegationState } from "./api";
import { ago, TowerAgent } from "./tower";
import "./delegation.css";

const DAYS = [1, 3, 7, 14];
const clock = (ms: number) => new Date(ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const list = (names: string[]) => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
const STATUS = { messaged: "Messaged", asked_owner: "Asked you", left: "Left alone" } as const;

function did(h: DelegationHoldup) {
  if (h.did === "messaged") return <>Messaged {h.agent}<q className="rd-deleg-quote">{h.text}</q></>;
  if (h.did === "asked_owner") return <>Put in Needs you, below.</>;
  return <>{h.why || "Nothing to do."}</>;
}

// One line per review: who was messaged, what came to the owner, who was left alone.
function reviewLine(r: Item["reviews"][number]) {
  if (r.error) return r.error;
  const messaged = r.holdups.filter(h => h.did === "messaged").map(h => h.agent);
  const asked = r.holdups.filter(h => h.did === "asked_owner").length;
  const parts = [`Reviewed ${r.agents} ${r.agents === 1 ? "agent" : "agents"}.`];
  if (messaged.length) parts.push(`Messaged ${list(messaged)}.`);
  if (asked) parts.push(`Put ${asked} in Needs you.`);
  if (!messaged.length && !asked) parts.push(r.holdups.length ? "Sent nothing: every holdup is moving or needs no message." : "Found nothing held up.");
  return parts.join(" ");
}

export function Delegation({ agents, active, now, onOpenTerminal }: { agents: TowerAgent[]; active: boolean; now: number; onOpenTerminal: (key: string) => void }) {
  const [state, setState] = useState<DelegationState | null>(null);
  const [error, setError] = useState("");
  const [giving, setGiving] = useState(false);
  const [folder, setFolder] = useState("");
  const [goal, setGoal] = useState("");
  const [days, setDays] = useState(3);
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
        <form className="rd-deleg-form" onSubmit={(e) => { e.preventDefault(); void act(() => api.giveDelegation(folder, goal, days * 24)).then(ok => { if (ok) { setGiving(false); setGoal(""); } }); }}>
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
          <p className="rd-deleg-meta">Oracle reviews this workspace every {state.review_minutes} minutes and messages only an agent that is holding work up. Its messages never approve anything for you.</p>
          <div className="rd-deleg-actions">
            <button className="rd-btn rd-btn-primary rd-btn-sm" disabled={busy || !folder || !goal.trim()}>Give delegation</button>
            <button type="button" className="rd-btn rd-btn-sm" onClick={() => setGiving(false)}>Cancel</button>
          </div>
        </form>
      )}
      {!live.length && !giving && <p className="rd-deleg-empty">Oracle isn't managing any workspace. Give it one and it reviews that workspace every {state.review_minutes} minutes, messages only the agents holding work up, and lists here what it did.</p>}
      {live.map(d => {
        const reviews = [...d.reviews].reverse();
        const latest = reviews.find(r => !r.error);
        const needs = latest?.holdups.filter(h => h.did === "asked_owner") ?? [];
        const sent = d.reviews.flatMap(r => r.holdups).filter(h => h.did === "messaged").length;
        return (
          <section key={d.id} aria-label={`Delegation for ${d.folder}`}>
            <div className="rd-deleg-head">
              <div>
                <h3>{d.folder}</h3>
                <p>{d.goal}</p>
                <p className="rd-deleg-meta">
                  Given {ago(now - d.created_at)} ago · ends in {ago(d.expires_at - now)} · {state.reviewing.includes(d.id) ? "Oracle is reviewing now" : reviews[0] ? `last review ${clock(reviews[0].at)}` : "first review starting"} · reviews every {state.review_minutes} min · {sent} {sent === 1 ? "message" : "messages"} sent
                </p>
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
            {needs.length > 0 && (
              <>
                <h4>Needs you · {needs.length}</h4>
                <ul className="rd-deleg-needs">
                  {needs.map((h, i) => (
                    <li key={i}>
                      <span><b>{h.work}</b> {h.text}</span>
                      {agents.some(a => a.label === h.agent) && <button className="rd-btn rd-btn-sm" onClick={() => open(h.agent)}>Open {h.agent}</button>}
                    </li>
                  ))}
                </ul>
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
          <ol className="rd-deleg-log">
            {past.map(d => <li key={d.id}><time>{new Date(d.created_at).toLocaleDateString([], { month: "short", day: "numeric" })}</time><span><b>{d.folder}</b> {d.goal} {d.status === "taken" ? "You took it away." : "It ended."}</span></li>)}
          </ol>
        </>
      )}
    </div>
  );
}
