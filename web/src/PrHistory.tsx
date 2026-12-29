import { useEffect, useState } from "react";
import { api, HistoryPr, PrHistory as History } from "./api";

const RANGES = [7, 14, 30, 90];
const HISTORY_POLL_MS = 60_000;

const date = (ms: number) => new Date(ms).toLocaleDateString(undefined, { month: "short", day: "numeric" });

// Merged PRs grouped by the release that shipped them, newest release first,
// after the ones no release has yet. A repository that has never tagged a
// release lists its merges by date instead.
export function releaseGroups(merged: HistoryPr[], releases: History["releases"]): { key: string; title: string; note: string; rows: HistoryPr[] }[] {
  const groups = new Map<string, { key: string; title: string; note: string; at: number; rows: HistoryPr[] }>();
  for (const pr of merged) {
    const tagged = Object.keys(releases[pr.repo] ?? {}).length > 0;
    const key = !tagged ? `none:${pr.repo}` : pr.release ? `${pr.repo}:${pr.release}` : "pending";
    if (!groups.has(key)) {
      const at = key === "pending" ? Infinity : pr.release ? releases[pr.repo]?.[pr.release] ?? 0 : -1;
      groups.set(key, key === "pending" ? { key, title: "Merged, not released yet", note: "", at, rows: [] }
        : pr.release ? { key, title: pr.release, note: at ? `released ${date(at)}` : "", at, rows: [] }
        : { key, title: pr.repo, note: "no releases · by merge date", at, rows: [] });
    }
    groups.get(key)!.rows.push(pr);
  }
  return [...groups.values()].sort((a, b) => b.at - a.at).map(({ key, title, note, rows }) => ({ key, title, note, rows }));
}

// Every PR in the repositories sessions work in, from the table Home syncs
// from GitHub: open ones, then merges in the chosen range by release.
export function PrHistory({ onBack }: { onBack: () => void }) {
  const [days, setDays] = useState(7), [repo, setRepo] = useState("all");
  const [data, setData] = useState<History | null>(null), [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    const load = () => api.prHistory(days).then(d => { if (live) { setData(d); setError(""); } }, (e: Error) => { if (live) setError(e.message); });
    void load();
    const timer = setInterval(() => void load(), HISTORY_POLL_MS);
    return () => { live = false; clearInterval(timer); };
  }, [days]);
  const repos = data ? [...new Set([...data.open, ...data.merged].map(pr => pr.repo))].sort() : [];
  const pick = (rows: HistoryPr[]) => repo === "all" ? rows : rows.filter(pr => pr.repo === repo);
  const merged = data ? pick(data.merged) : [], open = data ? pick(data.open) : [];
  const groups = data ? releaseGroups(merged, data.releases) : [];
  const shipped = new Set(merged.filter(pr => pr.release).map(pr => pr.release)).size;
  const waiting = groups.find(g => g.key === "pending")?.rows.length ?? 0;
  const failed = data?.repos.filter(r => r.error) ?? [];
  const row = (pr: HistoryPr, when: number | null) => <li key={`${pr.repo}#${pr.number}`}>
    <a className="rd-prh-num" href={pr.url} target="_blank" rel="noreferrer">#{pr.number}</a>
    <span className="rd-prh-title">{pr.title}</span>
    <span className="rd-prh-when">{when ? date(when) : ""}</span>
    <small className="rd-prh-meta">{[repo === "all" && repos.length > 1 ? pr.repo.split("/")[1] : null, pr.session ?? pr.head].filter(Boolean).join(" · ")}</small>
  </li>;
  return <section className="rd-prh" aria-label="Pull request history">
    <header className="rd-prh-head">
      <button className="rd-btn rd-btn-ghost rd-btn-sm" onClick={onBack}>← Home</button>
      <h2>Pull requests</h2>
      {data && <p className="rd-prh-summary"><b>{merged.length}</b> merged in {days} days · <b>{shipped}</b> {shipped === 1 ? "release" : "releases"} · <b>{waiting}</b> not released yet</p>}
    </header>
    {error && <p className="rd-widget-error" role="alert">Could not load pull requests: {error}</p>}
    {data?.problem && <p className="rd-widget-error" role="alert">{data.problem}</p>}
    {failed.map(r => <p key={r.repo} className="rd-prh-stale">{r.repo}: {r.error}. Showing what was saved before.</p>)}
    {!data && !error && <p className="rd-home-empty" role="status">Loading pull requests from GitHub…</p>}
    {data && <>
      <section className="rd-prh-open" aria-label="Open">
        <h3>Open <span>{open.length}</span></h3>
        {open.length ? <ol>{open.map(pr => row(pr, pr.created_at))}</ol> : <p className="rd-home-empty">No open pull requests.</p>}
      </section>
      <div className="rd-prh-filters">
        <span className="rd-prh-seg" role="group" aria-label="Merged in">{RANGES.map(n => <button key={n} aria-pressed={days === n} onClick={() => setDays(n)}>{n} days</button>)}</span>
        {repos.length > 1 && <span className="rd-prh-seg" role="group" aria-label="Repository">{["all", ...repos].map(r => <button key={r} aria-pressed={repo === r} onClick={() => setRepo(r)}>{r === "all" ? "All" : r.split("/")[1]}</button>)}</span>}
      </div>
      {groups.length ? groups.map(g => <section key={g.key} className="rd-prh-group" aria-label={g.title}>
        <h3 className={g.key === "pending" ? "pending" : undefined}>{g.title} <span>{[g.note, `${g.rows.length} PR${g.rows.length === 1 ? "" : "s"}`].filter(Boolean).join(" · ")}</span></h3>
        <ol>{g.rows.map(pr => row(pr, pr.merged_at))}</ol>
      </section>) : <p className="rd-home-empty">Nothing merged in the last {days} days.</p>}
    </>}
  </section>;
}
