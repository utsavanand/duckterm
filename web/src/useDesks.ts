import { useEffect, useRef, useState } from "react";
import { initialDesks, updateDesks, validDesk, type Desk, type DeskAction, type DeskState } from "./deskState";
import { DESKS_STORAGE_KEY, readDesks, writeDesks, type DeskSnapshot } from "./deskStorage";
import { isSavedGrid } from "./gridStorage";
import { leaves } from "./gridLayout";
import { useFeature } from "./edition";
import { desktop } from "./desktop";
import { canFloatDesks, deskWindow } from "./deskWindows";

declare global { interface Window { __ducktermUpdateDesk?: (desk: unknown) => void } }
export function useDesks(pins: string[], ready: boolean, initialize = true) {
  const floatingEnabled = useFeature("floating_agents");
  const [snapshot, setSnapshot] = useState<DeskSnapshot>(() => readDesks(localStorage));
  const current = useRef(snapshot); current.current = snapshot;
  const [error, setError] = useState("");
  const restored = useRef(false);
  function store(state: DeskState) {
    const result = writeDesks(localStorage, current.current, state);
    if (result.kind === "saved") { current.current = result.snapshot; setSnapshot(result.snapshot); setError(""); }
    else if (result.kind === "changed") { current.current = result.snapshot; setSnapshot(result.snapshot); setError("Desks changed in another window. Try the edit again."); throw new Error("Desk changed"); }
    else { setError("Could not save Desks. Your existing layout is kept."); throw new Error("Could not save Desks"); }
  }
  useEffect(() => {
    if (!ready || !initialize || snapshot.kind !== "empty" || desktop()?.floatingDesk) return;
    // Preserve saved slots for offline hosts instead of pruning on first load.
    let grid = { tree: null, docked: [] } as Parameters<typeof initialDesks>[1];
    try { const legacy = JSON.parse(localStorage.getItem("rd.grid.focus.v2") ?? "null"); if (isSavedGrid(legacy)) grid = legacy; } catch { /* No usable previous layout. */ }
    const keys = [...new Set([...pins, ...(grid.tree ? leaves(grid.tree) : []), ...grid.docked])];
    try { store(initialDesks(keys, grid)); } catch { /* Error remains visible. */ }
    // Initialize once when the first host snapshot arrives, never on each stream update.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, initialize, snapshot.kind]);
  useEffect(() => {
    const reload = (e: StorageEvent) => { if (e.key === DESKS_STORAGE_KEY) { const next = readDesks(localStorage); current.current = next; setSnapshot(next); } };
    window.addEventListener("storage", reload);
    return () => window.removeEventListener("storage", reload);
  }, []);
  useEffect(() => {
    if (desktop()?.floatingDesk) return;
    const receive = (value: unknown) => {
      if (!validDesk(value) || current.current.kind !== "ready") throw new Error("Invalid Desk edit");
      const state = current.current.state, old = state.desks.find(d => d.id === value.id);
      if (!old || JSON.stringify(old.members) !== JSON.stringify(value.members)) throw new Error("Dock the Desk before changing its agents");
      // Validate against persisted state, not the child's potentially stale lock.
      // Unlocking is a separate edit; a replacement cannot unlock and resize at once.
      if (old.locked && (JSON.stringify(old.grid) !== JSON.stringify(value.grid) || old.browser.visible !== value.browser.visible)) {
        throw new Error("Unlock the Desk before changing its layout");
      }
      store({ ...state, desks: state.desks.map(d => d.id === value.id ? value : d) });
    };
    window.__ducktermUpdateDesk = receive;
    return () => { if (window.__ducktermUpdateDesk === receive) delete window.__ducktermUpdateDesk; };
    // Store reads the live ref; installing only once gives native a stable writer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!floatingEnabled || !ready || snapshot.kind !== "ready" || restored.current || desktop()?.floatingDesk || !canFloatDesks()) return;
    restored.current = true;
    void deskWindow("restore").then(async ({ restore = [] }) => {
      for (const id of restore) {
        const state = current.current;
        const desk = state.kind === "ready" ? state.state.desks.find(d => d.id === id) : null;
        if (desk) await deskWindow("open", id, { members: desk.members });
      }
    }).catch(err => setError(String(err.message)));
  }, [ready, snapshot, floatingEnabled]);
  function apply(action: DeskAction) {
    const prev = current.current;
    if (prev.kind !== "ready") return;
    const next = updateDesks(prev.state, action);
    if (desktop()?.floatingDesk) {
      const own = next.desks.find(d => d.id === desktop()?.floatingDesk?.id);
      if (own) void deskWindow("edit", own.id, { desk: own }).then(() => { const loaded = readDesks(localStorage); current.current = loaded; setSnapshot(loaded); }).catch(err => setError(String(err.message)));
    } else { try { store(next); } catch { /* Error remains visible. */ } }
  }
  function save(desk: Desk) {
    const prev = current.current;
    if (prev.kind !== "ready" || !validDesk(desk) || prev.state.desks.some(d => d.id === desk.id)) return false;
    if (prev.state.desks.length >= 32) { setError("Up to 32 Desks can be saved."); return false; }
    try { store({ ...prev.state, active: desk.id, desks: [...prev.state.desks, desk] }); return true; } catch { return false; }
  }
  return { state: snapshot.kind === "ready" ? snapshot.state : null, unreadable: snapshot.kind === "unreadable", error, apply, save };
}
