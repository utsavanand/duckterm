import { MessageTurnStatus, type SubmittedTurn } from "./MessageTurnStatus";
import type { SessionView } from "./types";
import { isFileComment } from "./fileComments";
import { routedFetch as fetch } from "./hostTransport";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, authHeaders } from "./api";
import { AnnotatedText, messageMarkup } from "./AnnotatedText";
import { Annotation, locatedAnnotations } from "./annotationHighlights";
import "./messageAnnotations.css";
import { useToast } from "./ui";
import { Message, MessagePin, PinTarget } from "./MessagePins";
import { diagramSourceSafe, diagramSvgSafe, MERMAID_SAFE } from "./render";
import { useSessionResource } from "./useSessionResource";
import { MobilePending } from "./MobilePending";
import "./messages.css";

// Structured view of an agent's latest reply (HTML-annotation mode,
// docs/structured-render-design.md). Renders the response as HTML; select any
// span to attach a note, which is stored AND sent back to the agent as a
// follow-up prompt.

let mermaidSeq = 0; // unique ids for mermaid.render across re-renders

interface Selection {
  quote: string;
  message_key?: string;
  x: number;
  y: number;
}

export function Messages({ sessionKey, sessionName = "Messages", active = true, pins = [], pinPending = false, onTogglePin, target, onClearTarget, session, connected = true, onOpenTerminal }: {
  sessionKey: string;
  session?: SessionView;
  connected?: boolean;
  onOpenTerminal?: () => void;
  sessionName?: string;
  active?: boolean;
  pins?: MessagePin[];
  pinPending?: boolean;
  onTogglePin?: (message: Message) => void;
  target?: PinTarget | null;
  onClearTarget?: () => void;
}) {
  const toast = useToast();
  const [annotationVersion, setAnnotationVersion] = useState(0);
  const messageState = useSessionResource<Message>(sessionKey, "messages", active);
  const annotationState = useSessionResource<Annotation>(sessionKey, "annotations", active, annotationVersion);
  const annotations = useMemo(() => (annotationState.items ?? []).filter(note =>
    typeof note.id === "string" && typeof note.quote === "string" && typeof note.note === "string" && !isFileComment(note.quote)), [annotationState.items]);
  const annotationError = annotationState.error ? "Could not load comments. Retrying…" : "";
  const messages = useMemo(() => messageState.items ?? [], [messageState.items]);
  const transcript = messageState.transcript;
  const loaded = messageState.items !== undefined;
  const loadError = messageState.error ? "Could not load messages. Retrying…" : "";
  const jumped = useRef<number | null>(null);
  // How many turns BACK from the newest we're viewing (0 = latest).
  const [back, setBack] = useState(0);
  useEffect(() => {
    setBack(0); // a different session starts at its latest turn
    jumped.current = null;
  }, [sessionKey]);
  const [sel, setSel] = useState<Selection | null>(null);
  const [note, setNote] = useState("");
  const [followUp, setFollowUp] = useState("");
  const [sending, setSending] = useState(false);
  const [submitted, setSubmitted] = useState<SubmittedTurn | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);

  // Steer the agent without switching to the terminal: the same stdin path
  // the terminal types into, one text box away from the rendered reply.
  async function sendFollowUp() {
    const text = followUp.trim();
    if (!text || sending || nativeHistory) return;
    setSending(true);
    setBack(0); onClearTarget?.();
    const at = Date.now(), eventAt = session?.updatedAt ?? 0;
    try {
      await api.submitFollowUp(sessionKey, text);
      setSubmitted({ key: sessionKey, at, eventAt });
      setFollowUp("");
      toast("Sent to the agent");
    } catch (e) {
      toast(`Send failed: ${(e as Error).message}`, "err");
    } finally {
      setSending(false);
    }
  }

  async function copyResponse(message: Message) {
    const text = message.blocks.filter(block => block.type === "text").map(block => block.text).join("\n\n");
    try {
      await navigator.clipboard.writeText(text);
      toast("Response copied");
    } catch {
      toast("Could not copy. Select the response and use Copy.", "err");
    }
  }

  // Render mermaid fences into diagrams. The library is a lazy chunk,
  // imported only when a message actually contains one; a failed render
  // leaves the source visible as code instead of a blank box.
  useEffect(() => {
    const blocks = wrapRef.current?.querySelectorAll<HTMLElement>(
      "pre.rd-mermaid:not([data-rendered])",
    );
    if (!blocks || blocks.length === 0) return;
    let live = true;
    import("mermaid").then(async ({ default: mermaid }) => {
      if (!live) return;
      const dark =
        document.documentElement.getAttribute("data-theme") !== "light";
      mermaid.initialize({
        ...MERMAID_SAFE,
        startOnLoad: false,
        theme: dark ? "dark" : "default",
      });
      for (const el of [...blocks]) {
        el.setAttribute("data-rendered", "1");
        const src = el.textContent ?? "";
        if (!diagramSourceSafe(src)) continue;
        try {
          const { svg } = await mermaid.render(
            `rdm-${++mermaidSeq}`,
            src,
          );
          if (!diagramSvgSafe(svg)) continue;
          const host = document.createElement("div");
          host.className = "rd-mermaid-svg";
          host.innerHTML = svg;
          el.replaceWith(host);
        } catch {
          // invalid diagram — keep the readable code block
        }
      }
    });
    return () => {
      live = false;
    };
  });

  // Capture a text selection inside the messages and anchor a note popover to it.
  const onMouseUp = () => {
    const s = window.getSelection();
    const text = s?.toString().trim();
    if (!text || !s || s.rangeCount === 0) {
      if (!note) setSel(null);
      return;
    }
    const rect = s.getRangeAt(0).getBoundingClientRect();
    const wrap = wrapRef.current?.getBoundingClientRect();
    const node = s.getRangeAt(0).commonAncestorContainer;
    const element = node instanceof Element ? node : node.parentElement;
    const messageKey = element?.closest<HTMLElement>("[data-message-key]")?.dataset.messageKey;
    setSel({
      ...(messageKey ? { message_key: messageKey } : {}),
      quote: text,
      x: rect.left - (wrap?.left ?? 0),
      y: rect.bottom - (wrap?.top ?? 0) + (wrapRef.current?.scrollTop ?? 0),
    });
  };

  async function submitAnnotation() {
    if (!sel || !note.trim()) return;
    try {
      const res = await fetch(`/sessions/${sessionKey}/annotations`, {
        method: "POST",
        headers: authHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ quote: sel.quote, note: note.trim(), ...(sel.message_key ? { message_key: sel.message_key } : {}) }),
      });
      const d = await res.json();
      if (!res.ok) throw new Error(d.error ?? "failed");
      toast(d.sent ? "Sent to the agent" : "Saved (agent not live)");
      setAnnotationVersion(version => version + 1);
    } catch (e) {
      toast(`Annotation failed: ${(e as Error).message}`, "err");
    } finally {
      setSel(null);
      setNote("");
      window.getSelection()?.removeAllRanges();
    }
  }

  // Source-bound notes belong to one message. Legacy text-only notes may be
  // located only when exactly one message matches; retain ambiguous notes in
  // the comments list instead of guessing which repeated text was selected.
  const annotationLocations = useMemo(() => {
    if (!annotations.length) return { byMessage: new Map<Message, Annotation[]>(), unlocated: [] };
    const candidates = new Map<string, Set<Message>>();
    for (const message of messages) for (const block of message.blocks) {
      if (block.type !== "text") continue;
      const element = document.createElement("div");
      element.innerHTML = messageMarkup(block.text, message.role === "user");
      const eligible = annotations.filter(note => !note.message_key || note.message_key === message.message_key);
      for (const id of locatedAnnotations(element, eligible)) {
        if (!candidates.has(id)) candidates.set(id, new Set());
        candidates.get(id)!.add(message);
      }
    }
    const byMessage = new Map<Message, Annotation[]>();
    const unlocated: Annotation[] = [];
    for (const note of annotations) {
      const matches = candidates.get(note.id);
      if (matches?.size !== 1) { unlocated.push(note); continue; }
      const message = [...matches][0];
      byMessage.set(message, [...(byMessage.get(message) ?? []), note]);
    }
    return { byMessage, unlocated };
  }, [messages, annotations]);
  const unlocated = annotationLocations.unlocated;
  const comments = <>
    {annotationError && <div role="status" className="rd-comment-error">{annotationError}</div>}
    {!!annotations.length && <details className="rd-message-comments" onMouseUp={event => event.stopPropagation()}>
      <summary>{annotations.length} {annotations.length === 1 ? "comment" : "comments"}{loaded && !!unlocated.length && ` · ${unlocated.length} not located in transcript`}</summary>
      <p>All matching occurrences are highlighted. Hover or focus a highlight to read its note.</p>
      {annotations.map(note => <article key={note.id}>
        <blockquote>{note.quote || "No quoted text"}</blockquote><p>{note.note}</p>
        {loaded && unlocated.some(item => item.id === note.id) && <small>Quoted text not located in this transcript. Your comment is saved here.</small>}
      </article>)}
    </details>}
  </>;

  // One interaction turn at a time, defaulting to the newest. `back` counts
  // turns from the end, so while you're on the latest (back=0) new turns keep
  // appearing in place; while browsing older ones your position holds steady.
  const turns = useMemo(() => turnsOf(messages), [messages]);
  const targetIndex = target ? turns.findIndex((t) =>
    t.messages.some((m) => m.message_key === target.pin.message_key)) : -1;
  const savedCopy = !!target && (loaded || !!loadError) && targetIndex < 0;
  const currentIndex = targetIndex >= 0 ? targetIndex : Math.max(0, turns.length - 1 - back);
  const latest = savedCopy ? turnsOf([target!.pin.message])[0] : turns[currentIndex];
  useEffect(() => {
    if (!target || (!loaded && !loadError) || jumped.current === target.request) return;
    const node = [...(wrapRef.current?.querySelectorAll<HTMLElement>("[data-message-key]") ?? [])]
      .find((el) => el.dataset.messageKey === target.pin.message_key);
    if (node) {
      node.scrollIntoView?.({ block: "nearest" });
      jumped.current = target.request;
    }
  }, [target, messages, loaded, loadError]);
  const nativeHistory = transcript?.status === "native_cached" || transcript?.status === "native_current" || transcript?.status === "native_unavailable";
  const recoveryNotice = nativeHistory && (transcript?.status === "native_cached" || messageState.error) && <div className="rd-native-history-notice" role="status">
    Showing the last verified conversation. Native status is unavailable.
    {transcript?.checked_at && <> These messages were checked at {new Date(transcript.checked_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.</>}
  </div>;
  const unavailable = transcript?.status === "identity_missing" || transcript?.status === "not_found" || transcript?.status === "native_unavailable";
  const transcriptNotice = unavailable && <div className="rd-panel-empty" role="status">
    <p>{transcript.status === "native_unavailable" ? "No verified conversation snapshot is available yet." : transcript.status === "identity_missing"
      ? "Conversation not identified yet"
      : "Conversation transcript not found on this machine"}</p>
    {transcript.reason && <p>{transcript.reason}</p>}
    {transcript.status === "identity_missing" && <p>Messages will appear once the agent reports its conversation ID.</p>}
  </div>;
  const progress = <MessageTurnStatus session={session?.key === sessionKey ? session : undefined}
    connected={connected} active={active} sending={sending} submitted={submitted} onOpenTerminal={onOpenTerminal} />;
  if (!latest) return <div className="rd-messages" data-browser-session={sessionKey}><div className="rd-message-reader">{comments}{recoveryNotice}{loadError
    ? <div className="rd-panel-empty" role="status">{loadError}</div>
    : transcriptNotice || <div className="rd-panel-empty">{loaded ? "No agent reply yet." : "Loading messages…"}</div>}{progress}</div>
    <MobilePending sessionKey={sessionKey} active={active} /></div>;
  const showingLatest = currentIndex === turns.length - 1;
  function navigate(index: number) {
    onClearTarget?.();
    setBack(turns.length - 1 - index);
    wrapRef.current?.scrollTo?.({ top: 0 });
  }

  return (
    <div className="rd-messages" data-browser-session={sessionKey}>
      <div className="rd-message-toolbar"><strong title={sessionName}>{sessionName}</strong><span>{savedCopy ? "Saved message" : showingLatest ? "Latest exchange" : "Earlier exchange"}</span>
      {/* Step through interaction turns; ‹ goes to the previous exchange. */}
      {!savedCopy && turns.length > 1 && (
        <div className="rd-turn-nav">
          <button
            aria-label="Previous turn"
            disabled={currentIndex <= 0}
            onClick={() => navigate(currentIndex - 1)}
          >
            ‹
          </button>
          <span>
            turn {currentIndex + 1} / {turns.length}
          </span>
          <button
            aria-label="Next turn"
            disabled={showingLatest}
            onClick={() => navigate(currentIndex + 1)}
          >
            ›
          </button>
        </div>
      )}
      </div>
      <div className="rd-message-reader" ref={wrapRef} onMouseUp={onMouseUp}>
      {comments}
      {recoveryNotice}
      {transcriptNotice}
      {loadError && <div role="alert">{loadError}</div>}
      {savedCopy && <div className="rd-pin-saved" role="status">
        Saved copy · The original message is no longer available in this transcript.
        <button onClick={() => { onClearTarget?.(); setBack(0); }}>Back to latest</button>
      </div>}
      {latest.tools.length > 0 && <div className="rd-msg-tools">
        {toolCounts(latest.tools).map(([name, n]) => <span key={name} className="rd-tool-chip">
          {name}{n > 1 ? ` ×${n}` : ""}</span>)}
      </div>}
      {latest.messages.filter((message) => message.blocks.some((block) => block.type === "text")
        || target?.pin.message_key === message.message_key).map((message) => {
        const pinned = pins.some((p) => p.message_key === message.message_key);
        return <article key={message.message_key ?? message.id} data-message-key={message.message_key}
          className={`rd-message${target?.pin.message_key === message.message_key ? " rd-message-target" : ""}`}>
          <div className="rd-message-head">
            <strong>{message.role === "user" ? "You" : "Assistant"}</strong>
            <div className="rd-message-actions">
            {message.role === "assistant" && <button className="rd-btn rd-btn-sm" onClick={() => void copyResponse(message)}>Copy</button>}
            {onTogglePin && message.message_key && <button className="rd-btn rd-btn-sm" disabled={pinPending}
              aria-pressed={pinned} onClick={() => onTogglePin(message)}>{pinned ? "Unpin" : "Pin"}</button>}
            </div>
          </div>
          {message.blocks.map((block, i) => block.type === "tool_use"
            ? <div key={i} className="rd-message-tool">Tool: {block.name}</div>
            : message.role === "user" && block.type === "text"
              ? <div key={i} className="rd-turn-user">
                <AnnotatedText className="rd-turn-prompt" source={block.text} plain annotations={annotationLocations.byMessage.get(message) ?? []} /></div>
              : <AnnotatedText key={i} className="rd-msg-text" source={block.text} annotations={annotationLocations.byMessage.get(message) ?? []} />)}
        </article>;
      })}
      {showingLatest && !savedCopy ? progress : latest.texts.length === 0 && <div className="rd-msg-pending">No reply in this turn.</div>}
      {sel && (
        <div
          className="rd-annotate-pop"
          style={{ left: sel.x, top: sel.y + 6 }}
          onMouseUp={(e) => e.stopPropagation()}
        >
          <div className="rd-annotate-quote">“{sel.quote.slice(0, 80)}”</div>
          <textarea
            autoFocus
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder="note to send back to the agent…"
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey))
                submitAnnotation();
              if (e.key === "Escape") {
                setSel(null);
                setNote("");
              }
            }}
          />
          <div className="rd-annotate-actions">
            <button onClick={submitAnnotation} disabled={!note.trim()}>
              Send ⌘↵
            </button>
          </div>
        </div>
      )}
      </div>
      <MobilePending sessionKey={sessionKey} active={active} />
      <div className="rd-followup">
        <input
          aria-label="Follow-up message"
          value={followUp}
          placeholder={nativeHistory ? "Continue in the OpenCode terminal" : "send a follow-up to the agent…"}
          disabled={nativeHistory || sending}
          onChange={(e) => setFollowUp(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.nativeEvent.isComposing) sendFollowUp();
          }}
        />
        <button
          className="rd-btn rd-btn-sm rd-btn-primary"
          onClick={sendFollowUp}
          disabled={nativeHistory || sending || !followUp.trim()}
        >
          {sending ? "Sending…" : "Send"}
        </button>
      </div>
    </div>
  );
}

