import { ChatProgress, useChatProgress, AgentReplyProgress } from "./ChatProgress";
import { useEffect, useRef, useState } from "react";
import { api, FolderMessagePlan, KitTeam, OracleExchange } from "./api";
import { FolderRecipient, FolderRecipientPicker } from "./FolderRecipientPicker";
import { Modal } from "./ui";
import { ArtifactsView } from "./ArtifactsView";
import { desktop } from "./desktop";
import { modelHtml } from "./render";
import "./folderView.css";
import "./folderDetails.css";
import { FolderDetails, FolderActions } from "./FolderDetails";
import { PrList } from "./review/PrList";
import { ReviewWorkspace } from "./review/ReviewWorkspace";
import type { PrRow } from "./api";
import { Feature, useEdition } from "./edition";
import { WorkspaceFlows } from "./Autopilot";

const TABS = ["overview", "chat", "artifacts", "prs", "flows"] as const;
type Tab = (typeof TABS)[number];
const TAB_LABELS: Record<Tab, string> = { overview: "Overview", chat: "Chat", artifacts: "Artifacts", prs: "Pull requests", flows: "Flows" };
const TAB_FEATURES: Record<Tab, Feature> = { overview: "overview", chat: "folder_chat", artifacts: "artifacts", prs: "pr_review", flows: "autopilot" };

