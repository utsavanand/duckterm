import { useCallback, useEffect, useRef, useState } from "react";
import { api, type DiffFile, type ReviewCards, type ReviewDiff, type ReviewHeader, type SentRecord } from "../../api";
import { Modal } from "../../ui";
import { ApproveDialog } from "../ApproveDialog";
import type { DesignData } from "../cardModel";
import { shortSha } from "../diffModel";
import { cardData, ChangesTab, HistoryTab, MapTab, ReadinessTab } from "./Boards";
import { ChatRail } from "./ChatRail";
import { FilesTab, type FileFilter, type LineNote } from "./FilesTab";
import { Glyph, StepLoader, type Step, type StepState } from "./Loader";
import { overall, readinessRows, type ReadyRow } from "./readiness";
import "@fontsource/geist-sans/latin-400.css";
import "@fontsource/geist-sans/latin-500.css";
import "@fontsource/geist-sans/latin-600.css";
import "@fontsource/geist-mono/latin-400.css";
import "@fontsource/geist-mono/latin-500.css";
import "./v2.css";

type Tab = "map" | "changes" | "files" | "ready" | "history";
const POLL_MS = 3000;

// Pull requests opened in this window, so going back to one shows it at once
// while it refreshes behind the page (owner: "once a pr loads once it should
// not have to load again"). The server keeps its own copy across windows.
type Seen = { header: ReviewHeader; diff: ReviewDiff | null; cards: ReviewCards | null; tab: Tab };
const seen = new Map<string, Seen>();
export function forgetOpenedReviews() { seen.clear(); }

function notesKey(repo: string, ref: string) { return `rv2-notes:${repo}:${ref}`; }
function loadNotes(repo: string, ref: string): LineNote[] {
  try { return JSON.parse(localStorage.getItem(notesKey(repo, ref)) ?? "[]") as LineNote[]; } catch { return []; }
}

