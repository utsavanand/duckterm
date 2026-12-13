import { useEffect, useState } from "react";
import { api, type UpdateSubscription } from "./api";
import { canSwitchEdition, switchEdition } from "./desktop";
import { useEdition } from "./edition";
import { Modal } from "./ui";
import "./editionSettings.css";

export function EditionSettings({ onClose }: { onClose: () => void }) {
  const { id, refresh } = useEdition();
  // Keep confirmed state across the server reconnect. A lost response is an error.
  const [confirmed, setConfirmed] = useState(id);
  const [busy, setBusy] = useState(false);
  const [confirmBack, setConfirmBack] = useState(false);
  const [switchError, setSwitchError] = useState("");
  const [subscription, setSubscription] = useState<UpdateSubscription | null>(null);
  const [email, setEmail] = useState("");
  const [editing, setEditing] = useState(false);
  const [optIn, setOptIn] = useState(false);
  const [sending, setSending] = useState(false);
  const [emailError, setEmailError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => { if (id) setConfirmed(id); }, [id]);
  useEffect(() => {
    if (busy) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = () => {
      void api.updateSubscription().then(value => {
        if (!active) return;
        setSubscription(value); setEmailError("");
        if (value.state === "pending") timer = setTimeout(load, 3000);
      }, () => { if (active) setEmailError("Update-email settings could not be loaded. Retry to check their status."); });
    };
    load();
    return () => { active = false; clearTimeout(timer); };
  }, [reload, busy]);

  const change = async (target: "code" | "full") => {
    setBusy(true); setSwitchError("");
    try { setConfirmed(await switchEdition(target)); setConfirmBack(false); refresh(); }
    catch (e) { setSwitchError(e instanceof Error ? e.message : "The edition change was not confirmed."); refresh(); }
    finally { setBusy(false); }
  };
  const subscribe = async (value: boolean) => {
    setSending(true); setEmailError("");
    try {
      setSubscription(await api.setUpdateSubscription(editing ? email : subscription?.email ?? email, value));
      setEditing(false); setReload(n => n + 1);
    } catch { setEmailError("Your request was not confirmed. Check its status before trying again."); }
    finally { setSending(false); }
  };
  const pending = subscription?.state === "pending";
  const full = confirmed === "full";
  const subscribed = subscription?.state === "subscribed";
  return <Modal title={full ? "DuckWorks" : "Get DuckWorks"} onClose={() => { if (!busy) onClose(); }} width={690}>
    <div className="rd-edition-settings">
      <section>
        <p>{full ? "DuckWorks is turned on for this workspace." : "Add Oracle and remote workspace capabilities to this installation."}</p>
        {!full && <ul><li><strong>Oracle</strong><span>Ask across your agents and their saved context.</span></li><li><strong>Remote workspaces</strong><span>Work with agents on another computer. Feature flags still apply.</span></li></ul>}
        <p className="rd-edition-muted">Your sessions, settings and history stay in place.</p>
        {confirmBack && !busy ? <div role="group" aria-label="Confirm edition change">
          <p>Back to DuckTeams? Oracle and remote workspace controls will be hidden. Their saved data stays here.</p>
          <div className="rd-edition-actions"><button className="rd-btn" onClick={() => setConfirmBack(false)}>Keep DuckWorks</button><button className="rd-btn rd-btn-primary" onClick={() => void change("code")}>Back to DuckTeams</button></div>
        </div> : <button className={`rd-btn${full ? "" : " rd-btn-primary"}`} disabled={busy || !canSwitchEdition()} onClick={() => { if (full) setConfirmBack(true); else void change("full"); }}>{busy ? "Applying edition…" : full ? "Back to DuckTeams" : "Turn on"}</button>}
        {busy && <p role="status">Restarting the app’s server and checking the selected edition. Agent terminals stay running.</p>}
        {switchError && <p role="alert">{switchError}</p>}
      </section>
      <section>
        <h3>Update emails <span className="rd-edition-muted">Optional</span></h3>
        {subscription === null ? <p role="status">{emailError || "Loading email preferences…"}</p> : <>
          {subscription.email && !editing ? <>
            <p className="rd-edition-email">{subscription.email}</p>
            {subscribed && <p>Subscribed to DuckTerm update emails.</p>}
            {pending && <p role="status">{subscription.subscribe ? "Subscription pending. It has not been confirmed yet." : "Unsubscribe pending. You may still receive update emails until this is confirmed."} We’ll retry on a later app start.</p>}
            {subscription.state === "failed" && <p role="alert">{subscription.subscribe ? "Subscription was not confirmed." : "Unsubscribe was not confirmed. You may still receive update emails."}</p>}
            <div className="rd-edition-actions">
              {subscription.reason === "invalid" && subscription.subscribe && <button className="rd-btn" disabled={sending || busy} onClick={() => { setEmail(subscription.email ?? ""); setOptIn(true); setEditing(true); }}>Edit email</button>}
              {subscription.state === "failed" && <button className="rd-btn" disabled={sending || busy} onClick={() => void subscribe(subscription.subscribe === true)}>Retry request</button>}
              {(subscribed || subscription.subscribe) && <button className="rd-btn" disabled={sending || busy} onClick={() => void subscribe(false)}>Unsubscribe</button>}
            </div>
          </> : <>
            <label className="rd-edition-optin"><input type="checkbox" checked={optIn} onChange={event => setOptIn(event.target.checked)} /> Email me DuckTerm updates</label>
            {optIn && <form className="rd-edition-actions" onSubmit={event => { event.preventDefault(); void subscribe(true); }}>
              <input aria-label="Email address" type="email" autoComplete="email" required maxLength={254} value={email} placeholder="you@example.com" onChange={event => setEmail(event.target.value)} />
              <button className="rd-btn" disabled={sending || busy}>{sending ? "Sending…" : "Subscribe"}</button>
            </form>}
          </>}
        </>}
        {emailError && <div role="alert"><p>{subscription && emailError}</p><button className="rd-btn" disabled={busy || sending} onClick={() => setReload(n => n + 1)}>Check status</button></div>}
        <p className="rd-edition-muted">Used only for DuckTerm update emails. No email is required to turn on DuckWorks. <a href="https://duckteams.utsava.dev/download-privacy" target="_blank" rel="noreferrer">Privacy</a></p>
      </section>
    </div>
  </Modal>;
}
