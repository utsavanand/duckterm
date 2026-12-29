import { useState } from "react";
import { api, RelayNote, RelayRule } from "./api";
import { ago } from "./tower";

function label(n: RelayNote): string {
  if (n.kind === "approval") return "Approval";
  if (n.kind === "choice") return "Question";
  return n.urgency === "offer" ? "Offer" : "Needs you";
}

function when(ts: number): string {
  const d = new Date(ts);
  const today = new Date().toDateString() === d.toDateString();
  return today
    ? d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" });
}

// What happened to a closed note, in words.
export function closedLine(n: RelayNote): string {
  if (n.status === "ended") return "The session stopped before this was answered.";
  if (n.moved_on) return "The agent carried on without an answer.";
  if (n.status === "handled") {
    return n.kind === "question"
      ? "Answered in its terminal."
      : "Handled elsewhere, or the agent moved on.";
  }
  // Never worded as the owner's answer: Oracle decided it under a delegation.
  if (n.answered_by?.startsWith("delegation")) return `Decided by Oracle under ${n.answered_by}: ${n.decided ?? "approved"} ${n.why ?? ""}`.trim();
  const by = n.answered_by && n.answered_by !== "owner" ? `Answered by ${n.answered_by}: ` : "";
  if (n.kind === "approval") {
    const verb = n.answer === "approve" ? "approved" : "denied";
    return `${by ? by + verb : "You " + verb}. ${n.route === "keystroke" ? "Oracle pressed the key in its terminal." : "Relayed through the approval request."}`;
  }
  if (n.kind === "choice") return `You chose "${n.answer}". Oracle selected it in its menu.`;
  const said = `${by ? by + "replied" : "You replied"} "${n.answer}".`;
  if (n.route === "inbox") {
    return `${said} It couldn't be typed right now${n.route_reason ? ` (${n.route_reason.split(".")[0].toLowerCase()})` : ""}, so it's in its inbox and Oracle will nudge it.`;
  }
  if (n.route === "prompt-stuck") return `${said} Typed into its prompt, but it didn't submit. Press Enter in its terminal.`;
  return `${said} Typed into its prompt.`;
}

