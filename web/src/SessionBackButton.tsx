import type { SessionView } from "./types";
import "./sessionNavigation.css";
export function SessionBackButton({ previous, onBack }: { previous: SessionView | null; onBack: () => void }) {
  const label = previous ? `Back to ${previous.label}` : "No previous session";
  return <button type="button" className="rd-session-back" disabled={!previous} onClick={onBack} title={label} aria-label={label}>
    <span aria-hidden="true">←</span><span>{previous?.label ?? "Back"}</span>
  </button>;
}