export function ReviewV2({ repo, target, from, onBack }: { repo: string; target: string; from?: string; onBack: () => void }) {
  const key = `${repo}\n${target}`;
  const [header, setHeader] = useState<ReviewHeader | null>(() => seen.get(key)?.header ?? null);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<Tab>(() => seen.get(`${repo}\n${target}`)?.tab ?? "map");
  const [chat, setChat] = useState(false);
  const [diff, setDiff] = useState<ReviewDiff | null>(() => seen.get(key)?.diff ?? null);
  const [diffError, setDiffError] = useState("");
  const [whitespace, setWhitespace] = useState(true);
  const [cards, setCards] = useState<ReviewCards | null>(() => seen.get(key)?.cards ?? null);
  const [filter, setFilter] = useState<FileFilter | null>(null);
  const [focus, setFocus] = useState<{ path: string; line?: number; nonce: number } | null>(null);
  const [notes, setNotes] = useState<LineNote[]>(() => loadNotes(repo, target));
  const [requesting, setRequesting] = useState<string | null>(null);
  const [requestError, setRequestError] = useState("");
  const [draft, setDraft] = useState<ReadyRow | null>(null);
  const [records, setRecords] = useState<SentRecord[]>([]);
  const [current, setCurrent] = useState<string | null>(null);
  const [approving, setApproving] = useState(false);
  const [status, setStatus] = useState("");
  const [times, setTimes] = useState<{ pr?: number; diff?: number }>({});
  // "updating" while a shown copy refreshes; then when it was last confirmed.
  const [fresh, setFresh] = useState<"updating" | number | null>(() => seen.has(key) ? "updating" : null);
  const [newer, setNewer] = useState<{ header: ReviewHeader; diff: ReviewDiff } | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  // The whitespace setting of the diff on screen; load() always brings the default.
  const whitespaceShown = useRef(true);

  // Pull request, then diff: the diff needs the header's ref. A shown copy
  // stays on screen; if the branch moved, the new head waits behind "Show them".
  const load = useCallback(async (refresh: boolean) => {
    const shown = seen.get(key);
    setError(""); setDiffError(""); setFresh(shown ? "updating" : null);
    if (!shown) setTimes({});
    let started = performance.now();
    let next: ReviewHeader;
    try { next = await api.reviewHeader(repo, target, refresh); }
    catch (cause) { if (alive.current) { setError((cause as Error).message); setFresh(null); } return; }
    if (!alive.current) return;
    const moved = !!shown && !refresh && next.head_sha !== shown.header.head_sha;
    if (!moved) setHeader(next);
    if (!shown) setTimes({ pr: performance.now() - started });
    started = performance.now();
    let nextDiff: ReviewDiff;
    try { nextDiff = await api.reviewDiff(repo, next.ref, { whitespace: true, since: next.previous_head }); }
    catch (cause) { if (alive.current) { setDiffError((cause as Error).message); setFresh(null); } return; }
    if (!alive.current) return;
    if (!shown) setTimes(previous => ({ ...previous, diff: performance.now() - started }));
    if (moved) setNewer({ header: next, diff: nextDiff });
    else { setDiff(nextDiff); whitespaceShown.current = true; setWhitespace(true); }
    setFresh(Date.now());
  }, [repo, target, key]);
  useEffect(() => { void load(false); }, [load]);
  const ref = header?.ref;
  // Hiding whitespace changes is a different diff; the default comes with load().
  useEffect(() => {
    if (!header || whitespace === whitespaceShown.current) return;
    whitespaceShown.current = whitespace;
    void api.reviewDiff(repo, header.ref, { whitespace, since: header.previous_head })
      .then(result => { if (alive.current) { setDiff(result); setDiffError(""); } })
      .catch((cause: Error) => { if (alive.current) setDiffError(cause.message); });
  }, [repo, header, whitespace]);
  useEffect(() => {
    if (header) seen.set(key, { header, diff: whitespace ? diff : seen.get(key)?.diff ?? null, cards, tab });
  }, [key, header, diff, cards, whitespace, tab]);
  const loadCards = useCallback(async () => {
    if (!ref) return;
    try { const result = await api.reviewCards(repo, ref); if (alive.current) setCards(result); } catch { /* the boards show "not read yet" */ }
  }, [repo, ref]);
  useEffect(() => { void loadCards(); }, [loadCards]);
  // Fix requests already sent for this head, so a row stays marked after a reload.
  useEffect(() => {
    if (!ref) return;
    void api.reviewChat(repo, ref).then(result => { if (alive.current) setRecords(result.sent ?? []); }).catch(() => { /* rows show their fix button */ });
  }, [repo, ref]);
  const generating = !!cards && (cards.running || cards.cards.some(card => card.status === "pending" || card.status === "stale"));
  // A first open lands on Files when the cards are still being written.
  const landed = useRef(seen.has(key));
  useEffect(() => {
    if (landed.current || !diff || !cards) return;
    landed.current = true;
    if (generating) setTab("files");
  }, [diff, cards, generating]);
  useEffect(() => {
    if (!generating) return;
    const timer = setInterval(() => void loadCards(), POLL_MS);
    return () => clearInterval(timer);
  }, [generating, loadCards]);
  useEffect(() => { try { localStorage.setItem(notesKey(repo, target), JSON.stringify(notes)); } catch { /* notes stay for this visit */ } }, [repo, target, notes]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const el = event.target as HTMLElement | null;
      if (el && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) return;
      if (event.key === "c" && !event.metaKey && !event.ctrlKey) { event.preventDefault(); setChat(open => !open); }
      if (event.key === "Escape") setChat(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  async function generate() {
    if (!ref) return;
    try { setCards(await api.regenerateCards(repo, ref)); } catch (cause) { setStatus((cause as Error).message); }
  }
  async function mark(file: DiffFile, viewed: boolean) {
    if (!ref) return;
    setDiff(previous => previous && { ...previous, files: previous.files.map(f => f.path === file.path ? { ...f, viewed, stale: false } : f), counts: { ...previous.counts, viewed: previous.counts.viewed + (viewed ? 1 : -1) } });
    try { await api.markViewed(repo, ref, { path: file.path, hash: file.hash, viewed }); } catch (cause) { setStatus((cause as Error).message); }
  }
  const showFiles = useCallback((next: FileFilter) => { setFilter(next); setTab("files"); }, []);
  const openFile = useCallback((path: string, line?: number) => { setFocus({ path, line, nonce: Date.now() }); setFilter(null); setTab("files"); }, []);
  async function postRequest(body: string) {
    if (!ref) return;
    setRequestError("");
    try {
      const result = await api.reviewGithub(repo, ref, { event: "REQUEST_CHANGES", body, notes });
      const folded = result.folded ?? 0;
      setRequesting(null); setNotes([]);
      setStatus(folded ? `Changes requested on GitHub. ${folded} ${folded === 1 ? "note was" : "notes were"} on lines outside the diff, so GitHub took them in the review text.`
        : `Changes requested on GitHub${notes.length ? ` with ${notes.length} line ${notes.length === 1 ? "comment" : "comments"}` : ""}.`);
      void load(true);
    } catch (cause) { setRequestError((cause as Error).message); }
  }
  function requestChanges() { setRequestError(""); setRequesting(notes.length ? `Changes requested in ${notes.length} line ${notes.length === 1 ? "comment" : "comments"}.` : ""); }

  const pr = header?.pr ?? null;
  const row = header?.row ?? null;
  const list = cards?.cards ?? [];
  const design = cardData<DesignData>(list, "design");
  const ready = header ? overall(readinessRows(header, list)) : null;
  const canReview = !!(pr && header?.github && pr.state === "open");
  const tabs: { id: Tab; label: string; extra?: string; tone?: string }[] = [
    { id: "map", label: "Map", extra: "whole PR" }, { id: "changes", label: "Changes", extra: design ? String(design.changes.length) : undefined },
    { id: "files", label: "Files", extra: diff ? `${diff.counts.viewed}/${diff.files.length}` : undefined },
    { id: "ready", label: "Release readiness", extra: ready && ready.status !== "wait" ? (ready.status === "block" ? "not ready" : ready.status === "part" ? "open items" : "ready") : undefined, tone: ready?.status },
    { id: "history", label: "History" },
  ];
  const cardsDone = list.filter(card => card.status === "ready" || card.status === "omitted").length;
  if (generating && list.length) for (const item of tabs) if (item.id !== "files" && item.id !== "history") { item.extra = `${cardsDone}/${list.length}`; item.tone = "part"; }
  const opening = !diff;
  const stepOf = (done: boolean, failed: boolean, started: boolean): StepState => done ? "ok" : failed ? "fail" : started ? "run" : "wait";
  const steps: Step[] = [
    { id: "pr", name: "Pull request from GitHub", detail: error || "title, checks and reviews · branch fetched from origin", state: stepOf(!!header, !!error, true), ms: times.pr },
    { id: "diff", name: `Diff against ${header?.base ?? "the base branch"}`, detail: diffError || (diff ? `${diff.files.length} files` : "the files this pull request changes"), state: stepOf(!!diff, !!diffError, !!header), ms: times.diff },
    { id: "cards", name: "Review cards", detail: cards ? `${cardsDone} of ${list.length} ready · written by the model from the diff` : "starts once the pull request is read", state: stepOf(!!cards && !generating, false, !!header) },
  ];
  const sessionName = header?.session?.name ?? "the session";
  const sentLabel = (record: SentRecord) => record.to === "inbox" ? `Sent to ${sessionName} · waiting` : `Commented on #${pr?.number ?? ""}`;
  const sent: Record<string, string> = {};
  for (const record of records) if (record.row) sent[record.row] = sentLabel(record);
  const tabName = { map: null, changes: "Changes", files: null, ready: "Release readiness", history: "History" }[tab];
  const crumb = [pr ? `PR #${pr.number}` : header?.branch ?? target, tabName, ...(tab === "files" ? [filter?.label, current?.split("/").pop()] : [])].filter(Boolean) as string[];

  return <section className="rv2" aria-label="Review workspace">
    <header className="rv2-top">
      <button className="rv2-back" onClick={onBack}>← Pull requests</button>
      <div className="rv2-title">
        <h2>{pr ? `#${pr.number} ${pr.title}` : header?.branch ?? target}</h2>
        {header && <p className="rv2-meta">
          <code>{header.branch} → {header.base}</code>
          <span>{header.commits} {header.commits === 1 ? "commit" : "commits"}{row?.size ? ` · ${row.size.files} files` : ""}</span>
          {row?.size && <span><span className="add">+{row.size.additions}</span> <span className="del">−{row.size.deletions}</span></span>}
          {row && <span className={`rv2-tag${row.status === "conflict" || row.status === "ci_failing" ? " bad" : ""}`}>{row.label}</span>}
          {(header.session?.name ?? from) && <span>from {header.session?.name ?? from}</span>}
          <span>head {shortSha(header.head_sha)}</span>
        </p>}
        {error && !opening && <p className="rv2-note" role="alert">{error}</p>}
        {status && <p className="rv2-note" role="status">{status}</p>}
      </div>
      <div className="rv2-actions">
        {fresh === "updating" && <span className="rv2-fresh is-live" role="status"><Glyph state="run" /> Updating…</span>}
        {typeof fresh === "number" && <span className="rv2-fresh">Up to date · {new Date(fresh).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>}
        {header && <button onClick={() => { void load(true); void loadCards(); }} disabled={fresh === "updating"}>Refresh</button>}
        {header?.github && <a className="rv2-hide-narrow" href={pr ? pr.url : `https://github.com/${header.github}/tree/${header.branch}`} target="_blank" rel="noreferrer">Open on GitHub</a>}
        {canReview && <button onClick={requestChanges}>Request changes{notes.length ? ` · ${notes.length} ${notes.length === 1 ? "note" : "notes"}` : ""}</button>}
        {canReview && pr && <button className="primary" onClick={() => setApproving(true)}>Approve…</button>}
      </div>
    </header>
    <div className="rv2-tabs" role="tablist" aria-label="Review views">
      {tabs.map(item => <button key={item.id} role="tab" id={`rv2-${item.id}-tab`} aria-selected={!opening && tab === item.id} aria-controls={`rv2-${item.id}`} disabled={opening} onClick={() => setTab(item.id)}>
        {item.label}{item.extra && !opening && <small className={item.tone ? `is-${item.tone}` : undefined}>{item.extra}</small>}
      </button>)}
      {!opening && <span className="rv2-crumb" aria-label="Where you are">{crumb.map((part, i) => <span key={i}>{i === 0 ? <b>{part}</b> : part}</span>)}</span>}
    </div>
    {newer && <div className="rv2-strip is-news" role="status">
      <span>New commits on this branch since you opened it</span>
      <button className="primary" onClick={() => { setHeader(newer.header); setDiff(newer.diff); setNewer(null); whitespaceShown.current = true; setWhitespace(true); }}>Show them</button>
    </div>}
    {!opening && generating && list.length > 0 && <div className="rv2-strip" role="status">
      <Glyph state="run" /><span>Review cards {cardsDone} of {list.length}</span>
      <span className="rv2-bar"><i style={{ width: `${cardsDone / list.length * 100}%` }} /></span>
      <span className="rv2-dim">Map, Changes and Release readiness fill in as they arrive</span>
    </div>}
    <div className="rv2-body">
      <div className="rv2-main">
        {opening && <StepLoader title={pr ? `#${pr.number}` : /^\d+$/.test(target) ? `#${target}` : target} repoName={header?.repo_name ?? repo.split("/").pop() ?? repo}
          steps={steps} onRetry={() => void load(false)} onBack={onBack} />}
        {header && !opening && <>
          <div id="rv2-map" role="tabpanel" aria-labelledby="rv2-map-tab" hidden={tab !== "map"} className="rv2-panel scroll">
            <MapTab header={header} diff={diff} cards={list} onGenerate={() => void generate()} generating={generating} onFiles={showFiles} />
          </div>
          <div id="rv2-changes" role="tabpanel" aria-labelledby="rv2-changes-tab" hidden={tab !== "changes"} className="rv2-panel scroll">
            <ChangesTab cards={list} generating={generating} onGenerate={() => void generate()} onFiles={showFiles} />
          </div>
          <div id="rv2-files" role="tabpanel" aria-labelledby="rv2-files-tab" hidden={tab !== "files"} className="rv2-panel">
            <FilesTab active={tab === "files"} header={header} diff={diff} cards={list} changes={design?.changes ?? []} error={diffError} onCurrent={setCurrent} onOpenFile={openFile} whitespace={whitespace} onWhitespace={setWhitespace} focus={focus}
              filter={filter} onClearFilter={() => setFilter(null)} onMark={(file, viewed) => void mark(file, viewed)} onNote={note => setNotes(previous => [...previous, note])} />
          </div>
          <div id="rv2-ready" role="tabpanel" aria-labelledby="rv2-ready-tab" hidden={tab !== "ready"} className="rv2-panel scroll">
            <ReadinessTab header={header} cards={list} onGenerate={() => void generate()} generating={generating} sent={sent} onDraft={row => { setDraft(row); setChat(true); }} />
          </div>
          <div id="rv2-history" role="tabpanel" aria-labelledby="rv2-history-tab" hidden={tab !== "history"} className="rv2-panel scroll">
            <HistoryTab header={header} cards={list} generating={generating} onGenerate={() => void generate()} />
          </div>
        </>}
      </div>
      {chat && header ? <ChatRail header={header} notes={notes} draft={draft} sent={records} sentLabel={sentLabel} onOpenFile={openFile}
        onRequest={body => { setRequestError(""); setRequesting(body); }} onRequestNotes={canReview ? requestChanges : null}
        onRemoveNote={index => setNotes(previous => previous.filter((_, i) => i !== index))} onClose={() => setChat(false)}
        onDraftDone={record => { setDraft(null); if (record) setRecords(previous => [...previous, record]); }} />
        : <button className="rv2-chatrail" onClick={() => setChat(true)} title="Open chat (c)">Chat · notes{notes.length ? ` ${notes.length}` : ""} · <kbd>c</kbd></button>}
    </div>
    {approving && pr && <ApproveDialog repo={repo} target={target} prNumber={pr.number} onClose={() => setApproving(false)} onApproved={() => void load(true)} />}
    {requesting !== null && <Modal title="Request changes on GitHub" onClose={() => setRequesting(null)}>
      <form className="rv2-fixform" onSubmit={event => { event.preventDefault(); void postRequest(requesting); }}>
        <p className="rv2-dim">Posts a request-changes review on {pr ? `#${pr.number}` : "this PR"} as you{notes.length === 1 ? ", with your line note as a comment on its line" : notes.length ? `, with your ${notes.length} line notes as comments on their lines` : ""}. Nothing is sent until you click Post.</p>
        <textarea rows={notes.length ? 4 : 12} aria-label="Review body" value={requesting} onChange={event => setRequesting(event.target.value)} />
        {notes.length > 0 && <ul className="rv2-notelist" aria-label="Line comments">{notes.map((note, i) => <li key={i}><code>{note.path}:{note.from}{note.to !== note.from ? `–${note.to}` : ""}</code> {note.text}</li>)}</ul>}
        {requestError && <p className="rv2-note" role="alert">GitHub refused the review: {requestError}</p>}
        <div className="rv2-fixactions">
          <button type="button" onClick={() => setRequesting(null)}>Cancel</button>
          <button className="primary" disabled={!requesting.trim()}>Post as review</button>
        </div>
      </form>
    </Modal>}
  </section>;
}