export function NoteCard({
  note,
  rules,
  onChange,
  onPropose,
  onOpenTerminal,
}: {
  note: RelayNote;
  rules: RelayRule[];
  onChange: () => void;
  // Without it there is no chat to draft a rule in, so no rule button.
  onPropose?: (text: string) => void;
  onOpenTerminal?: (key: string) => void;
}) {
  const [reply, setReply] = useState(note.suggestion?.reply ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const open = note.status === "open";
  const waiting = open && note.urgency !== "offer";
  const draftRule = note.suggestion ? rules.find((r) => r.id === note.suggestion?.rule_id) : undefined;

  async function answer(value: string | number, then?: () => void) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await api.relayAnswer(note.id, value);
      then?.();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      onChange();
    }
  }

  return (
    <div className={`rd-relay-note${waiting ? " open" : ""}${open && note.urgency === "offer" ? " offer" : ""}`} data-note={note.id} role="group" aria-label={`${label(note)} from ${note.name}`}>
      <div className="rd-relay-head">
        <span className="rd-relay-kind">{label(note)}</span>
        <b>{note.name}</b>
        <span className="rd-relay-meta">
          {[note.folder, note.runtime].filter(Boolean).join(" · ")} · {when(note.created_at)}
        </span>
      </div>
      {note.kind === "approval" && (
        <div>
          Wants to run <code>{note.detail || note.tool}</code>
          {note.tool && note.tool !== "Bash" && <span className="rd-relay-meta"> ({note.tool})</span>}
        </div>
      )}
      {note.kind === "choice" &&
        (note.questions ?? (note.question ? [{ question: note.question, options: note.options ?? [] }] : [])).map((q, i) => (
          <div key={i}>
            <blockquote className="rd-relay-quote">{q.question}</blockquote>
            {open && q.options.length > 0 && (
              <ol className="rd-relay-options">
                {q.options.map((o) => <li key={o}>{o}</li>)}
              </ol>
            )}
          </div>
        ))}
      {note.kind === "question" && note.question && <div className="rd-relay-ask">{note.question}</div>}
      {note.kind === "question" && note.excerpt && (
        <details className="rd-relay-excerpt">
          <summary>Show the agent's message</summary>
          <blockquote className="rd-relay-quote">{note.excerpt}</blockquote>
        </details>
      )}
      {note.detected_without_model && (
        <span className="rd-relay-meta">Spotted without Oracle's classifier (no model was available), so it may not need you.</span>
      )}
      {open && note.kind === "approval" && (
        <div className="rd-relay-actions">
          <button className="rd-btn rd-btn-primary rd-btn-sm" disabled={busy} onClick={() => void answer("approve")}>Approve</button>
          <button className="rd-btn rd-btn-ghost rd-btn-sm" disabled={busy} onClick={() => void answer("deny")}>Deny</button>
          {onPropose && (
            <button
              className="rd-btn rd-btn-ghost rd-btn-sm"
              disabled={busy}
              onClick={() => void answer("approve", () => onPropose(`Always approve "${note.detail}"${note.folder ? ` in ${note.folder.split("/")[0]}` : ""}`))}
            >
              Approve and make a rule
            </button>
          )}
        </div>
      )}
      {open && onOpenTerminal && (
        <div className="rd-relay-actions">
          <button className="rd-btn rd-btn-ghost rd-btn-sm" onClick={() => onOpenTerminal(note.session_key)}>
            Open {note.name}'s terminal
          </button>
          {note.kind === "choice" && <span className="rd-relay-meta">Answer its menu there.</span>}
        </div>
      )}
      {open && note.kind === "question" && (note.options?.length ?? 0) > 0 && (
        <div className="rd-relay-actions">
          {(note.options ?? []).map((o) => (
            <button key={o} className="rd-btn rd-btn-ghost rd-btn-sm" disabled={busy} onClick={() => void answer(o)}>
              {o}
            </button>
          ))}
        </div>
      )}
      {open && note.kind === "question" && (
        <form
          className="rd-relay-reply"
          onSubmit={(e) => { e.preventDefault(); if (reply.trim()) void answer(reply.trim()); }}
        >
          <textarea
            aria-label={`Reply to ${note.name}`}
            placeholder={`Reply to ${note.name}`}
            rows={1}
            value={reply}
            onChange={(e) => setReply(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                if (reply.trim()) void answer(reply.trim());
              }
            }}
          />
          <button className="rd-btn rd-btn-primary rd-btn-sm" type="submit" disabled={busy || !reply.trim()}>Reply</button>
        </form>
      )}
      {open && draftRule && (
        <span className="rd-relay-meta">
          Drafted by {draftRule.id}. Send it unchanged {10 - (draftRule.streak ?? 0)} more time{10 - (draftRule.streak ?? 0) === 1 ? "" : "s"} and {draftRule.id} answers these on its own.
        </span>
      )}
      {!open && <span className="rd-relay-status">{closedLine(note)}</span>}
      {error && <span className="rd-oracle-error" role="alert">{error}</span>}
    </div>
  );
}