interface Reply {
  messages: Message[];
  prompt: string | null; // the user prompt that started this turn
  texts: string[]; // assistant prose blocks in the turn
  tools: string[]; // tool names the agent ran in the turn
}

// Split the transcript into interaction turns: each user text message starts a
// new turn; everything until the next one (assistant prose, tool calls) is that
// turn's reply. Leading assistant-only content forms its own turn.
function turnsOf(messages: Message[]): Reply[] {
  const turns: Reply[] = [];
  let cur: Reply | null = null;
  for (const m of messages) {
    const isPrompt =
      m.role === "user" && m.blocks.some((b) => b.type === "text");
    if (isPrompt || cur === null) {
      cur = { prompt: null, texts: [], tools: [], messages: [] };
      turns.push(cur);
    }
    cur.messages.push(m);
    for (const b of m.blocks) {
      if (b.type === "text") {
        if (m.role === "user" && cur.prompt === null) cur.prompt = b.text;
        else if (m.role === "assistant") cur.texts.push(b.text);
      } else if (b.type === "tool_use") {
        cur.tools.push(b.name);
      }
    }
  }
  return turns.filter((t) => t.messages.length > 0);
}

// Tool usage as (name, count) pairs, most-used first — rendered as chips.
function toolCounts(tools: string[]): [string, number][] {
  const counts = new Map<string, number>();
  for (const t of tools) counts.set(t, (counts.get(t) ?? 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1]);
}
