import { ActionMenuContent, ActionMenuIcon } from "./ActionMenuContent";
import { useEffect, useState } from "react";
import { api, type PulseEvent } from "./api";
import "./idleStop.css";
import { recoveryBlocksResume, useRecoveryResumeBlocked } from "./resumeReadiness";

// Configuration lives in the existing session menu. Automatic stopping never
// opens a dialog or emits a toast; its durable update belongs in Pulse.
export function IdleStopToggle({ sessionKey, disabled = false }: { sessionKey: string; disabled?: boolean }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [saving, setSaving] = useState(false), [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.idleStop(sessionKey).then(r => { if (live) setEnabled(r.enabled); }, e => { if (live) setError(String(e.message)); });
    return () => { live = false; };
  }, [sessionKey]);
  async function toggle() {
    if (enabled === null || saving || disabled) return;
    setSaving(true); setError("");
    try { const result = await api.setIdleStop(sessionKey, !enabled); setEnabled(result.enabled); }
    catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }
  return <>
    <button role="menuitemcheckbox" aria-checked={enabled === true} aria-label="Stop after 30 minutes idle"
      disabled={disabled || saving || enabled === null} onClick={() => void toggle()}
      title="Keeps active work running. Idle stops appear in Pulse; use Resume to continue.">
      <ActionMenuContent icon="clock" trailing={enabled ? <ActionMenuIcon name="check" /> : undefined}>Stop after 30 minutes idle{saving ? " · Saving…" : enabled === null && !error ? " · Loading…" : ""}</ActionMenuContent>
    </button>
    {error && <p className="rd-restart-message" role="alert">{error}</p>}
  </>;
}

const pending = new Set<string>();
export function IdleStopResume({ event, onResumed }: { event: PulseEvent; onResumed: (key: string) => void }) {
  const key = event.session_key ?? "";
  const blocked = useRecoveryResumeBlocked(key);
  const [busy, setBusy] = useState(false), [resumed, setResumed] = useState(false), [error, setError] = useState("");
  async function resume() {
    if (!event.notice_id || !key || busy || blocked || recoveryBlocksResume(key) || pending.has(key)) return;
    pending.add(key); setBusy(true); setError("");
    try {
      const result = await api.resumeIdleStop(key, event.notice_id);
      if (!result.resumed) throw new Error("Could not resume. Check the session and try again.");
      setResumed(true); onResumed(key);
    } catch (e) { setError((e as Error).message); }
    finally { pending.delete(key); setBusy(false); }
  }
  return <span className="rd-idle-stop-action">
    {event.can_resume && !resumed && <button className="rd-btn rd-btn-sm" disabled={busy || blocked}
      onClick={() => void resume()}>{busy ? "Resuming…" : "Resume"}</button>}
    {resumed && <small>Resumed</small>}
    {error && <span role="alert">{error}</span>}
  </span>;
}
