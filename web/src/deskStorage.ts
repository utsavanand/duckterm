import { parseDesks, type DeskState } from "./deskState";

export const DESKS_STORAGE_KEY = "rd.desks.v1";
export type DeskSnapshot =
  | { kind: "empty"; raw: null }
  | { kind: "ready"; raw: string; state: DeskState }
  | { kind: "unreadable"; raw: string | null };
type StoragePort = Pick<Storage, "getItem" | "setItem">;

/** Reading never migrates or overwrites legacy Focus. The app can offer an
 * initial desk only after pins and Focus layout have finished loading. */
export function readDesks(storage: StoragePort): DeskSnapshot {
  let raw: string | null;
  try { raw = storage.getItem(DESKS_STORAGE_KEY); }
  catch { return { kind: "unreadable", raw: null }; }
  if (raw === null) return { kind: "empty", raw: null };
  const state = parseDesks(raw);
  return state ? { kind: "ready", raw, state } : { kind: "unreadable", raw };
}

export type DeskWriteResult =
  | { kind: "saved"; snapshot: Extract<DeskSnapshot, { kind: "ready" }> }
  | { kind: "changed"; snapshot: DeskSnapshot }
  | { kind: "blocked" }
  | { kind: "unavailable" };

/** Called by the single main-window writer; floated windows must request edits
 * from it. This stale-snapshot check catches intervening external edits, but
 * localStorage is NOT atomic and must not be used as a multi-window lock. */
export function writeDesks(storage: StoragePort, previous: DeskSnapshot, state: DeskState): DeskWriteResult {
  if (previous.kind === "unreadable") return { kind: "blocked" };
  let raw: string;
  try { raw = JSON.stringify(state); }
  catch { return { kind: "blocked" }; }
  if (!parseDesks(raw)) return { kind: "blocked" };
  const current = readDesks(storage);
  if (current.kind === "unreadable") return { kind: "blocked" };
  if (current.raw !== previous.raw) return { kind: "changed", snapshot: current };
  try { storage.setItem(DESKS_STORAGE_KEY, raw); }
  catch { return { kind: "unavailable" }; }
  return { kind: "saved", snapshot: { kind: "ready", raw, state: JSON.parse(raw) } };
}
