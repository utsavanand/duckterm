import { effectiveState, sessionStateLabel } from "./sessions";
import { useNow } from "./useNow";
import type { SessionView } from "./types";
import "./sessionNavigation.css";

export function SessionActivityBadge({ session, initials = "" }: { session: SessionView; initials?: string }) {
  const now = useNow();
  const state = session.hostOffline ? "unknown" : effectiveState(session, now);
  const label = state === "busy" ? "Working" : state === "idle" ? "Idle — turn finished" : state === "waiting" ? "Waiting for your response" : state === "unknown" ? "Status unavailable" : sessionStateLabel(state);
  const mark = state === "busy" ? "" : state === "waiting" ? "!" : state === "idle" ? "✓" : state === "unknown" ? "?" : "▪";
  return <span className={`rd-activity-badge st-${state}`} role="img" aria-label={label} title={label}>
    {state === "unknown" && <svg className="rd-activity-outline" viewBox="0 0 38 38" aria-hidden="true"><rect x="2" y="2" width="34" height="34" rx="7" /></svg>}
    {state === "busy" && <svg className="rd-activity-spinner" viewBox="0 0 20 20" aria-hidden="true">
      {Array.from({ length: 8 }, (_, i) => <circle key={i} cx="10" cy="3.5" r="1.5" transform={`rotate(${i * 45} 10 10)`} style={{ animationDelay: `${-0.9 + i * 0.1125}s` }} />)}
    </svg>}
    <span aria-hidden="true">{initials}</span>{mark && <span className="rd-activity-mark" aria-hidden="true">{mark}</span>}
  </span>;
}