// Folder panels are ordinary internal components; sessions remain in the tree.
export function FolderView({ folder, initialTab, ...actions }: { folder: string; initialTab?: Tab } & FolderActions) {
  const [details, setDetails] = useState(() => window.innerWidth >= 1250);
  const [team, setTeam] = useState<KitTeam | null>(null);
  const { has, id: editionId } = useEdition();
  useEffect(() => {
    if (!has("skill_kits")) return;
    let cancelled = false;
    (async () => {
      try {
        const d = await api.kitsTeams();
        if (!cancelled) setTeam(d.teams.find((t) => t.folder === folder) ?? null);
      } catch { /* no teams yet, or an edition without kits */ }
    })();
    return () => { cancelled = true; };
  }, [folder, has]);
  useEffect(() => {
    const media = window.matchMedia("(max-width: 1249px)");
    const collapse = () => { if (media.matches) setDetails(false); };
    media.addEventListener("change", collapse); return () => media.removeEventListener("change", collapse);
  }, []);
  const [chosenTab, setTab] = useState<Tab>(initialTab ?? "chat");
  const [review, setReview] = useState<{ repo: string; ref: string; from?: string } | null>(null);
  const openReview = (row: PrRow) => setReview({ repo: row.repo, ref: row.pr ? String(row.pr.number) : row.branch, from: row.session?.name });
  const tabs = useRef<HTMLDivElement>(null);
  // Autopilot is managed from Full's sidebar, so its Flows tab is Full-only too.
  const shown = TABS.filter(name => has(TAB_FEATURES[name]) && (name !== "flows" || editionId === "full"));
  const tab = shown.includes(chosenTab) ? chosenTab : shown.includes("chat") ? "chat" : shown[0];
  const detailsAvailable = has("overview") && tab !== "overview";
  return <section className={`rd-folder-view rd-folder-with-details${details && detailsAvailable ? " details-open" : ""}`} aria-label={`Workspace ${folder}`}>
    <div className="rd-folder-main"><header className="rd-folder-heading">{detailsAvailable && <button className="rd-btn rd-btn-ghost rd-btn-sm rd-folder-details-toggle" aria-expanded={details} onClick={() => setDetails(!details)}>{details ? "Hide details" : "Details"}</button>}<small>{team ? "Team" : "Workspace"}</small><h1>{folder.split("/").pop()}</h1><p>{folder}{team ? ` · ${team.team} from ${team.kit}` : ""} · Includes nested workspaces{desktop() ? " · This Mac" : ""}</p></header>
    {team && <TeamRoles team={team} onNewSession={actions.onNewSession} />}
    <div ref={tabs} className="rd-folder-tabs" role="tablist" aria-label="Workspace views" onKeyDown={event => {
      if (!shown.length || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault();
      const index = shown.indexOf(tab);
      const next = event.key === "Home" ? shown[0] : event.key === "End" ? shown[shown.length - 1] : shown[(index + (event.key === "ArrowRight" ? 1 : shown.length - 1)) % shown.length];
      setTab(next);
      tabs.current?.querySelector<HTMLButtonElement>(`#folder-${next}-tab`)?.focus();
    }}>
      {shown.map(name => <button key={name} id={`folder-${name}-tab`} role="tab" aria-controls={`folder-${name}`} aria-selected={tab === name} tabIndex={tab === name ? 0 : -1} onClick={() => setTab(name)}>{TAB_LABELS[name]}</button>)}
    </div>
    {tab === "overview" && has("overview") && <div id="folder-overview" role="tabpanel" aria-labelledby="folder-overview-tab" className="rd-folder-overview-panel"><FolderDetails key={folder} folder={folder} presentation="overview" {...actions} /></div>}
    {has("folder_chat") && <div id="folder-chat" role="tabpanel" aria-labelledby="folder-chat-tab" className="rd-folder-chat-panel" hidden={tab !== "chat"}><FolderChat key={folder} folder={folder} active={tab === "chat"} /></div>}
    <div id="folder-artifacts" role="tabpanel" aria-labelledby="folder-artifacts-tab" className="rd-folder-artifacts-panel" hidden={tab !== "artifacts"}>{tab === "artifacts" && has("artifacts") && <ArtifactsView key={folder} folder={folder} />}</div>
    <div id="folder-prs" role="tabpanel" aria-labelledby="folder-prs-tab" className="rd-folder-prs-panel" hidden={tab !== "prs"}>{tab === "prs" && has("pr_review") && review && <ReviewWorkspace key={`${review.repo}:${review.ref}`} repo={review.repo} target={review.ref} from={review.from} onBack={() => setReview(null)} />}{tab === "prs" && has("pr_review") && !review && <PrList key={folder} scope={{ kind: "folder", folder }} active={tab === "prs"} onOpenSession={actions.onOpenSession} onReview={openReview} />}</div>
    <div id="folder-flows" role="tabpanel" aria-labelledby="folder-flows-tab" className="rd-folder-flows-panel" hidden={tab !== "flows"}>{tab === "flows" && has("autopilot") && <WorkspaceFlows key={folder} workspace={folder} />}</div>
    </div>{details && detailsAvailable && <FolderDetails key={folder} folder={folder} onClose={() => setDetails(false)} {...actions} />}
  </section>;
}

function FolderChat({ folder, active }: { folder: string; active: boolean }) {
  const [messages, setMessages] = useState<OracleExchange[]>([]);
  const [question, setQuestion] = useState("");
  const progress = useChatProgress();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [retry, setRetry] = useState(0);
  const [recipient, setRecipient] = useState<FolderRecipient | null>(null);
  const [picker, setPicker] = useState<string | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [plan, setPlan] = useState<FolderMessagePlan & { question: string; key: string; error?: string } | null>(null);
  const submission = useRef<{ signature: string; key: string }>();
  const unsent = useRef<{ signature: string; key: string }>();
  const log = useRef<HTMLDivElement>(null);
  const mounted = useRef(false);
  const sending = useRef(false);
  const input = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    let cancelled = false;
    setLoaded(false);
    setError("");
    void api.folderChat(folder).then(result => {
      if (!cancelled) { setMessages(result.messages); setLoaded(true); }
    }).catch((cause: Error) => { if (!cancelled) setError(`Could not load this workspace’s conversation: ${cause.message}`); });
    return () => { cancelled = true; };
  }, [folder, retry]);
  useEffect(() => {
    if (!active || !loaded || !messages.some(m => m.dispatch?.recipients.some(r => ["queued", "accepted", "read"].includes(r.status)))) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const result = await api.folderChat(folder);
        if (!cancelled && !sending.current) setMessages(previous => JSON.stringify(previous) === JSON.stringify(result.messages) ? previous : result.messages);
      } catch { /* Keep the last delivered messages; send errors remain visible. */ }
      finally { if (!cancelled) timer = setTimeout(() => void refresh(), 3000); }
    }
    timer = setTimeout(() => void refresh(), 3000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, folder, loaded, messages]);
  useEffect(() => { if (log.current) log.current.scrollTop = log.current.scrollHeight; }, [messages, pending]);
  function choose(target: FolderRecipient | null) {
    setRecipient(target);
    setPicker(null);
    if (target) setQuestion(value => value.replace(/@[^@\n]*$/, ""));
    input.current?.focus();
  }
  function send() {
    if (!question.trim() || sending.current) return;
    setPicker(null);
    if (recipient?.kind === "folder") setReviewing(true);
    else void ask();
  }
  async function ask(text = question, answerOnly = false, assign = false) {
    const value = text.trim();
    if (!loaded || sending.current || !value) return;
    sending.current = true;
    setPending(value);
    setError("");
    setQuestion("");
    const target = answerOnly ? null : recipient;
    try {
      const signature = JSON.stringify([target, value, assign, answerOnly]);
      if (!submission.current || submission.current.signature !== signature) submission.current = { signature, key: crypto.randomUUID() };
      const result = await progress.run<{ exchange: OracleExchange } | { plan: FolderMessagePlan }>(id => target ? api.folderDispatch(folder, {
        assign, identity: target.identity, target: { kind: target.kind, id: target.id }, text: value,
        request_key: submission.current!.key, recipients: target.recipients.filter(r => r.eligible).map(r => r.session_id),
      }, id) : api.fleetAsk(value, folder, answerOnly ? undefined : submission.current!.key, undefined, id), target ? "sending" : "starting");
      if (assign) window.dispatchEvent(new Event("folder-tasks-refresh"));
      if ("plan" in result) {
        // Asking again after Cancel yields the same plan; reusing its key means
        // a send whose response was lost cannot be delivered a second time.
        const { identity, target, text, recipients } = result.plan;
        const signature = JSON.stringify([identity, target, text, recipients.map(r => r.session_id)]);
        if (unsent.current?.signature !== signature) unsent.current = { signature, key: crypto.randomUUID() };
        if (mounted.current) setPlan({ ...result.plan, question: value, key: unsent.current.key });
      } else if (mounted.current) append(result.exchange);
      submission.current = undefined;
    } catch (cause) {
      if (mounted.current) { setError((cause as Error).message); setQuestion(current => current || value); }
    } finally {
      sending.current = false;
      if (mounted.current) { setPending(null); input.current?.focus(); }
    }
  }
  function append(exchange: OracleExchange) {
    setMessages(previous => exchange.dispatch && previous.some(m => m.dispatch?.request_key === exchange.dispatch?.request_key) ? previous : [...previous, exchange]);
  }
  async function confirmPlan() {
    if (!plan || sending.current) return;
    sending.current = true;
    setPending(plan.text);
    try {
      const result = await progress.run(id => api.folderDispatch(folder, { identity: plan.identity, target: plan.target, text: plan.text, request_key: plan.key, recipients: plan.recipients.map(r => r.session_id) }, id), "sending");
      unsent.current = undefined;
      if (mounted.current) { append(result.exchange); setPlan(null); }
    } catch (cause) {
      if (mounted.current) setPlan(current => current && { ...current, error: (cause as Error).message });
    } finally {
      sending.current = false;
      if (mounted.current) setPending(null);
    }
  }
  function cancelPlan() {
    if (sending.current) return;
    if (plan) setQuestion(current => current || plan.question);
    setPlan(null);
    input.current?.focus();
  }
  return <div className="rd-folder-chat">
    <div className="rd-folder-chat-heading"><h2>Workspace chat</h2><span>Ask or message a session</span></div>
    <p className="rd-folder-intro">Answers from {folder} and its nested workspaces{desktop() ? " on this Mac" : ""}.</p>
    <div ref={log} className="rd-folder-conversation" aria-live="polite" aria-label="Workspace conversation">
      {!loaded && !error && <p role="status">Loading conversation…</p>}
      {loaded && messages.length === 0 && !pending && <p className="rd-folder-intro">Ask what needs your attention or what the sessions in this workspace are working on.</p>}
      {messages.map((message, index) => <div className="rd-folder-exchange" key={`${message.at}-${index}`}><div className="rd-folder-question"><small>You{message.dispatch?.assigned ? " · Assigned" : ""}{message.dispatch ? ` → ${message.dispatch.label}` : ""}</small><p>{message.q}</p></div>{message.dispatch ? <div className="rd-folder-delivery">{message.dispatch.recipients.map(r => <div key={r.message_id}><AgentReplyProgress at={message.at} status={r.status} answeredAt={r.answered_at} name={r.name} /><small>{r.name} · {({ queued: "Queued in inbox", accepted: "Accepted", read: "Read", answered: "Answered", declined: "Declined", expired: "Expired", cancelled: "Cancelled", blocked: "Access changed" })[r.status]}</small>{r.answer && <div className="rd-folder-answer"><small>{r.name} · Reply</small><div dangerouslySetInnerHTML={{ __html: modelHtml(r.answer) }} /></div>}</div>)}</div> : <div className="rd-folder-answer"><small>Workspace answer</small><div dangerouslySetInnerHTML={{ __html: modelHtml(message.a) }} /><ChatProgress value={message.progress} /></div>}</div>)}
      {pending !== null && <div className="rd-folder-exchange"><div className="rd-folder-question"><small>You</small><p>{pending}</p></div><ChatProgress value={progress.value} startedAt={progress.startedAt} /></div>}
    </div>
    {!pending && progress.value?.state === "finished" && !progress.saved && <ChatProgress value={progress.value} complete="Ready" />}
      {!pending && progress.value?.state === "failed" && <ChatProgress value={progress.value} />}
      {error && <div className="rd-folder-error" role="alert">{error}{!loaded && <button className="rd-btn rd-btn-sm" onClick={() => setRetry(n => n + 1)}>Retry</button>}</div>}
    <div className="rd-folder-suggestions">{["What needs my attention?", "What is this workspace working on?"].map(text => <button key={text} disabled={!loaded || pending !== null} onClick={() => void ask(text, true)}>{text}</button>)}</div>
    <form className="rd-folder-compose" onSubmit={event => { event.preventDefault(); send(); }}>
      {recipient && <div className="rd-folder-target"><span>@{recipient.name} · {recipient.kind === "folder" ? "Nested workspace" : "Session"}</span><button type="button" aria-label="Remove recipient" disabled={pending !== null} onClick={() => choose(null)}>×</button></div>}
      {picker !== null && <FolderRecipientPicker folder={folder} query={picker} onPick={choose} onClose={() => { setPicker(null); input.current?.focus(); }} />}
      <textarea ref={input} disabled={pending !== null} aria-label="Ask this workspace" placeholder="Ask about this workspace, or type @ to message a session…" rows={2} maxLength={8000} value={question} onChange={event => { setQuestion(event.target.value); const match = event.target.value.match(/@([^@\n]*)$/); setPicker(match ? match[1] : null); }} onKeyDown={event => {
        if (event.key === "ArrowDown" && picker !== null) { event.preventDefault(); document.querySelector<HTMLButtonElement>('#folder-recipient-picker button[role="option"]:not(:disabled)')?.focus(); return; }
        if (event.key === "Escape") { setPicker(null); return; }
        if (picker !== null && event.key === "Enter") { event.preventDefault(); return; }
        if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send(); }
      }} />
      <div><span><button type="button" className="rd-folder-mention" aria-label="Choose recipient" disabled={pending !== null} onClick={() => setPicker(picker === null ? "" : null)}> @ </button> {recipient ? recipient.kind === "folder" ? "Broadcast to nested workspace" : "Direct message" : "Workspace answer"}</span>{recipient?.kind === "session" && <button type="button" className="rd-btn rd-btn-sm" disabled={!loaded || pending !== null || !question.trim()} onClick={() => void ask(question, false, true)}>Assign &amp; send</button>}<button className="rd-btn rd-btn-primary rd-btn-sm" disabled={!loaded || pending !== null || !question.trim()}>{recipient ? recipient.kind === "folder" ? "Review recipients" : `Send to ${recipient.name}` : "Ask"}</button></div>
    </form>
    <p className="rd-folder-helper">{recipient ? recipient.kind === "folder" ? "Review who receives your message before sending. Replies are optional." : "Send a message, or choose Assign & send to create a task with the same message." : "Ask about this workspace, or tell me who to message and what to say. Use @ to choose a recipient."}</p>
    {reviewing && recipient && <Modal title="Review recipients" onClose={() => setReviewing(false)}>
      <section role="dialog" aria-label="Review recipients">
      <p>Message {recipient.name} and its nested workspaces.</p>
      <ul>{recipient.recipients.map(r => <li key={r.session_id}>{r.name} · {r.eligible ? r.state : `Skipped: ${r.reason}`}</li>)}</ul>
      <p className="rd-folder-review-text">{question}</p>
      <p>Each recipient receives your inbox message. Replies are optional.</p>
      <button className="rd-btn rd-btn-ghost" onClick={() => setReviewing(false)}>Cancel</button>
      <button className="rd-btn rd-btn-primary" onClick={() => { setReviewing(false); void ask(); }}>Send to {recipient.recipients.filter(r => r.eligible).length} sessions</button>
      </section>
    </Modal>}
    {plan && <Modal title="Confirm message" onClose={cancelPlan}>
      <section role="dialog" aria-label="Confirm message">
      <p>Nothing has been sent yet. Check who receives this message and its exact wording.</p>
      <p>To {plan.target.kind === "folder" ? `everyone in ${plan.label}` : plan.label}:</p>
      <ul>{plan.recipients.map(r => <li key={r.session_id}>{r.name}</li>)}</ul>
      <p className="rd-folder-review-text">{plan.text}</p>
      {plan.error && <div className="rd-folder-error" role="alert">{plan.error}</div>}
      <button className="rd-btn rd-btn-ghost" disabled={pending !== null} onClick={cancelPlan}>Cancel</button>
      <button className="rd-btn rd-btn-primary" disabled={pending !== null} onClick={() => void confirmPlan()}>Send to {plan.recipients.length === 1 ? plan.recipients[0].name : `${plan.recipients.length} sessions`}</button>
      </section>
    </Modal>}
  </div>;
}

