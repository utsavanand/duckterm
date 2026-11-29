import type { SessionView } from "./types";
import "./sessionNavigation.css";

export function SessionNavigationButtons({ previous, next, onBack, onForward }: {
  previous: SessionView | null; next: SessionView | null;
  onBack: () => void; onForward: () => void;
}) {
  const backLabel = previous ? `Back to ${previous.label}` : "No previous session";
  const forwardLabel = next ? `Forward to ${next.label}` : "No next session";
  return <>
    <button type="button" className="rd-session-back" disabled={!previous} onClick={onBack} title={backLabel} aria-label={backLabel}>
      <span aria-hidden="true">←</span><span>{previous?.label ?? "Back"}</span>
    </button>
    <button type="button" className="rd-session-back rd-session-forward" disabled={!next} onClick={onForward} title={forwardLabel} aria-label={forwardLabel}>
      <span aria-hidden="true">→</span>
    </button>
  </>;
}