export function ProposalCard({
  rule,
  onCreated,
  onCancel,
}: {
  rule: RelayRule;
  onCreated: (rule: RelayRule) => void;
  onCancel: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function create() {
    setBusy(true);
    setError("");
    try {
      onCreated((await api.createRule(rule)).rule);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <div className="rd-relay-rule" role="group" aria-label="Proposed rule">
      <span className="rd-relay-kind rule">{rule.kind === "order" ? "Proposed standing order" : "Proposed rule"}</span>
      <RuleFields rule={rule} />
      <div className="rd-relay-actions">
        <button className="rd-btn rd-btn-primary rd-btn-sm" disabled={busy} onClick={() => void create()}>{rule.kind === "order" ? "Start order" : "Create rule"}</button>
        <button className="rd-btn rd-btn-ghost rd-btn-sm" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
      {error && <span className="rd-oracle-error" role="alert">{error}</span>}
    </div>
  );
}

export function RuleFields({ rule }: { rule: RelayRule }) {
  if (rule.kind === "order") {
    const until = rule.expires_at ?? Date.now() + (rule.hours ?? 72) * 3_600_000;
    return (
      <dl className="rd-relay-fields">
        <dt>Where</dt>
        <dd>{rule.folder ? `${rule.folder} workspace` : "Every workspace"}</dd>
        <dt>When</dt>
        <dd>An agent there stops with no mail and nothing asked of you</dd>
        <dt>Do</dt>
        <dd>Paste your words, "{rule.text}", and tell it to carry on, at most once an hour. After 3 nudges it answers without doing anything, ask you instead. Never answers an agent's question for you.</dd>
        <dt>Until</dt>
        <dd>{new Date(until).toLocaleString(undefined, { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}</dd>
      </dl>
    );
  }
  return rule.kind === "approval" ? (
    <dl className="rd-relay-fields">
      <dt>When</dt>
      <dd>
        An agent asks to run {rule.tool ? `${rule.tool} ` : ""}
        {rule.command_pattern ? <>matching <code>{rule.command_pattern}</code></> : "anything"}
      </dd>
      <dt>Where</dt>
      <dd>{rule.folder ? `${rule.folder} workspace` : "Any workspace"}</dd>
      <dt>Do</dt>
      <dd>{rule.action === "approve" ? "Approve" : "Deny"}. Never covers chained commands or irreversible ones like force pushes and releases.</dd>
    </dl>
  ) : (
    <dl className="rd-relay-fields">
      <dt>When</dt>
      <dd>An agent's question contains {(rule.keywords ?? []).map((k) => `"${k}"`).join(" and ")}</dd>
      <dt>Reply</dt>
      <dd>"{rule.reply}"</dd>
      <dt>Mode</dt>
      <dd>
        {rule.mode === "live"
          ? "Sends on its own."
          : `Draft: Oracle pre-fills the reply and you tap Send, until you've sent it unchanged 10 times${rule.streak ? ` (${rule.streak} so far)` : ""}.`}
      </dd>
    </dl>
  );
}

// The standing orders in force, pinned above the chat, with what Oracle did
// under each: who it moved along and who it asked the owner about.
export function OrderStrip({ rules, now, onStop }: { rules: RelayRule[]; now: number; onStop: (id: string) => void }) {
  const live = rules.filter((r) => r.kind === "order" && (r.expires_at ?? 0) > now);
  if (!live.length) return null;
  return (
    <div className="rd-order-strip">
      {live.map((r) => {
        const latest = new Map<string, { at: number; escalated: boolean; times: number }>();
        for (const a of r.activity ?? []) {
          const seen = latest.get(a.name);
          if (seen) seen.times++;
          else latest.set(a.name, { at: a.at, escalated: a.escalated, times: 1 });
        }
        const moved = [...latest].filter(([, a]) => !a.escalated);
        const asked = [...latest].filter(([, a]) => a.escalated);
        return (
          <section key={r.id} className="rd-order" aria-label={`Standing order ${r.id}`}>
            <div className="rd-order-head">
              <span className="rd-relay-kind rule">Standing order {r.id}</span>
              <span className="rd-order-meta">{r.folder ?? "Every workspace"} · ends in {ago((r.expires_at ?? now) - now)}</span>
              <span className="rd-spacer" />
              <button className="rd-btn rd-btn-ghost rd-btn-sm" onClick={() => onStop(r.id!)}>Stop</button>
            </div>
            <p className="rd-order-text">{r.text}</p>
            <p className="rd-order-activity">
              {moved.length === 0 && asked.length === 0
                ? "No agent has needed a nudge yet."
                : <>
                    {moved.length > 0 && <>Moved along: {moved.map(([name, a]) => `${name} ${ago(now - a.at)} ago${a.times > 1 ? ` (${a.times}×)` : ""}`).join(", ")}.</>}
                    {asked.length > 0 && <> Asked you about {asked.map(([name]) => name).join(", ")}: it kept stopping.</>}
                  </>}
            </p>
          </section>
        );
      })}
    </div>
  );
}