// A team is a workspace with a procedure: one card per role, with the skills
// the role uses and the rules that bind it. Agents are started into the
// workspace with New session; matching them to roles by name is next.
function TeamRoles({ team, onNewSession }: { team: KitTeam; onNewSession?: () => void }) {
  const rules = (role: string) => team.rules.filter((r) => r.role === role).map((r) => {
    if (typeof r.review_by === "string") return `reviewed by ${r.review_by}`;
    if (Array.isArray(r.may_not)) return `may not ${r.may_not.join(", ")}`;
    return Object.entries(r).filter(([k]) => k !== "role").map(([k, v]) => `${k} ${String(v)}`).join(", ");
  });
  return (
    <section className="rd-team-roles" aria-label="Team roles">
      {Object.entries(team.roles).map(([role, spec]) => (
        <div className="rd-team-role" key={role}>
          <div className="rd-team-role-name">{role}</div>
          {spec.purpose && <div className="rd-team-role-purpose">{spec.purpose}</div>}
          <div className="rd-team-role-meta">{[...spec.skills.map((s) => `/${s}`), ...rules(role)].join(" · ")}</div>
          {onNewSession && <button className="rd-btn rd-btn-ghost rd-btn-sm" onClick={onNewSession}>New session as {role}</button>}
        </div>
      ))}
    </section>
  );
}
