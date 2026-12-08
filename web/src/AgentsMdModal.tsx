import { useEffect, useRef, useState } from "react";
import { sessionFetch } from "./hostTransport";
import { authHeaders } from "./api";
import { useToast } from "./ui";
import "./agentsRules.css";
import { useFeature } from "./edition";

interface Example { situation: string; do: string; avoid?: string; explanation?: string }
export interface Rule {
  id: string; text: string; scope: string; status: "active" | "candidate" | "rejected" | "retired";
  source: string; evidence: number; added: string; heading: string; note: string;
  title: string; explanation: string; when: string; examples: Example[]; exceptions: string[];
  revision: number; source_refs: string[];
}
type Content = Pick<Rule, "title" | "text" | "scope" | "explanation" | "when" | "examples" | "exceptions" | "heading">;
interface Proposal {
  id: string; status: "pending" | "accepted" | "rejected"; scope_override?: string;
  claim: string; memory_kind: string; source_refs: string[]; action: string; reason: string;
  target: { rule_id: string; base_revision: number } | null;
  changes: { rule?: Content; fields?: Partial<Content>; example?: Example } | null;
  context: { destination: string; text: string } | null;
}
interface Catalog { rules: Rule[]; proposals: Proposal[]; version: string; drift: boolean; text: string; rendered_text: string; managed: boolean }
const labels: Record<string, string> = { create_rule: "New rule", revise_rule: "Update existing rule", add_example: "Add example", attach_evidence: "Link evidence", no_change: "Already covered", retain_context: "Keep in context", needs_review: "Needs your review", ignore: "No memory change" };
const applicable = new Set(["create_rule", "revise_rule", "add_example", "attach_evidence"]);
const emptyContent = (): Content => ({ title: "", text: "", scope: "all", explanation: "", when: "", examples: [], exceptions: [], heading: "" });
const name = (r: Rule) => r.title || r.text.split("\n")[0];
const harnessName = (s: string) => s === "all" ? "All harnesses" : s === "codex" ? "Codex" : s === "claude-code" ? "Claude Code" : s;

function RuleAction({ label, hint = label, kind, disabled, onClick }: { label: string; hint?: string; kind: "back" | "edit"; disabled: boolean; onClick: () => void }) {
  const [dismissed, setDismissed] = useState(false);
  return <button className={`ar-icon-button${kind === "edit" ? " ar-edit" : ""}`} aria-label={label} disabled={disabled} onClick={onClick}
    onFocus={() => setDismissed(false)} onMouseEnter={() => setDismissed(false)} onKeyDown={event => { if (event.key === "Escape") { setDismissed(true); event.stopPropagation(); } }}>
    <svg aria-hidden="true" viewBox="0 0 24 24"><path d={kind === "back" ? "m14 6-6 6 6 6M8 12h12" : "m15 5 4 4M4 20l4-1L20 7a2.8 2.8 0 0 0-4-4L4 15z"} /></svg>
    {!dismissed && <span className="ar-icon-hint" aria-hidden="true">{hint}</span>}
  </button>;
}

function RuleContent({ rule, compact = false }: { rule: Partial<Rule>; compact?: boolean }) {
  const details = <>
    {rule.when && <p><strong>When:</strong> {rule.when}</p>}
    {rule.explanation && <p><strong>Why:</strong> {rule.explanation}</p>}
    {!!rule.exceptions?.length && <div><strong>Exceptions</strong><ul>{rule.exceptions.map((e, i) => <li key={i}>{e}</li>)}</ul></div>}
    {rule.examples?.map((e, i) => <div className="ar-example" key={i}><strong>{e.situation}</strong><p><b>Do:</b> {e.do}</p>{e.avoid && <p><b>Avoid:</b> {e.avoid}</p>}{e.explanation && <p>{e.explanation}</p>}</div>)}
  </>;
  return <div className="ar-content">
    {rule.title && <h3>{rule.title}{compact && rule.scope && rule.scope !== "all" && <span className="ar-runtime">{harnessName(rule.scope)}</span>}</h3>}
    {rule.text && <p>{rule.text}</p>}
    {compact && !rule.title && rule.scope && rule.scope !== "all" && <span className="ar-runtime ar-runtime-untitled">{harnessName(rule.scope)}</span>}
    {compact ? <details className="ar-rule-details"><summary>Details</summary>
      <p className="ar-small">{harnessName(rule.scope || "all")} · Revision {rule.revision}{rule.status !== "active" && ` · ${rule.status}`}</p>
      {details}
      {!!rule.source_refs?.length && <details><summary>Source evidence ({rule.source_refs.length})</summary>{rule.source_refs.map(ref => <p className="ar-source" key={ref}>{ref}</p>)}</details>}
    </details> : details}
  </div>;
}

