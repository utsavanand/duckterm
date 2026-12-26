import { useMemo, useState } from "react";
import { Annotation, highlightAnnotations } from "./annotationHighlights";
import { modelHtml } from "./render";

export function messageMarkup(source: string, plain = false) {
  if (plain) return source.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const content = document.createElement("div");
  content.innerHTML = modelHtml(source);
  // Wrap sanitized tables without changing their semantics or annotated text.
  // Only the table scrolls when a pane is too narrow for its columns.
  for (const table of content.querySelectorAll("table")) {
    const viewport = document.createElement("div");
    viewport.className = "rd-message-table";
    viewport.tabIndex = 0;
    viewport.setAttribute("role", "region");
    viewport.setAttribute("aria-label", "Message table, scroll horizontally for more columns");
    table.replaceWith(viewport); viewport.append(table);
  }
  return content.innerHTML;
}

export function AnnotatedText({ source, plain = false, annotations, className }: {
  source: string; plain?: boolean; annotations: Annotation[]; className: string;
}) {
  const markup = useMemo(() => {
    // Build highlights off-DOM. Replacing live text nodes on a rerender moves
    // the browser's selection endpoints, even when the comment is unchanged.
    const content = document.createElement("div");
    content.innerHTML = messageMarkup(source, plain);
    highlightAnnotations(content, annotations);
    return content.innerHTML;
  }, [source, plain, annotations]);
  const [popup, setPopup] = useState<{ ids: string[]; left: number; top?: number; bottom?: number } | null>(null);
  function reveal(target: EventTarget | null) {
    const mark = target instanceof Element ? target.closest<HTMLElement>("mark[data-annotation-ids]") : null;
    if (!mark) { setPopup(null); return; }
    const rect = mark.getBoundingClientRect();
    setPopup({ ids: JSON.parse(mark.dataset.annotationIds!), left: Math.max(12, Math.min(rect.left, window.innerWidth - 332)),
      ...(rect.bottom < window.innerHeight / 2 ? { top: rect.bottom + 6 } : { bottom: window.innerHeight - rect.top + 6 }) });
  }
  return <>
    <div className={className} dangerouslySetInnerHTML={{ __html: markup }}
      onMouseOver={event => reveal(event.target)} onMouseLeave={() => setPopup(null)}
      onFocusCapture={event => reveal(event.target)} onBlurCapture={() => setPopup(null)}
      onKeyDown={event => { if (event.key === "Escape") setPopup(null); }} />
    {popup && <aside className="rd-annotation-tooltip" role="tooltip" style={{ left: popup.left, top: popup.top, bottom: popup.bottom }}>
      {annotations.filter(note => popup.ids.includes(note.id)).map(note => <p key={note.id}>{note.note}</p>)}
    </aside>}
  </>;
}
