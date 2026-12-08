import { ChatProgress, useChatProgress } from "../ChatProgress";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, type ChatMessage, type ReviewHeader, type SentRecord } from "../api";
import { modelHtml } from "../render";

// sent: fix requests to show in the log beside the answers; composer: a form
// that takes the composer's place while it is open (the review's fix draft).
export function ChatPanel({ header, quote, onClearQuote, onOpenFile, onDraft, onCollapse, pendingQuestion, onQuestionTaken, sent = [], sentLabel, composer }: {
  header: ReviewHeader; quote: string; onClearQuote: () => void; onOpenFile: (path: string, line?: number) => void;
  onDraft: (body: string) => void; onCollapse: () => void; pendingQuestion: string; onQuestionTaken: () => void;
  sent?: SentRecord[]; sentLabel?: (record: SentRecord) => string; composer?: ReactNode;
}) {
  const { repo, ref } = header;
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [question, setQuestion] = useState("");
  const progress = useChatProgress();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [drafting, setDrafting] = useState(false);
  const log = useRef<HTMLDivElement>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    void api.reviewChat(repo, ref).then(result => { if (alive.current) { setMessages(result.messages); setSuggestions(result.suggestions); } })
      .catch((cause: Error) => { if (alive.current) setError(cause.message); });
  }, [repo, ref]);
  useEffect(() => { if (pendingQuestion) { setQuestion(pendingQuestion); onQuestionTaken(); } }, [pendingQuestion, onQuestionTaken]);
  useEffect(() => { if (log.current) log.current.scrollTop = log.current.scrollHeight; }, [messages, pending, sent.length]);
  const entries = [...messages.map(message => ({ at: message.at, message })), ...sent.map(record => ({ at: record.at, record }))].sort((a, b) => a.at - b.at);
  const ask = useCallback(async (text: string) => {
    const value = text.trim();
    if (!value || pending !== null) return;
    if (/draft (a )?request-changes/i.test(value)) { await draft(); return; }
    setPending(value); setError(""); setQuestion("");
    try {
      const entry = await progress.run(id => api.reviewAsk(repo, ref, { question: value, hunk: quote || null }, id));
      if (alive.current) { setMessages(previous => [...previous, entry]); onClearQuote(); }
    } catch (cause) {
      if (alive.current) { setError((cause as Error).message); setQuestion(value); }
    } finally {
      if (alive.current) setPending(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [repo, ref, quote, pending, onClearQuote]);
  async function draft() {
    setDrafting(true); setError("");
    try { const result = await api.reviewDraft(repo, ref); onDraft(result.body); }
    catch (cause) { setError((cause as Error).message); }
    finally { setDrafting(false); }
  }
  return <>
    <div className="rd-review-chat-head"><strong>Chat</strong><span>{header.pr ? `#${header.pr.number}` : header.branch}{header.session ? ` · with ${header.session.name}'s digest` : ""}</span><button aria-label="Collapse chat" onClick={onCollapse}>›</button></div>
    <div ref={log} className="rd-review-chat-body" aria-live="polite">
      {entries.length === 0 && pending === null && <p className="rd-prs-empty">Ask about this change. Answers cite path:line from the diff; click a citation to open it.</p>}
      {entries.map((entry, index) => "record" in entry ? <div key={`sent-${entry.at}-${index}`} className="rd-chat-sent">
        <small>{sentLabel ? sentLabel(entry.record) : entry.record.to === "inbox" ? "Sent to the authoring session" : "Commented on the PR"}</small>
        <p>{entry.record.text}</p>
        <small>{entry.record.to === "inbox" ? "Delivered to the inbox · waiting for the session to pick it up" : "Posted on GitHub"}</small>
      </div> : <div key={`${entry.at}-${index}`} className="rd-chat-exchange">
        <div className="rd-chat-q"><small>You{entry.message.hunk ? ` · about ${entry.message.hunk}` : ""}</small><p>{entry.message.q}</p></div>
        <div className="rd-chat-a"><div dangerouslySetInnerHTML={{ __html: modelHtml(entry.message.a) }} /><ChatProgress value={entry.message.progress} />
          {entry.message.citations.length > 0 && <p className="rd-chat-cites">{entry.message.citations.map(cite => <button key={`${cite.path}:${cite.line}`} onClick={() => onOpenFile(cite.path, cite.line)}>{cite.path}:{cite.line}</button>)}</p>}
        </div>
      </div>)}
      {pending !== null && <div className="rd-chat-exchange"><div className="rd-chat-q"><small>You</small><p>{pending}</p></div><ChatProgress value={progress.value} startedAt={progress.startedAt} /></div>}
      {!pending && progress.value?.state === "failed" && <ChatProgress value={progress.value} />}
      {error && <p className="rd-prs-note" role="alert">{error}</p>}
    </div>
    {quote && <blockquote className="rd-review-quote"><code>{quote}</code><button aria-label="Remove quote" onClick={onClearQuote}>×</button></blockquote>}
    {composer ?? <>
    <div className="rd-chat-suggestions">{suggestions.map(text => <button key={text} disabled={pending !== null || drafting} onClick={() => void ask(text)}>{text}</button>)}</div>
    <form className="rd-review-chat-compose" onSubmit={event => { event.preventDefault(); void ask(question); }}>
      <textarea rows={2} aria-label="Ask about this pull request" placeholder="Ask about this pull request…" value={question} disabled={pending !== null} onChange={event => setQuestion(event.target.value)} onKeyDown={event => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); void ask(question); } }} />
      <button className="rd-btn rd-btn-primary rd-btn-sm" disabled={pending !== null || !question.trim()}>Ask</button>
    </form>
    </>}
  </>;
}