export function AgentsMdModal({ dir, sessionKey = "", onClose }: { dir: string; sessionKey?: string; onClose: () => void }) {
  const toast = useToast();
  const suggestions = useFeature("rule_suggestions");
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [rules, setRules] = useState<Rule[]>([]);
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [tab, setTab] = useState("rules");
  const [query, setQuery] = useState("");
  const [section, setSection] = useState<string | null>(null);
  const editorRef = useRef<HTMLElement>(null);
  const [audience, setAudience] = useState("any");
  const [status, setStatus] = useState("active");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [replaceFile, setReplaceFile] = useState(false);
  const [editor, setEditor] = useState<{ id: string | null; content: Content } | null>(null);
  const [reload, setReload] = useState(0);
  const pathName = dir.split("/").filter(Boolean).pop() || dir;
  const adopt = (d: Catalog) => { setCatalog(d); setRules(d.rules); setProposals(d.proposals || []); setDirty(false); setReplaceFile(false); };
  useEffect(() => {
    let cancelled = false;
    setLoading(true); setError(""); setCatalog(null); setEditor(null); setDirty(false); setSection(null);
    sessionFetch(sessionKey, `/agents-md?dir=${encodeURIComponent(dir)}`).then(async r => {
      const d = await r.json(); if (!r.ok) throw new Error(d.error || "Could not load rules"); return d as Catalog;
    }).then(d => { if (!cancelled) adopt(d); }).catch(e => { if (!cancelled) setError(String(e.message)); }).finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [dir, sessionKey, reload]);
  useEffect(() => {
    if (!dirty) return;
    const prevent = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", prevent); return () => window.removeEventListener("beforeunload", prevent);
  }, [dirty]);

  const editorOpen = !!editor;
  useEffect(() => {
    if (!editorOpen) return;
    const previous = document.activeElement as HTMLElement | null;
    editorRef.current?.querySelector<HTMLInputElement>("input")?.focus();
    return () => previous?.focus();
  }, [editorOpen]);

  const post = async (url: string, body: unknown) => {
    const response = await sessionFetch(sessionKey, url, { method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body) });
    const d = await response.json(); if (!response.ok) throw new Error(d.error || `Request failed (${response.status})`); return d;
  };
  async function save() {
    if (!catalog || loading || busy) return;
    setBusy(true); setError("");
    try { const d = await post("/agents-md", { dir, rules, proposals, version: catalog.version, reconcile_drift: replaceFile }); adopt(d); toast("Rules saved — changes apply when instructions are next loaded"); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function suggest(draft?: Content) {
    if (!catalog || busy || !suggestions) return;
    setBusy(true); setError("");
    try {
      const d = await post("/agents-md/suggest", { dir, rules, ...(draft ? { draft } : {}) });
      setProposals(current => [...current, ...(d.proposals as Proposal[]).filter(p => !current.some(c => c.id === p.id))]);
      setDirty(true); setTab("suggestions"); setEditor(null);
      if (!d.proposals.length) toast("No new suggestions found");
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  const changeRule = (id: string, changes: Partial<Rule>) => { setRules(rs => rs.map(r => r.id === id ? { ...r, ...changes } : r)); setDirty(true); };
  const review = (id: string, decision: Proposal["status"]) => { setProposals(ps => ps.map(p => p.id === id ? { ...p, status: decision } : p)); setDirty(true); };
  const close = () => { if (!dirty || window.confirm("Discard unsaved rule changes?")) onClose(); };
  const matching = rules.filter(r => r.status === status && (audience === "any" || r.scope === audience) && `${r.title} ${r.text} ${r.explanation} ${r.heading} ${JSON.stringify(r.examples)}`.toLowerCase().includes(query.toLowerCase()));
  const sections = [...new Set(matching.map(r => r.heading || "General"))];
  const filtered = matching.filter(r => !section || (r.heading || "General") === section);
  const groups = [...new Set(filtered.map(r => r.heading || "General"))];
  const clearFilters = () => { setQuery(""); setAudience("any"); setStatus("active"); setSection(null); };
  const changedCount = rules.filter(r => JSON.stringify(r) !== JSON.stringify(catalog?.rules.find(saved => saved.id === r.id))).length
    + proposals.filter(p => JSON.stringify(p) !== JSON.stringify(catalog?.proposals.find(saved => saved.id === p.id))).length + (replaceFile ? 1 : 0);
  const scopes = [...new Set(["all", "codex", "claude-code", ...rules.map(r => r.scope)])];
  const pending = proposals.filter(p => p.status === "pending").length + rules.filter(r => r.status === "candidate").length;
  const setField = <K extends keyof Content>(field: K, value: Content[K]) => setEditor(e => e && ({ ...e, content: { ...e.content, [field]: value } }));
  const canSave = !!catalog && !loading && !busy && dirty && (!catalog.drift || replaceFile) && (catalog.managed || !catalog.text);

  return <section className="ar-page" aria-label="AGENTS.md rules page">
    <header className="ar-header">
      <RuleAction kind="back" label="Back to session" onClick={close} disabled={busy} />
      <h1><span>{pathName} / </span>AGENTS.md</h1><span className="ar-path">{dir}/AGENTS.md</span>
      <span className="ar-save-state" data-state={busy || loading ? "loading" : error ? "error" : dirty ? "dirty" : "saved"} role="status">{loading ? "Loading…" : busy ? "Working…" : !catalog ? "Not loaded" : dirty ? `${changedCount || 1} unsaved ${(changedCount || 1) === 1 ? "change" : "changes"}` : "Saved"}</span>
      {dirty && <button className="ar-text-button" disabled={busy} onClick={() => { if (catalog && window.confirm("Discard unsaved rule changes?")) { adopt(catalog); setError(""); } }}>Discard</button>}
      <button className="ar-primary" onClick={save} disabled={!canSave}>Save</button>
    </header>
    <div className="ar-layout"><aside className="ar-sidebar">
      <nav aria-label="Rule sections"><span className="ar-label">Sections</span>
        <button aria-current={!section ? "page" : undefined} onClick={() => { setSection(null); setTab("rules"); }}>All rules <span>{matching.length}</span></button>
        {sections.map(g => <button key={g} aria-current={section === g ? "page" : undefined} onClick={() => { setSection(g); setTab("rules"); }}>{g} <span>{matching.filter(r => (r.heading || "General") === g).length}</span></button>)}
      </nav>
      <div className="ar-scope"><span className="ar-label">Applies in</span><span>{pathName}</span><details className="ar-scope-help"><summary>About scope</summary><p>Rules apply in this directory. Harness labels narrow who receives them.</p><p>Global, named-agent, and session scopes are not available yet.</p></details></div>
    </aside>
    <main className="ar-main">
      <nav className="ar-tabs" aria-label="Rule views">
        <button aria-current={tab === "rules" ? "page" : undefined} onClick={() => setTab("rules")}>Rules <span>{rules.filter(r => r.status === "active").length}</span></button>
        <button aria-current={tab === "suggestions" ? "page" : undefined} onClick={() => setTab("suggestions")}>Suggestions <span className={pending ? "ar-pending" : undefined}>{pending}</span></button>
        <button aria-current={tab === "file" ? "page" : undefined} onClick={() => setTab("file")}>File preview</button>
      </nav>
      {loading && <p role="status">Loading rules…</p>}{error && <div className="ar-error" role="alert">{error} {!catalog && <button onClick={() => setReload(n => n + 1)}>Retry</button>}</div>}
      {catalog?.drift && <div className="ar-notice ar-warning"><strong>AGENTS.md has changes outside the rule editor.</strong><p>Compare the file with stored rules before replacing it. A backup will be kept.</p><button onClick={() => setTab("file")}>Compare files</button>{tab === "file" && <label><input type="checkbox" checked={replaceFile} onChange={e => { setReplaceFile(e.target.checked); setDirty(true); }} /> I reviewed the differences. Replace the file and keep a backup.</label>}</div>}
      {catalog && !catalog.managed && catalog.text && <div className="ar-notice">This is a handwritten AGENTS.md. Read it in File preview. Structured editing requires an explicit migration so no instructions are lost.<button onClick={() => setTab("file")}>Read file</button></div>}
      {tab === "rules" && <>
        <div className="ar-tools">
          <input aria-label="Search rules" placeholder="Search rules" value={query} onChange={e => setQuery(e.target.value)} />
          <select aria-label="Who it targets" value={audience} onChange={e => setAudience(e.target.value)}><option value="any">All harnesses</option>{scopes.map(s => <option key={s} value={s}>{s === "all" ? "Shared by all harnesses" : harnessName(s)}</option>)}</select>
          <select aria-label="Rule status" value={status} onChange={e => setStatus(e.target.value)}><option value="active">Active</option><option value="candidate">Candidates</option><option value="rejected">Rejected</option><option value="retired">Retired</option></select>
          <button className="ar-add" aria-label="Add rule" disabled={loading || busy || !catalog || (!catalog.managed && !!catalog.text)} onClick={() => setEditor({ id: null, content: emptyContent() })}>＋ Rule</button>
        </div>
        <div className="ar-list-summary">{filtered.length} {filtered.length === 1 ? "rule" : "rules"}{(query || audience !== "any" || status !== "active" || section) && <button className="ar-text-button" onClick={clearFilters}>Clear filters</button>}</div>
        {!loading && catalog && !filtered.length && <p className="ar-empty">{rules.length ? "No rules match these filters." : "No rules yet. Add your first instruction."}</p>}
        {groups.map(g => <section className="ar-group" key={g}><h2>{g}</h2>{filtered.filter(r => (r.heading || "General") === g).map(r => <article className="ar-rule" key={r.id}>
          <span className="ar-rule-number" aria-hidden="true">{String(rules.indexOf(r) + 1).padStart(2, "0")}</span>
          <div><RuleContent rule={r} compact />
            {r.status === "candidate" && <div className="ar-actions"><button disabled={busy} onClick={() => changeRule(r.id, { status: "active" })}>Accept</button><button disabled={busy} onClick={() => changeRule(r.id, { status: "rejected" })}>Reject</button></div>}
            {(r.status === "retired" || r.status === "rejected") && <button disabled={busy} onClick={() => changeRule(r.id, { status: "candidate" })}>Restore for review</button>}
          </div>
          <RuleAction kind="edit" label="Edit" hint={`Edit ${name(r)}`} onClick={() => setEditor({ id: r.id, content: { ...emptyContent(), ...r } })} disabled={busy} />
        </article>)}</section>)}
      </>}
      {tab === "suggestions" && <><div className="ar-tools"><h2>Suggestions</h2>{suggestions && <button onClick={() => suggest()} disabled={!catalog || busy}>Review corrections</button>}</div>{!proposals.length && <p className="ar-empty">No suggestions yet.</p>}{proposals.map(p => {
        const target = rules.find(r => r.id === p.target?.rule_id);
        return <article className="ar-proposal" data-action={p.action} data-status={p.status} key={p.id}><div className="ar-rule-heading"><strong className="ar-action-label">{labels[p.action] || p.action}</strong><span className="ar-status">{p.status === "accepted" && dirty ? "Accepted · save to apply" : p.status}</span></div><h3>{p.claim}</h3>{target && <p className="ar-small">Existing rule: {name(target)} · revision {p.target?.base_revision}</p>}{p.changes?.rule && <><RuleContent rule={p.changes.rule} /><label className="ar-proposal-scope">Applies in this directory to <select aria-label="Suggested rule harness" disabled={p.status !== "pending" || busy} value={p.scope_override || p.changes.rule.scope} onChange={e => { setProposals(ps => ps.map(x => x.id === p.id ? { ...x, scope_override: e.target.value } : x)); setDirty(true); }}>{[...new Set([...scopes, p.changes.rule.scope])].map(s => <option key={s} value={s}>{harnessName(s)}</option>)}</select></label></>}{p.changes?.fields && <div className="ar-diff"><div><h4>Current · revision {p.target?.base_revision}</h4><RuleContent rule={target || {}} /></div><div className="ar-suggested"><h4>Suggested</h4><RuleContent rule={{ ...target, ...p.changes.fields }} /><p>Scope: {harnessName(p.changes.fields.scope || target?.scope || "all")}</p></div></div>}{p.changes?.example && <RuleContent rule={{ examples: [p.changes.example] }} />}{p.context && <div className="ar-notice ar-context"><p>{p.context.text}</p><small>Observation only. No rule or checkpoint is created.</small></div>}<details className="ar-evidence"><summary>Reason and evidence ({p.source_refs.length})</summary><p>{p.reason}</p><p className="ar-small">{p.memory_kind}</p>{p.source_refs.map(ref => <div className="ar-source" key={ref}>{ref}</div>)}</details>{p.status === "pending" && <div className="ar-actions"><button onClick={() => review(p.id, "rejected")} disabled={busy}>Dismiss</button>{applicable.has(p.action) && <button className="ar-primary" disabled={busy} onClick={() => review(p.id, "accepted")}>Accept change</button>}</div>}{p.status !== "pending" && catalog?.proposals.find(x => x.id === p.id)?.status !== p.status && <button onClick={() => review(p.id, "pending")} disabled={busy}>Undo review</button>}</article>;
      })}</>}
      {tab === "file" && <>{dirty && <p className="ar-preview-note">Save changes to update the file preview.</p>}<div className="ar-diff ar-file"><div><h2>Current AGENTS.md</h2><pre>{catalog?.text || "No file yet."}</pre></div>{catalog?.drift && <div><h2>Stored rules</h2><pre>{catalog.rendered_text}</pre></div>}</div></>}
    </main></div>
    {editor && <div className="ar-editor-backdrop"><section ref={editorRef} className="ar-editor" onKeyDown={event => {
      if (event.key === "Escape" && !busy) { event.stopPropagation(); setEditor(null); }
      if (event.key === "Tab") {
        const elements = editorRef.current?.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary');
        const visible = [...(elements || [])].filter(el => el.getClientRects().length);
        const first = visible[0], last = visible[visible.length - 1];
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
      }
    }} role="dialog" aria-modal="true" aria-label={editor.id ? "Edit rule" : "Add rule"}><h2>{editor.id ? "Edit rule" : "Add rule"}</h2><p>{editor.id ? "Changes stay in the draft until you save." : suggestions ? "Compare this instruction with existing rules before adding it." : "Review existing rules before adding this instruction. Automatic comparison is unavailable in this edition."}</p><label>Title<input maxLength={120} value={editor.content.title} onChange={e => setField("title", e.target.value)} /></label><label>Instruction<textarea className="rd-rule-edit" rows={4} value={editor.content.text} onChange={e => setField("text", e.target.value)} /></label><div className="ar-form-row"><label>Harness<select value={editor.content.scope} onChange={e => setField("scope", e.target.value)}>{[...new Set([...scopes, editor.content.scope])].map(s => <option key={s} value={s}>{harnessName(s)}</option>)}</select></label><label>Section<input value={editor.content.heading} onChange={e => setField("heading", e.target.value)} /></label></div><details className="ar-editor-details"><summary>Details and examples</summary><label>Why<textarea rows={2} value={editor.content.explanation} onChange={e => setField("explanation", e.target.value)} /></label><label>When<input value={editor.content.when} onChange={e => setField("when", e.target.value)} /></label><label>Exceptions (one per line)<textarea rows={2} value={editor.content.exceptions.join("\n")} onChange={e => setField("exceptions", e.target.value.split("\n").filter(Boolean))} /></label><h3>Examples</h3>{editor.content.examples.map((example, i) => <fieldset key={i}><legend>Example {i + 1}</legend>{(["situation", "do", "avoid", "explanation"] as const).map(field => <label key={field}>{({ situation: "Situation", do: "Do", avoid: "Avoid", explanation: "Explanation" })[field]}<textarea rows={2} value={example[field] || ""} onChange={e => setField("examples", editor.content.examples.map((x, n) => n === i ? { ...x, [field]: e.target.value } : x))} /></label>)}<button onClick={() => setField("examples", editor.content.examples.filter((_, n) => n !== i))}>Remove example</button></fieldset>)}<button disabled={editor.content.examples.length >= 8} onClick={() => setField("examples", [...editor.content.examples, { situation: "", do: "" }])}>Add example</button></details><div className="ar-actions">{editor.id && rules.find(r => r.id === editor.id)?.status === "active" && <button className="ar-text-button ar-retire" disabled={busy} onClick={() => { changeRule(editor.id!, { status: "retired" }); setEditor(null); }}>Retire rule</button>}<button disabled={busy} onClick={() => setEditor(null)}>Cancel</button><button className="ar-primary" disabled={busy || !editor.content.text.trim() || !editor.content.title.trim()} onClick={() => {
      const content = { ...editor.content, examples: editor.content.examples.map(e => Object.fromEntries(Object.entries(e).filter(([, v]) => v.trim())) as unknown as Example) };
      if (editor.id) { const { title, text, scope, explanation, when, examples, exceptions, heading } = content; changeRule(editor.id, { title, text, scope, explanation, when, examples, exceptions, heading }); setEditor(null); }
      else { const { title, text, scope, explanation, when, examples, exceptions, heading } = content;
        if (suggestions) void suggest({ title, text, scope, explanation, when, examples, exceptions, heading });
        else {
          if (rules.some(r => r.scope === scope && r.text.trim().toLowerCase().replace(/\s+/g, " ") === text.trim().toLowerCase().replace(/\s+/g, " "))) { setError("This instruction already exists. Edit the existing rule."); return; }
          setRules(rs => [...rs, { id: crypto.randomUUID(), title, text, scope, explanation, when, examples, exceptions, heading, status: "active", source: "manual", evidence: 1, added: new Date().toISOString().slice(0, 10), note: "", revision: 1, source_refs: [] }]);
          setDirty(true); setEditor(null);
        }
      }
    }}>{busy ? "Reviewing…" : editor.id ? "Keep changes" : suggestions ? "Compare with existing rules" : "Keep new rule"}</button></div></section></div>}
  </section>;
}
